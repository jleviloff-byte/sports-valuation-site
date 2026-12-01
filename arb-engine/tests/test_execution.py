import pytest

from arb.config import Settings
from arb.execution.broker import PaperBroker
from arb.execution.recorder import MemoryRecorder
from arb.execution.strategies import (
    ExecPlan,
    ExLeg,
    maker_price,
    poll_makers,
    start_maker,
    taker_taker,
)
from arb.math.fees import FeeRegistry
from arb.models import BinaryBook, PriceLevel
from arb.risk.manager import RiskManager
from arb.storage.db import DB


class Books:
    def __init__(self):
        self.b = {}

    def set(self, venue, mid, yes_bids, no_bids):
        self.b[(venue, mid)] = BinaryBook(
            venue=venue,
            market_id=mid,
            yes_bids=[PriceLevel(price=p, size=q) for p, q in yes_bids],
            no_bids=[PriceLevel(price=p, size=q) for p, q in no_bids],
        )

    async def get_book(self, venue, mid):
        return self.b[(venue, mid)]


@pytest.fixture
def env(tmp_path):
    s = Settings()
    s.kill_switch_file = tmp_path / "KILL"
    s.live_confirmed_file = tmp_path / "LIVE"
    s.max_stake_per_arb, s.max_daily_exposure = 100, 300
    db = DB(":memory:")
    return s, db, RiskManager(s, db)


def test_book_inversion():
    bk = BinaryBook(
        venue="k",
        market_id="m",
        yes_bids=[PriceLevel(price=0.40, size=5)],
        no_bids=[PriceLevel(price=0.55, size=7)],
    )
    assert bk.best_ask("yes") == pytest.approx(0.45)
    assert bk.best_ask("no") == pytest.approx(0.60)


def _plan(key, n, legs):
    return ExecPlan(key, n, legs, meta={"sport": "NBA", "game": "A @ B"})


def _o(venue="kalshi", mid="A", side="yes", action="buy", count=80, px=0.45, tif="fok"):
    return {
        "venue": venue,
        "market_id": mid,
        "side": side,
        "action": action,
        "count": count,
        "limit_price": px,
        "tif": tif,
        "client_order_id": "x",
    }


async def test_taker_taker_fills_and_locks_profit(env):
    s, db, risk = env
    books, rec = Books(), MemoryRecorder()
    # Kalshi: buy YES A at 0.45 (no bid 0.55). Poly: buy YES B at 0.48 (no bid 0.52).
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 100)])
    books.set("polymarket_us", "B", [(0.45, 500)], [(0.52, 200)])
    plan = _plan(
        "opp1",
        100,
        [ExLeg("kalshi", "A", "yes", 0.45, 100), ExLeg("polymarket_us", "B", "yes", 0.48, 200)],
    )
    tid = await taker_taker(plan, PaperBroker(books), risk, rec)
    t = rec.trades[tid]
    assert t["status"] == "hedged"
    stakes = -sum(e["amount"] for e in rec.entries if e["kind"] == "stake")
    fees = -sum(e["amount"] for e in rec.entries if e["kind"] == "fee")
    assert stakes == pytest.approx(93.0)
    # Kalshi 0.07*100*.45*.55 = 1.7325 -> 1.74 ; Poly 0.0695*100*.48*.52 = 1.73472 -> 1.73
    assert fees == pytest.approx(1.74 + 1.73)
    legs = [lg for lg in rec.legs if lg["trade_id"] == tid]
    assert all(lg["snapshot"]["levels"] for lg in legs)  # book used for each fill is kept


async def test_taker_partial_fill_walks_book_and_charges_market_fee(env):
    books = Books()
    books.set("kalshi", "A", [], [(0.55, 30), (0.54, 30)])  # 30 @ .45, 30 @ .46
    fees = FeeRegistry()
    from dataclasses import replace

    from arb.math.fees import KALSHI_V1

    fees.market_overrides[("kalshi", "A")] = replace(KALSHI_V1, multiplier=0.5)
    r = await PaperBroker(books, fees).place(_o(count=100, px=0.46, tif="ioc"))
    assert r["status"] == "partial" and r["filled"] == 60
    assert r["avg_price"] == pytest.approx(0.455)
    # per level, ceil to cent, with the series multiplier
    assert r["fee"] == pytest.approx(0.26 + 0.27)  # 0.035*30*.45*.55, 0.035*30*.46*.54


