from datetime import UTC, datetime, timedelta

import pytest

from arb.allmarkets.detect import SetLeg, evaluate
from arb.allmarkets.engine import AllMarketsEngine
from arb.config import Settings
from arb.ledger.store import Ledger
from arb.math.fees import FeeModel, ProbabilityScaledFee
from arb.storage.db import DB, PairReview, UniverseGroup, UniverseMarket
from arb.universe.service import UniverseService
from tests.test_execution import Books

FREE = FeeModel(name="free", version="t", source="t")
K = ProbabilityScaledFee(name="k", version="t", source="t", taker_rate=0.07)


def _leg(p, q=0.0, fee=FREE, side="yes"):
    return SetLeg("kalshi", f"m{p}", side, [(p, q)], fee)


def test_evaluate_yes_and_no_sets():
    ev = evaluate([_leg(0.30), _leg(0.30), _leg(0.35)], 1.0, budget=95)
    assert ev.sets == 100 and ev.profit == pytest.approx(5.0)
    # NO on all 3 outcomes: exactly 2 pay, so a set pays $2
    ev = evaluate([_leg(0.65, side="no")] * 3, 2.0, budget=195)
    assert ev.sets == 100 and ev.profit == pytest.approx(5.0)
    # depth caps the size; fees can erase the edge
    ev = evaluate([_leg(0.30, 40), _leg(0.30, 500), _leg(0.35, 500)], 1.0, budget=1000)
    assert ev.sets == 40
    assert evaluate([_leg(0.32, 0, K), _leg(0.32, 0, K), _leg(0.33, 0, K)], 1.0, 100).sets == 0


@pytest.fixture
def env(tmp_path):
    s = Settings()
    s.kill_switch_file = tmp_path / "KILL"
    s.max_stake_per_arb, s.max_daily_exposure, s.min_net_edge_pct = 100, 1000, 0.5
    db = DB(tmp_path / "a.db")
    led = Ledger(tmp_path / "l.db")
    eng = AllMarketsEngine(s, db, led, UniverseService(db, venues=["kalshi"]), poll_s=90)
    return s, db, led, eng


def _market(db, venue, mid, event, yes_ask, no_ask, outcome, days=20, cat="weather"):
    with db.session() as s:
        s.add(
            UniverseMarket(
                venue=venue,
                market_id=mid,
                event_id=event,
                category=cat,
                title=f"{event} title",
                outcome=outcome,
                yes_ask=yes_ask,
                no_ask=no_ask,
                yes_bid=round(1 - no_ask, 2) if no_ask else None,
                no_bid=round(1 - yes_ask, 2) if yes_ask else None,
                price_ts=datetime.now(UTC).replace(tzinfo=None),
                expected_settle=(datetime.now(UTC) + timedelta(days=days)).replace(tzinfo=None),
                status="open",
                extra={},
            )
        )
        s.commit()


def _group(db, event, mids, cat="weather"):
    with db.session() as s:
        s.add(
            UniverseGroup(
                venue="kalshi",
                event_id=event,
                category=cat,
                title=f"{event} title",
                market_ids=mids,
                mutually_exclusive=True,
                coverage="EXHAUSTIVE",
                status="open",
            )
        )
        s.commit()


def test_detect_strategy_c_and_hold_big_edges(env):
    s, db, led, eng = env
    for i, p in enumerate([0.29, 0.30, 0.31]):  # YES sum 0.90: ~6% after Kalshi taker fees
        _market(db, "kalshi", f"T{i}", "TEMP", p, round(1.0 - p + 0.02, 2), f"r{i}")
    _group(db, "TEMP", ["T0", "T1", "T2"])
    for i, p in enumerate([0.20, 0.20, 0.20]):  # YES sum 0.60: too good to be true
        _market(db, "kalshi", f"X{i}", "BAD", p, 0.85, f"x{i}")
    _group(db, "BAD", ["X0", "X1", "X2"])
    assert {k for k in eng.watch()} >= {("kalshi", "T0"), ("kalshi", "X2")}
    opps, st = eng.detect()
    by = {o.title: o for o in opps}
    c = by["TEMP title"]
    assert c.strategy == "C" and c.ref["side"] == "yes" and len(c.legs) == 3
    assert 0 < c.net_edge < 0.10 and c.days_to_settle() == pytest.approx(20, abs=0.1)
    st = __import__("asyncio").run(eng.act(opps, lambda o: False))
    assert st["held"] == 1
    with db.session() as ses:
        g = ses.query(UniverseGroup).filter_by(event_id="BAD").one()
        assert g.review_status == "held" and "covers everything" in g.review_note
    assert all(g.event_id != "BAD" for g in eng.c_groups())


