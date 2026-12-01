import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from arb.allmarkets.detect import Evaluation, Opp, SetLeg
from arb.allmarkets.economics import Rates
from arb.allmarkets.engine import AllMarketsEngine
from arb.config import Settings
from arb.ledger.jobs import settle
from arb.ledger.store import Ledger
from arb.math.fees import FeeModel
from arb.storage.db import DB, Opportunity
from arb.universe.service import UniverseService
from tests.test_allmarkets import Books, _group, _market
from tests.test_ledger import Results

FREE = FeeModel(name="free", version="t", source="t")


def test_hurdle_is_max_of_tbill_and_venue_rate(monkeypatch):
    r = Rates(fetch=False)
    assert r.hurdle(["polymarket_us"]) == pytest.approx(0.0435)
    monkeypatch.setenv("VENUE_RATE_KALSHI", "5.0")  # a venue paying more than T-bills
    assert r.hurdle(["kalshi", "polymarket_us"]) == pytest.approx(0.05)
    monkeypatch.setenv("HURDLE_RATE", "0.08")  # explicit override wins
    assert r.hurdle(["kalshi"]) == pytest.approx(0.08)
    assert r.describe()["tbill_source"] == "TBILL_YIELD"


def test_annualized_and_capital():
    settle_at = datetime.now(UTC) + timedelta(days=73)
    legs = [
        SetLeg("kalshi", "a", "yes", [(0.48, 0)], FREE, settle=settle_at),
        SetLeg("polymarket_us", "b", "no", [(0.48, 0)], FREE, settle=settle_at),
    ]
    ev = Evaluation(100, 96.0, 0.0, 4.0, [{"cost": 48.0, "fee": 0.0}, {"cost": 48.0, "fee": 0.0}])
    o = Opp("A", "k", "politics", "t", legs, 1.0, ev, 0.04)
    assert o.net_edge == pytest.approx(4 / 96)
    assert o.annualized() == pytest.approx(4 / 96 * 365 / 73, rel=1e-3)
    assert o.capital_by_venue() == {"kalshi": 48.0, "polymarket_us": 48.0}


@pytest.fixture
def env(tmp_path):
    s = Settings()
    s.kill_switch_file = tmp_path / "KILL"
    s.max_stake_per_arb, s.max_daily_exposure, s.min_net_edge_pct = 100, 5000, 0.5
    db = DB(tmp_path / "a.db")
    led = Ledger(tmp_path / "l.db")
    return s, db, led


def _engine(s, db, led):
    return AllMarketsEngine(s, db, led, UniverseService(db, venues=["kalshi"]), poll_s=90)


def _set(db, event, prices, days):
    for i, p in enumerate(prices):
        _market(db, "kalshi", f"{event}{i}", event, p, 0.73, f"r{i}", days=days)
    _group(db, event, [f"{event}{i}" for i in range(len(prices))])


def test_long_dated_edge_below_hurdle_is_not_traded(env):
    s, db, led = env
    _set(db, "LONG", [0.31, 0.31, 0.31], days=730)  # ~3% net over two years: ~1.5%/yr
    eng = _engine(s, db, led)
    opps = eng.price(eng.detect()[0])
    assert opps and not opps[0].ref["beats_hurdle"]
    assert opps[0].ref["hurdle"] == pytest.approx(0.0435)
    st = asyncio.run(eng.act(opps, lambda o: True))
    assert st["below_hurdle"] == 1 and st["trades_C"] == 0
    eng.persist(opps)
    with db.session() as ses:
        row = ses.query(Opportunity).one()
        assert row.days_to_settle == pytest.approx(730, abs=1)
        assert row.annualized < row.hurdle and row.beats_hurdle is False
        assert row.capital and set(row.capital) == {"kalshi"}


def test_venue_cash_limits_and_tracking(env, monkeypatch):
    s, db, led = env
    monkeypatch.setenv("PAPER_CASH_KALSHI", "20")
    _set(db, "TEMP", [0.29, 0.30, 0.31], days=20)
    eng = _engine(s, db, led)
    assert led.funding()["kalshi"] == 20.0 and led.funding()["polymarket_us"] == 5000.0
    opps = eng.price(eng.detect()[0])
    st = asyncio.run(eng.act(opps, lambda o: True))
    assert st["no_cash"] == 1 and st["trades_C"] == 0  # needs ~$100 on Kalshi, has $20
    monkeypatch.setenv("PAPER_CASH_KALSHI", "1000")
    eng = _engine(s, db, led)
    books = Books()
    for i, (yb, nb) in enumerate([(0.27, 0.71), (0.28, 0.70), (0.29, 0.69)]):
        books.set("kalshi", f"TEMP{i}", [(yb, 500)], [(nb, 500)])
    monkeypatch.setattr(eng.books, "get_book", books.get_book)
    st = asyncio.run(eng.act(eng.price(eng.detect()[0]), lambda o: True))
    assert st["trades_C"] == 1
    spent = 1000 - led.venue_cash()["kalshi"]
    assert spent > 90 and led.venue_cash()["polymarket_us"] == 5000.0
    asyncio.run(
        settle(
            led,
            Results({("kalshi", "TEMP0"): 1.0, ("kalshi", "TEMP1"): 0.0, ("kalshi", "TEMP2"): 0.0}),
        )
    )
    t = led.current_trades("t.strategy='C'")[0]
    sets = t["meta"]["hedged_qty"]
    assert led.current(t["trade_id"])["status"] == "settled"
    assert led.venue_cash()["kalshi"] == pytest.approx(1000 - spent + sets, abs=0.01)
