import sqlite3

import pytest

from arb.config import Settings
from arb.execution.broker import PaperBroker
from arb.execution.strategies import ExecPlan, ExLeg, taker_taker
from arb.ledger.jobs import mark_to_market, settle
from arb.ledger.store import CLOSED, Ledger
from arb.math.fees import FeeRegistry
from arb.risk.manager import RiskManager
from arb.storage.db import DB
from tests.test_execution import Books


class Results:
    def __init__(self, values):
        self.values = values  # (venue, market) -> yes_value

    async def get_result(self, venue, mid):
        v = self.values.get((venue, mid))
        if v is None:
            return None
        return {"yes_value": v, "result": "yes" if v == 1 else "no", "settled_at": None}


@pytest.fixture
def env(tmp_path):
    s = Settings()
    s.kill_switch_file = tmp_path / "KILL"
    s.live_confirmed_file = tmp_path / "LIVE"
    s.max_stake_per_arb, s.max_daily_exposure = 100, 1000
    led = Ledger(tmp_path / "ledger.db", starting_bankroll=10_000)
    risk = RiskManager(s, DB(":memory:"), exposure_fn=led.exposure_24h)
    books = Books()
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 100)])  # YES A ask .45, bid .40
    books.set("polymarket_us", "B", [(0.45, 500)], [(0.52, 200)])  # YES B ask .48, bid .45
    return led, risk, books


def _arb(n=100, d1=100, d2=200):
    return ExecPlan(
        f"opp{n}{d1}",
        n,
        [ExLeg("kalshi", "A", "yes", 0.45, d1), ExLeg("polymarket_us", "B", "yes", 0.48, d2)],
        meta={"sport": "NBA", "game": "X @ Y", "edge_gross": 0.075, "edge_net": 0.04},
    )


def test_append_only(env):
    led, _, _ = env
    led.cash("T", None, "correction", 1.0, "test")
    for sql in ("UPDATE ledger_entries SET amount=2", "DELETE FROM ledger_entries"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            led.con.execute(sql)
    with pytest.raises(sqlite3.DatabaseError):
        led.con.execute("DELETE FROM account")


async def test_lifecycle_hedge_mark_settle_and_totals(env):
    led, risk, books = env
    tid = await taker_taker(_arb(), PaperBroker(books), risk, led)
    t = led.current(tid)
    assert t["status"] == "hedged" and t["mode"] == "PAPER" and t["sport"] == "NBA"
    assert t["venue_pair"] == "kalshi+polymarket_us" and t["edge_net"] == 0.04
    legs = led.q("SELECT * FROM legs WHERE trade_id=?", (tid,))
    assert len(legs) == 2 and all(lg["snapshot_id"] for lg in legs)
    assert led.positions(tid) == {("kalshi", "A", "yes"): 100, ("polymarket_us", "B", "yes"): 100}
    # mark to market at mid and at the bid
    assert await mark_to_market(led, books, FeeRegistry()) == 2
    s = led.summary()
    assert s["open_cost_basis"] == pytest.approx(93 + 3.47)
    assert s["open_value_mid"] == pytest.approx(100 * 0.425 + 100 * 0.465)
    assert s["open_value_bid"] < s["open_value_mid"]
    assert s["equity_bid"] == pytest.approx(s["cash"] + s["open_value_bid"])
    # nothing settled yet
    assert (await settle(led, Results({("kalshi", "A"): 1.0})))["settled"] == 0
    out = await settle(led, Results({("kalshi", "A"): 1.0, ("polymarket_us", "B"): 0.0}))
    assert out == {"checked": 1, "settled": 1, "disagree": 0}
    assert led.current(tid)["status"] == "settled"
    s = led.summary()
    assert s["realized_pnl"] == pytest.approx(100 - 93 - 3.47)
    assert s["cash"] == pytest.approx(10_000 + s["realized_pnl"])
    assert s["open_cost_basis"] == 0 and s["unrealized_pnl_bid"] == 0


async def test_settlement_flags_venues_disagreeing(env):
    led, risk, books = env
    tid = await taker_taker(_arb(), PaperBroker(books), risk, led)
    out = await settle(led, Results({("kalshi", "A"): 0.0, ("polymarket_us", "B"): 0.0}))
    assert out["disagree"] == 1
    rows = led.q("SELECT * FROM settlements WHERE trade_id=?", (tid,))
    assert all(r["venues_disagree"] == 1 for r in rows) and "not 1.00" in rows[0]["mismatch_note"]
    assert "VENUES DISAGREE" in led.current(tid)["notes"]
    assert led.summary()["realized_pnl"] == pytest.approx(-(93 + 3.47))


async def test_unwind_accounting_and_ledger_totals(env):
    led, risk, books = env
    books.set("polymarket_us", "B", [(0.45, 500)], [(0.52, 10)])  # only 10 at .48
    tid = await taker_taker(_arb(40, 10, 10_000), PaperBroker(books), risk, led)
    t = led.current(tid)
    assert t["status"] == "hedged"  # 10 hedged, 30 unwound
    unw = led.q("SELECT * FROM legs WHERE trade_id=? AND role='unwind'", (tid,))
    assert unw[0]["qty_filled"] == 30 and unw[0]["fill_price"] == pytest.approx(0.40)
    e = led.q("SELECT * FROM ledger_entries WHERE trade_id=? AND kind='unwind_proceeds'", (tid,))
    assert e[0]["amount"] == pytest.approx(12.0) and e[0]["realized"] == pytest.approx(-1.5)
    s = led.summary()
    fee = -led.q(
        "SELECT sum(amount) s FROM ledger_entries WHERE leg_id=? AND kind='fee'",
        (unw[0]["leg_id"],),
    )[0]["s"]
    assert s["unwind_pnl"] == pytest.approx(-1.5 - fee)
    assert led.positions(tid) == {("kalshi", "A", "yes"): 10, ("polymarket_us", "B", "yes"): 10}
    # a failed trade (no liquidity at all) adds no cash
    books.set("kalshi", "A", [(0.40, 500)], [])
    books.set("polymarket_us", "B", [(0.45, 500)], [])
    tid2 = await taker_taker(_arb(5, 1, 2), PaperBroker(books), risk, led)
    assert led.current(tid2)["status"] == "failed"
    await settle(led, Results({("kalshi", "A"): 0.0, ("polymarket_us", "B"): 1.0}))
    # ledger totals: realized P&L == sum of entries over closed trades == cash change
    s = led.summary()
    closed = [x["trade_id"] for x in led.current_trades() if x["status"] in CLOSED]
    assert set(closed) == {tid, tid2}
    total = led.q("SELECT sum(amount) s FROM ledger_entries")[0]["s"]
    assert s["realized_pnl"] == pytest.approx(total)
    assert s["cash"] == pytest.approx(10_000 + total)
    stakes = -led.q("SELECT sum(amount) s FROM ledger_entries WHERE kind='stake'")[0]["s"]
    fees = s["fees_paid"]
    assert total == pytest.approx(12.0 + 10 * 1.0 - stakes - fees)


def test_bankroll_configurable(tmp_path):
    led = Ledger(tmp_path / "l.db", starting_bankroll=2500)
    assert led.summary()["cash"] == 2500
    led2 = Ledger(tmp_path / "l.db", starting_bankroll=25_000)  # new row, old row kept
    assert led2.starting_bankroll() == 25_000
    assert len(led2.q("SELECT * FROM account")) == 2
