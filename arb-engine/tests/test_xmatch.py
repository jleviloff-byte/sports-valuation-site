from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from arb.config import Settings
from arb.dashboard.app import create_app
from arb.storage.db import DB, PairReview, UniverseMarket
from arb.xmatch import llm
from arb.xmatch.candidates import candidate_pairs, make_doc
from arb.xmatch.rules import EQUIVALENT, EXACT, MISMATCH, UNSURE, classify, diff, extract
from arb.xmatch.service import MatchService

BTC_K = (
    "If the price of Bitcoin is above $150,000 by Dec 31, 2026 at 11:59PM ET per CF Benchmarks, "
    "then the market resolves to Yes."
)
BTC_P = (
    "This market will settle to Yes if the price of Bitcoin is above $150,000.00 at any point "
    "before 12:00 AM ET on January 1, 2027. Outcome sourced from CF Benchmarks."
)


def _cls(a, b):
    return classify(diff(extract(a), extract(b)))


def test_rules_diff_classes():
    cls, _, orient = _cls(BTC_K, BTC_P)
    assert cls in {EXACT, EQUIVALENT} and orient == "same"  # "before Jan 1" == "by Dec 31"
    # inclusive vs strict at the same strike: a score of exactly 45 settles differently
    a = "Yes if the Tomatometer score is 45 or more on December 14, 2026 at 10:00 AM ET."
    b = "Yes if the Tomatometer score is above 45 on Dec 14, 2026 at 10:00 AM ET."
    assert _cls(a, b)[0] == MISMATCH
    # point in time vs any time before
    c = "Yes if Bitcoin is above $150,000 on December 31, 2026 at 11:59 PM ET (CF Benchmarks)."
    assert _cls(BTC_K, c)[0] == MISMATCH
    # different strike
    d = BTC_K.replace("150,000", "160,000")
    assert _cls(BTC_K, d)[0] == MISMATCH
    # inverse proposition at the same strike
    e = "Yes if Bitcoin is at or below $150,000 by Dec 31, 2026 at 11:59PM ET per CF Benchmarks."
    assert _cls(BTC_K, e)[2] == "inverse"
    # nothing comparable stated
    assert _cls("Yes if it happens.", "Resolves Yes if so.")[0] == UNSURE


def test_different_ranges_are_a_mismatch():
    rules = "Resolves Yes if SOL is in the range at 5:00 PM ET on Dec 1, 2026 per CF Benchmarks."
    a = extract(rules, "", "SOL Price Range $73 to $73.99")
    b = extract(rules, "", "SOL Price Range $73 to 73.2499")
    assert classify(diff(a, b))[0] == MISMATCH
    same = extract(rules, "", "SOL price $73 to $73.99")
    assert classify(diff(a, same))[0] in {EXACT, EQUIVALENT}


def test_ambiguity_clause_shows_in_diff():
    f = extract("If no data is available at the expiration time, the market resolves to No.")
    assert "ambiguous" in f.clauses


def test_candidates_find_the_same_market():
    t = datetime(2026, 12, 31, tzinfo=UTC)
    left = [
        make_doc(
            "polymarket_us", "p1", "crypto", "When will Bitcoin hit $150k?", "Before 2027", "", t
        )
    ]
    right = [
        make_doc(
            "kalshi", "k1", "crypto", "When will Bitcoin hit $150k?", "Before January 2027", "", t
        ),
        make_doc(
            "kalshi", "k2", "crypto", "When will Ethereum hit $10k?", "Before January 2027", "", t
        ),
        make_doc("kalshi", "k3", "politics", "Who wins the 2028 election?", "Someone", "", t),
    ]
    out = candidate_pairs(left, right)
    assert out and out[0][1].market_id == "k1"
    assert all(b.market_id != "k3" for _, b, _, _ in out)


def _seed(db: DB, rules_p=BTC_P):
    with db.session() as s:
        for venue, mid, rules in (
            ("kalshi", "KXBTC150", BTC_K),
            ("polymarket_us", "btc-150k", rules_p),
        ):
            row = s.query(UniverseMarket).filter_by(venue=venue, market_id=mid).first()
            if row is None:
                row = UniverseMarket(
                    venue=venue,
                    market_id=mid,
                    event_id=mid,
                    category="crypto",
                    title="When will Bitcoin hit $150k?",
                    outcome="Before January 2027",
                    status="open",
                    extra={},
                )
                s.add(row)
            row.rules_text = rules
        s.commit()