async def test_leg2_shortfall_unwinds_at_bid_with_fees(env):
    s, db, risk = env
    books, rec = Books(), MemoryRecorder()
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 50)])  # 50 YES at 0.45, bid 0.40
    books.set("polymarket_us", "B", [(0.45, 500)], [(0.52, 10)])  # only 10 at 0.48
    legs = [ExLeg("kalshi", "A", "yes", 0.45, 999), ExLeg("polymarket_us", "B", "yes", 0.48, 10)]
    tid = await taker_taker(_plan("opp2", 40, legs), PaperBroker(books), risk, rec)
    # thinnest (poly) goes first: 10 filled, then kalshi 10 -> fully hedged at 10
    assert rec.trades[tid]["status"] == "hedged"
    legs[1].depth_at_limit = 10_000  # force kalshi first: 40 filled, poly only 10
    tid = await taker_taker(_plan("opp3", 40, legs), PaperBroker(books), risk, rec)
    t = rec.trades[tid]
    assert t["status"] == "hedged" and t["meta"]["hedged_qty"] == 10
    unw = [lg for lg in rec.legs if lg["trade_id"] == tid and lg["role"] == "unwind"]
    assert len(unw) == 1 and unw[0]["qty_filled"] == 30 and unw[0]["fill_price"] == 0.40
    e = [x for x in rec.entries if x["trade_id"] == tid and x["kind"] == "unwind_proceeds"]
    assert e[0]["amount"] == pytest.approx(12.0)
    assert e[0]["realized"] == pytest.approx(30 * (0.40 - 0.45))
    assert any(x["note"] == "unwind fee" for x in rec.entries if x["trade_id"] == tid)


async def test_unwind_with_no_bids_leaves_position_open(env):
    s, db, risk = env
    books, rec = Books(), MemoryRecorder()
    books.set("kalshi", "A", [], [(0.55, 50)])  # no YES bids: cannot sell
    books.set("polymarket_us", "B", [(0.45, 500)], [])  # nothing to buy
    legs = [ExLeg("kalshi", "A", "yes", 0.45, 1), ExLeg("polymarket_us", "B", "yes", 0.48, 2)]
    tid = await taker_taker(_plan("opp4", 20, legs), PaperBroker(books), risk, rec)
    t = rec.trades[tid]
    assert t["status"] == "open" and t["meta"]["naked_qty"] == 20


async def test_caps_and_kill(env):
    s, db, risk = env
    books, rec = Books(), MemoryRecorder()
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 1000)])
    books.set("polymarket_us", "B", [(0.45, 500)], [(0.52, 1000)])
    legs = [ExLeg("kalshi", "A", "yes", 0.45, 1000), ExLeg("polymarket_us", "B", "yes", 0.48, 1000)]
    tid = await taker_taker(_plan("o5", 500, legs), PaperBroker(books), risk, rec)
    assert rec.trades[tid]["status"] == "failed" and "risk" in rec.trades[tid]["notes"]
    risk.engage_kill("test")
    tid = await taker_taker(_plan("o6", 10, legs), PaperBroker(books), risk, rec)
    assert rec.trades[tid]["status"] == "failed"
    risk.release_kill()
    tid = await taker_taker(_plan("o7", 10, legs), PaperBroker(books), risk, rec)
    assert rec.trades[tid]["status"] == "hedged"


def test_live_gate(env, monkeypatch):
    from arb import safety

    s, db, risk = env
    s.trading_mode = "live"
    assert risk.effective_mode() == "paper"
    s.live_confirmed_file.write_text("yes")
    # every env/file gate passes, but the code lock still forces paper
    assert safety.LIVE_TRADING_ENABLED is False
    assert risk.effective_mode() == "paper"
    ok, why = risk.live_allowed()
    assert not ok and any("LIVE_TRADING_ENABLED" in w for w in why)
    monkeypatch.setattr(safety, "LIVE_TRADING_ENABLED", True)  # only tests flip it
    assert risk.effective_mode() == "live"
    risk.engage_kill()
    assert risk.effective_mode() == "paper"


def test_demo_needs_kalshi_key(env, monkeypatch):
    s, db, risk = env
    s.trading_mode = "demo"
    monkeypatch.delenv("KALSHI_API_KEY_ID", raising=False)
    assert risk.effective_mode() == "paper"
    monkeypatch.setenv("KALSHI_API_KEY_ID", "kid")
    monkeypatch.setenv("KALSHI_PRIVATE_KEY_PATH", "/nonexistent.pem")
    s.kalshi_env = "demo"
    assert risk.mode_label() == "DEMO"


class Prints:
    def __init__(self):
        self.rows = []

    async def get_trades(self, venue, mid, since):
        return list(self.rows)


