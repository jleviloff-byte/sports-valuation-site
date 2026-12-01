import pytest
from fastapi.testclient import TestClient

from arb.cli import build_connectors
from arb.config import Settings
from arb.dashboard.app import create_app
from arb.matching.rules import compare_rules
from arb.scanner.engine import Scanner
from arb.storage.db import DB, BetSlip, Opportunity, PaperTrade, ScanSample


@pytest.fixture
def setup(tmp_path):
    s = Settings()
    s.data_source = "fixtures"
    s.trading_mode = "paper"
    s.kill_switch_file = tmp_path / "KILL"
    s.live_confirmed_file = tmp_path / "LIVE"
    s.max_stake_per_arb, s.max_daily_exposure, s.min_net_edge_pct = 100, 1000, 0.5
    s.ledger_path = tmp_path / "ledger.db"
    db = DB(tmp_path / "t.db")
    return s, db


async def test_fixture_scan_end_to_end(setup):
    s, db = setup
    conns = build_connectors(s)
    assert set(conns) == {"kalshi", "polymarket_us", "odds_api"}
    sc = Scanner(conns, s, db)
    st = await sc.scan_once()
    assert st["cross_venue_matches"] > 50  # real Kalshi + Polymarket US games match
    assert st["data_source"] == "fixtures" and st["mode"] == "PAPER"
    with db.session() as ses:
        assert ses.query(ScanSample).count() > 50
        opps = ses.query(Opportunity).all()
        assert opps
        # every book+exchange pair is flagged: books void postponed games, exchanges use fair price
        mixed = [o for o in opps if o.involves_sportsbook and "kalshi" in o.venue_pair]
        assert all(o.status in {"RULES_MISMATCH", "REVIEW"} for o in mixed)
        for o in opps:
            assert o.net_edge <= o.gross_edge + 1e-9
        assert ses.query(BetSlip).count() > 0  # sportsbook legs become manual slips
        assert ses.query(PaperTrade).filter(PaperTrade.status == "blocked").count() == 0
    # persistence: a second scan of identical data keeps the same rows active
    await sc.scan_once()
    with db.session() as ses:
        o = ses.query(Opportunity).filter(Opportunity.active).first()
        assert o.scans == 2


async def test_kill_switch_stops_execution(setup):
    s, db = setup
    sc = Scanner(build_connectors(s), s, db)
    sc.risk.engage_kill("test")
    st = await sc.scan_once()
    assert "trades_A" not in st and "makers_B" not in st


def test_rules():
    ok, _ = compare_rules(["kalshi:game_winner", "polymarket_us:game_winner"], "NBA")
    assert ok
    ok, notes = compare_rules(["kalshi:game_winner", "sportsbook:moneyline"], "NFL")
    assert not ok and any("tie" in n for n in notes)
    assert not compare_rules(["kalshi:game_winner", "unknown"])[0]


def test_dashboard_renders_without_keys(setup):
    s, db = setup
    client = TestClient(create_app(s, db))
    r = client.get("/")
    assert r.status_code == 200
    assert "FIXTURES MODE" in r.text and "KILL" in r.text
    for word in ("password", "card number", "routing", "api key"):
        assert word not in r.text.lower()
    r = client.post("/kill", follow_redirects=False)
    assert r.status_code == 303 and s.kill_switch_file.exists()
    assert "KILL SWITCH ENGAGED" in client.get("/").text
    client.post("/kill/release")
    assert not s.kill_switch_file.exists()
    assert client.get("/api/opportunities").status_code == 200