def test_review_queue_approvals_are_saved_and_requeued_on_rules_change(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    db = DB(tmp_path / "a.db")
    _seed(db)
    ms = MatchService(db)
    assert ms.use_llm is False and not llm.available()
    st = ms.run(venue_pairs=(("polymarket_us", "kalshi"),))
    assert st["new"] == 1
    r = ms.queue()[0]
    assert r.tradable and r.classification in {EXACT, EQUIVALENT}
    assert ms.tradable_pairs() == []  # nothing trades before approval
    ms.decide(r.id, approve=True)
    assert [p.id for p in ms.tradable_pairs()] == [r.id]
    ms.run(venue_pairs=(("polymarket_us", "kalshi"),))  # same rules: decision kept
    assert ms.queue() == [] and len(ms.tradable_pairs()) == 1
    _seed(db, BTC_P + " Changed wording.")  # rules change: back to review
    assert ms.run(venue_pairs=(("polymarket_us", "kalshi"),))["requeued"] == 1
    assert ms.tradable_pairs() == []
    ms.decide(r.id, approve=True)
    ms.flag_edge(r.id, 0.14)  # edge above 10%: held for review again
    assert ms.tradable_pairs() == [] and "14.0%" in ms.queue()[0].edge_flag


def test_review_page_and_buttons(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    s = Settings()
    s.ledger_path, s.kill_switch_file = tmp_path / "l.db", tmp_path / "KILL"
    db = DB(tmp_path / "a.db")
    _seed(db)
    MatchService(db).run(venue_pairs=(("polymarket_us", "kalshi"),))
    c = TestClient(create_app(s, db))
    assert "Match review (1)" in c.get("/").text
    html = c.get("/review").text
    assert "CF Benchmarks" in html and "deadline kind" in html and "approve" in html
    with db.session() as ses:
        pid = ses.query(PairReview).one().id
    assert c.post(f"/pairs/{pid}/approve", follow_redirects=False).status_code == 303
    with db.session() as ses:
        assert ses.get(PairReview, pid).status == "approved"
    assert "approved 1" in c.get("/review?status=approved").text


@pytest.mark.parametrize("cls", ["MISMATCH", "UNSURE"])
def test_cannot_approve_mismatch_or_unsure(tmp_path, cls):
    s = Settings()
    s.ledger_path, s.kill_switch_file = tmp_path / "l.db", tmp_path / "KILL"
    db = DB(tmp_path / "a.db")
    with db.session() as ses:
        ses.add(
            PairReview(
                pair_key="x",
                venue_a="kalshi",
                market_a="a",
                venue_b="polymarket_us",
                market_b="b",
                classification=cls,
                tradable=True,
            )
        )
        ses.commit()
    c = TestClient(create_app(s, db))
    c.post("/pairs/1/approve")
    with db.session() as ses:
        assert ses.get(PairReview, 1).status == "pending"


def test_scope_separates_lookalike_markets():
    """Same threshold and end date, different thing measured: never EXACT/EQUIVALENT."""
    from arb.xmatch.rules import classify, diff, extract

    def cls(ta: str, tb: str) -> str:
        return classify(diff(extract("", "", ta), extract("", "", tb)))[0]

    assert (
        cls(
            "BTC Price at 4:00PM ET on Tue, Dec 1 $60,500 or above",
            "BTC price on Dec 1, 2026 at 5pm EST? $60,500 or above",
        )
        == MISMATCH
    )
    assert (
        cls(
            "How high will gas prices in California get this year? Above $6.80",
            "How high will US diesel prices get in 2026? Above $6.80",
        )
        == MISMATCH
    )
    assert (
        cls("US Gas Prices This Week Above $3.66", "New Jersey gas prices this week Above 3.66")
        == MISMATCH
    )
    assert (
        cls(
            "How High Will US Gas Prices Get This Month? Above $3.80",
            "New Jersey gas price at year-end 2026 Above 3.80",
        )
        == MISMATCH
    )
    assert cls("Core CPI MoM in November Above -0.1%", "CPI in November Above -0.1%") == MISMATCH
    from arb.xmatch.rules import scope_of, scope_status

    a = scope_of("BTC Price at 11:00PM ET on Tue, Dec 1 $59,700 or above")
    b = scope_of("BTC price on Dec 1, 2026 at 11pm EST? $59,700 or above")
    assert scope_status(a, b)[0] == "same"