async def test_maker_fill_rule_back_of_queue():
    books, prints = Books(), Prints()
    # YES bids: 0.44 x 100 ; our bid joins 0.44 behind 100. YES ask 0.47 (NO bid 0.53)
    books.set("kalshi", "A", [(0.44, 100)], [(0.53, 100)])
    b = PaperBroker(books, FeeRegistry(), trades=prints)
    r = await b.place(_o(count=50, px=0.44, tif="gtc"))
    assert r["status"] == "resting"
    oid = r["order_id"]
    assert b.resting[oid].queue_ahead == 100
    # ask moves to exactly our price: a seller AT our price with no print is not a fill
    books.set("kalshi", "A", [(0.44, 100)], [(0.56, 40)])
    assert await b.poll_resting(oid) == []
    # a print AT our price for 80 is eaten by the 100 ahead of us
    prints.rows = [{"id": "t1", "ts": "1", "count": 80, "seller_of": "yes", "price": 0.44}]
    assert await b.poll_resting(oid) == []
    # a print of buyers (seller of NO) never fills our YES bid
    prints.rows.append({"id": "t2", "ts": "2", "count": 500, "seller_of": "no", "price": 0.56})
    assert await b.poll_resting(oid) == []
    # next 30 at our price: 20 left ahead, then 10 to us
    prints.rows.append({"id": "t3", "ts": "3", "count": 30, "seller_of": "yes", "price": 0.44})
    f = await b.poll_resting(oid)
    assert [x["qty"] for x in f] == [10] and f[0]["rule"] == "trade_at_price_after_queue"
    # a print through our price fills up to its size
    prints.rows.append({"id": "t4", "ts": "4", "count": 15, "seller_of": "yes", "price": 0.43})
    f = await b.poll_resting(oid)
    assert [x["qty"] for x in f] == [15] and f[0]["price"] == 0.44  # we get our limit
    assert f[0]["fee"] > 0  # Kalshi maker fee on sports series
    # opposite side strictly through our price: ask 0.42 x 100 fills the remaining 25
    books.set("kalshi", "A", [(0.40, 10)], [(0.58, 100)])
    f = await b.poll_resting(oid)
    assert [x["qty"] for x in f] == [25] and f[0]["rule"] == "book_through"
    assert oid not in b.resting
    # that ask liquidity is now used up for any other paper order
    r2 = await b.place(_o(count=100, px=0.42, tif="fok"))
    assert r2["status"] == "rejected"


async def test_maker_taker_hedges_each_fill(env):
    s, db, risk = env
    fees, books, rec = FeeRegistry(), Books(), MemoryRecorder()
    books.set("kalshi", "A", [(0.44, 100)], [(0.53, 100)])  # YES bid .44 ask .47
    books.set("polymarket_us", "B", [(0.40, 100)], [(0.50, 300)])  # YES B ask .50
    p = maker_price(0.44, 0.47, 0.50, fees, "kalshi", "polymarket_us", 0.005)
    assert p is not None and p <= 0.45
    broker = PaperBroker(books, fees, trades=Prints())
    plan = ExecPlan("opp5", 50, [], meta={"match_id": "g1"})
    tid = await start_maker(
        plan,
        ExLeg("kalshi", "A", "yes", p),
        ExLeg("polymarket_us", "B", "yes", 0.50),
        broker,
        risk,
        rec,
    )
    assert rec.trades[tid]["status"] == "open"
    assert await poll_makers(broker, rec) == 0  # nothing traded through
    books.set("kalshi", "A", [(0.40, 100)], [(1 - p + 0.01, 100)])  # ask strictly below p
    assert await poll_makers(broker, rec) >= 1
    t = rec.trades[tid]
    assert t["status"] == "hedged" and t["meta"]["hedged"] == 50
    roles = [lg["role"] for lg in rec.legs if lg["trade_id"] == tid]
    assert roles == ["maker", "maker", "hedge"]
    assert rec.legs[1]["execution"] == "simulated, conservative"


async def test_paper_fills_consume_liquidity():
    books = Books()
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 100)])  # 100 YES at 0.45
    broker = PaperBroker(books)
    assert (await broker.place(_o()))["status"] == "filled"
    assert (await broker.place(_o()))["status"] == "rejected"  # only 20 left at 0.45
    # buying YES and selling NO hit the same physical NO bids
    r = await broker.place(_o(side="no", action="sell", count=30, px=0.55, tif="ioc"))
    assert r["filled"] == 20
    # a fresh fetch showing the same level does not give the liquidity back...
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 100)])
    assert (await broker.place(_o(count=1, tif="ioc")))["filled"] == 0
    # ...until the venue shows the level gone (the quote we took is no longer there)
    books.set("kalshi", "A", [(0.40, 500)], [(0.54, 100)])
    await broker.fresh_book("kalshi", "A")
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 100)])
    assert (await broker.place(_o(count=100)))["status"] == "filled"