async def test_below_min_edge_is_not_traded(env, monkeypatch):
    s, db, led, eng = env
    s.min_net_edge_pct = 50.0  # nothing clears 50%
    for i, p in enumerate([0.29, 0.30, 0.31]):
        _market(db, "kalshi", f"T{i}", "TEMP", p, 0.73, f"r{i}")
    _group(db, "TEMP", ["T0", "T1", "T2"])
    opps, _ = eng.detect()
    assert opps and (await eng.act(opps, lambda o: True))["trades_C"] == 0


def test_strategy_a_needs_an_approved_pair(env):
    s, db, led, eng = env
    _market(db, "kalshi", "KBTC", "KBTC", 0.40, 0.62, "Yes", cat="crypto")
    _market(db, "polymarket_us", "pbtc", "pbtc", 0.45, 0.50, "Yes", cat="crypto")
    with db.session() as ses:
        ses.add(
            PairReview(
                pair_key="k",
                venue_a="kalshi",
                market_a="KBTC",
                venue_b="polymarket_us",
                market_b="pbtc",
                category="crypto",
                title_a="BTC",
                classification="EXACT",
                tradable=True,
                status="pending",
            )
        )
        ses.commit()
    shadow = eng.detect()[0]  # pending: recorded as a shadow opportunity, never traded
    assert shadow and shadow[0].ref["status"] == "SHADOW_EXACT"
    assert __import__("asyncio").run(eng.act(shadow, lambda o: True))["trades_A"] == 0
    eng.match.decide(1, approve=True)
    opps, _ = eng.detect()
    a = [o for o in opps if o.strategy == "A"][0]
    assert a.ref["status"] == "OK"
    assert {(lg.venue, lg.side) for lg in a.legs} == {("kalshi", "yes"), ("polymarket_us", "no")}
    assert a.ev.sets > 0 and a.net_edge > 0


async def test_strategy_c_executes_and_unwinds_partial(env, monkeypatch):
    s, db, led, eng = env
    for i, p in enumerate([0.29, 0.30, 0.31]):
        _market(db, "kalshi", f"T{i}", "TEMP", p, 0.73, f"r{i}")
    _group(db, "TEMP", ["T0", "T1", "T2"])
    books = Books()
    books.set("kalshi", "T0", [(0.27, 500)], [(0.71, 500)])  # YES ask .29 x500
    books.set("kalshi", "T1", [(0.28, 500)], [(0.70, 500)])  # YES ask .30 x500
    books.set("kalshi", "T2", [(0.29, 500)], [(0.69, 40)])  # YES ask .31, only 40
    monkeypatch.setattr(eng.books, "get_book", books.get_book)
    opps, _ = eng.detect()
    st = await eng.act(opps, lambda o: True)
    assert st["trades_C"] == 1
    t = led.current_trades("t.strategy='C'")[0]
    assert t["status"] == "hedged" and t["meta"]["hedged_qty"] == 40
    legs = led.q("SELECT role, qty_filled FROM legs WHERE trade_id=?", (t["trade_id"],))
    assert sum(1 for r in legs if r["role"] == "unwind") >= 1  # excess beyond 40 sold back
    pos = led.positions(t["trade_id"])
    assert set(pos.values()) == {40} and len(pos) == 3
