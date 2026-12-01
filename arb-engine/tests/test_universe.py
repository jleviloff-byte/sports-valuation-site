import httpx
import pytest

from arb.storage.db import DB, UniverseRefresh
from arb.universe import ingest
from arb.universe.model import (
    EXHAUSTIVE,
    NOT_EXHAUSTIVE,
    UNSURE,
    UGroup,
    UMarket,
    classify_coverage,
)
from arb.universe.service import UniverseService
from arb.venues.http import VenueHTTP


def _m(outcome: str) -> UMarket:
    return UMarket("kalshi", outcome, "E", "politics", "Who wins?", outcome)


def _g(me) -> UGroup:
    return UGroup("kalshi", "E", "politics", "Who wins?", [], me)


def test_coverage_rules():
    ms = [_m("Alice"), _m("Bob"), _m("Someone else")]
    assert classify_coverage(_g(True), ms, [])[0] == EXHAUSTIVE
    assert classify_coverage(_g(True), ms[:2], [])[0] == UNSURE  # no catch-all
    assert classify_coverage(_g(False), ms, [])[0] == NOT_EXHAUSTIVE
    assert classify_coverage(_g(None), ms[:2], [])[0] == UNSURE
    # "Tie" is not a catch-all: an unlisted nominee could still win
    assert classify_coverage(_g(True), [_m("A"), _m("B"), _m("Tie")], [])[0] == UNSURE
    # a deadline question needs a "nobody" outcome as well as "Other"
    g = UGroup("kalshi", "E", "other", "Which AI is first to hit 1550 before 2027?", [], True)
    first = [_m("Gemini"), _m("Claude"), _m("Other")]
    assert classify_coverage(g, first, [])[0] == UNSURE
    assert classify_coverage(g, [*first, _m("No one before 2027")], [])[0] == EXHAUSTIVE
    game = UGroup("kalshi", "G", "sports", "Arsenal vs Chelsea", [], True)
    assert classify_coverage(game, [_m("Arsenal"), _m("Chelsea"), _m("Tie")], [])[0] == EXHAUSTIVE
    assert classify_coverage(game, [_m("Arsenal"), _m("Chelsea")], [])[0] == EXHAUSTIVE
    assert classify_coverage(game, [_m("Arsenal"), _m("Tie")], [])[0] != EXHAUSTIVE
    prop = UGroup("kalshi", "P", "sports", "Arsenal vs Chelsea: Most Corners", [], True)
    assert classify_coverage(prop, [_m("Arsenal"), _m("Chelsea")], [])[0] != EXHAUSTIVE
    duel = UGroup("kalshi", "D", "other", "Meta vs OpenAI", [], True)
    assert classify_coverage(duel, [_m("Meta"), _m("OpenAI")], [])[0] != EXHAUSTIVE
    # ranges that tile the line: <=0.0, 0.1-0.5, 0.6-1.0, >=1.1
    tiles = [
        ("less", None, 0.0),
        ("between", 0.1, 0.5),
        ("between", 0.6, 1.0),
        ("greater", 1.1, None),
    ]
    rs = [_m(f"r{i}") for i in range(4)]
    assert classify_coverage(_g(True), rs, tiles)[0] == EXHAUSTIVE
    gap = [
        ("less", None, 0.0),
        ("between", 0.1, 0.5),
        ("between", 0.8, 1.0),
        ("greater", 1.1, None),
    ]
    assert classify_coverage(_g(True), rs, gap)[0] == UNSURE


KALSHI_EVENTS = {
    "events": [
        {
            "event_ticker": "KXPRES-28",
            "series_ticker": "KXPRES",
            "title": "2028 winner",
            "category": "Elections",
            "mutually_exclusive": True,
            "settlement_sources": [{"name": "AP", "url": "https://ap.org"}],
            "markets": [
                {
                    "ticker": f"KXPRES-28-{x}",
                    "yes_sub_title": x,
                    "rules_primary": f"If {x} wins, Yes.",
                    "close_time": "2028-11-07T00:00:00Z",
                    "expected_expiration_time": "2028-11-08T00:00:00Z",
                    "yes_bid_dollars": "0.30",
                    "yes_ask_dollars": "0.31",
                    "no_bid_dollars": "0.69",
                    "no_ask_dollars": "0.70",
                }
                for x in ("A", "B", "Other")
            ],
        }
    ],
    "cursor": "",
}
PM_EVENTS = {
    "events": [
        {
            "slug": "btc-eoy",
            "title": "BTC above 150k?",
            "category": "crypto",
            "markets": [
                {
                    "slug": "btc-150k",
                    "question": "BTC above 150k on Dec 31?",
                    "description": "Resolves Yes if ...",
                    "endDate": "2027-01-01T05:00:00Z",
                    "bestBidQuote": {"value": "0.20"},
                    "bestAskQuote": {"value": "0.22"},
                    "marketSides": [
                        {"long": True, "description": "Yes", "quote": {"value": "0.22"}},
                        {"long": False, "description": "No", "quote": {"value": "0.80"}},
                    ],
                }
            ],
        }
    ]
}


def _transport(seen):
    def handler(req):
        seen.append(req.url.path)
        if req.url.path.endswith("/series"):
            return httpx.Response(200, json={"series": []})
        if req.url.path.endswith("/events") and "kalshi" in str(req.url.host):
            return httpx.Response(200, json=KALSHI_EVENTS)
        if req.url.path == "/v1/events":
            q = dict(req.url.params)
            return httpx.Response(
                200, json=PM_EVENTS if q.get("categories") == "crypto" else {"events": []}
            )
        if req.url.path == "/v1/markets":
            return httpx.Response(429, json={})
        return httpx.Response(404, json={})

    return httpx.MockTransport(handler)


async def test_ingest_store_and_429s(tmp_path):
    seen: list[str] = []
    svc = UniverseService(DB(tmp_path / "u.db"), venues=["kalshi", "polymarket_us"])
    t = _transport(seen)
    svc.http["kalshi"] = VenueHTTP(ingest.KALSHI, 100, transport=t)
    svc.http["polymarket_us"] = VenueHTTP(ingest.PM_GATEWAY, 100, max_retries=0, transport=t)
    rows = {r["venue"]: r for r in await svc.refresh()}
    assert rows["kalshi"]["markets"] == 3 and rows["polymarket_us"]["markets"] == 1
    g = svc.groups(venue="kalshi")[0]
    assert g.coverage == EXHAUSTIVE and g.category == "politics"
    m = svc.markets("kalshi", ["KXPRES-28-A"])[0]
    assert m.rules_text.startswith("If A wins") and "AP" in m.resolution_source
    assert m.yes_ask == pytest.approx(0.31) and m.expected_settle.year == 2028
    p = svc.markets("polymarket_us")[0]
    assert p.yes_ask == pytest.approx(0.22) and p.no_ask == pytest.approx(0.80)
    assert p.category == "crypto"
    # a price poll that gets 429 is counted and logged, not fatal
    out = await svc.poll_prices([("polymarket_us", "btc-150k")])
    assert out["polymarket_us"] == 0
    with svc.db.session() as s:
        r = s.query(UniverseRefresh).filter_by(kind="prices").one()
        assert r.http_429 == 1 and r.error
    # a market missing from the next full refresh is marked gone
    KALSHI_EVENTS["events"][0]["markets"].pop()
    await svc.refresh()
    assert {x.market_id for x in svc.markets("kalshi")} == {"KXPRES-28-A", "KXPRES-28-B"}
    await svc.aclose()
