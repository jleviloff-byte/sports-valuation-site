from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from arb.config import Settings
from arb.dashboard.app import create_app
from arb.matching.events import EventMatch
from arb.models import Event, Market, Outcome, Quote
from arb.scanner.engine import QuoteRef, Scanner
from arb.storage.db import DB, ScanCycle
from arb.venues.http import VenueHTTP


@pytest.fixture
def sc(tmp_path):
    s = Settings()
    s.ledger_path = tmp_path / "l.db"
    s.kill_switch_file = tmp_path / "KILL"
    return Scanner({}, s, DB(tmp_path / "a.db"), window_min=60)


def _match(start: datetime) -> EventMatch:
    ev = Event(
        venue="polymarket_us",
        venue_event_id="x",
        league="NBA",
        home_team="A",
        away_team="B",
        start_time=start,
    )
    return EventMatch("m", "NBA", "A", "B", start, {"polymarket_us": ev})


def test_window_filter(sc):
    now = datetime.now(UTC)
    assert sc.in_window(_match(now - timedelta(hours=1)))  # in progress
    assert sc.in_window(_match(now + timedelta(minutes=59)))  # starting soon
    assert not sc.in_window(_match(now + timedelta(minutes=61)))
    assert not sc.in_window(_match(now - timedelta(hours=5)))  # long over
    sc.window_min = None  # --all-games
    assert sc.in_window(_match(now + timedelta(days=1)))


def _ref(age_s: float) -> QuoteRef:
    q = Quote(
        venue="kalshi",
        market_id="K",
        outcome_key="yes:A",
        decimal_odds=2.0,
        best_ask=0.5,
        ts=datetime.now(UTC) - timedelta(seconds=age_s),
    )
    mk = Market(
        venue="kalshi",
        venue_market_id="K",
        event_id="e",
        market_type="binary_winner",
        outcomes=[Outcome(key="A", label="A")],
    )
    return QuoteRef(q, mk, "A", "yes", "K")


def test_stale_price_rejection_uses_one_cycle(sc):
    sc.cycle_hist.extend([4.0, 5.0, 6.0])
    sc._cycle_t0 = __import__("time").monotonic()
    assert sc.stale_after_s == 5.0
    assert not sc.is_stale([_ref(1), _ref(4.9)])
    assert sc.is_stale([_ref(1), _ref(6)])  # one leg older than a full cycle


async def test_429s_are_counted():
    codes = iter([429, 200])

    def handler(req):
        return httpx.Response(next(codes), json={}, headers={"retry-after": "0"})

    h = VenueHTTP("https://x", 100, transport=httpx.MockTransport(handler))
    await h.get_json("/a")
    assert h.stats["429"] == 1 and h.stats["requests"] == 2
    fast = VenueHTTP(
        "https://x",
        100,
        max_retries=0,
        transport=httpx.MockTransport(lambda r: httpx.Response(429, json={})),
    )
    with pytest.raises(httpx.HTTPStatusError):  # fail fast: no backoff sleep
        await fast.get_json("/b")


def test_dashboard_shows_scan_health(tmp_path):
    s = Settings()
    s.ledger_path = tmp_path / "l.db"
    s.kill_switch_file = tmp_path / "KILL"
    db = DB(tmp_path / "a.db")
    with db.session() as ses:
        for i, c in enumerate([1.0, 2.0, 3.0, 10.0]):
            ses.add(ScanCycle(cycle_s=c, poly_429=i, poly_requests=7, stale_rejected=1))
        ses.commit()
    html = TestClient(create_app(s, db)).get("/").text
    assert "Scan cycle median / p90" in html and "2.5s / 7.9s" in html
    assert "Polymarket 429s" in html and "<b>6</b>" in html
    assert "Rejected: stale price" in html and "<b>4</b>" in html


def test_sports_persist_leaves_allmarkets_rows_active(sc):
    """Regression: the sports scanner deactivated all-markets rows (A, C-*) every cycle."""
    from arb.storage.db import Opportunity, now

    with sc.db.session() as s:
        for mt in ("A", "C-yes", "moneyline"):
            s.add(
                Opportunity(
                    key="k-" + mt,
                    first_seen=now(),
                    last_seen=now(),
                    market_type=mt,
                    league="x",
                    event_title="t",
                    venue_pair="v",
                    legs=[],
                    scans=1,
                    involves_sportsbook=False,
                    data_source="live",
                )
            )
        s.commit()
    sc.persist([])
    with sc.db.session() as s:
        active = {o.market_type: o.active for o in s.query(Opportunity)}
    assert active == {"A": True, "C-yes": True, "moneyline": False}
