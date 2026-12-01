import pytest

from arb.config import Settings
from arb.execution.broker import PaperBroker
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


async def test_taker_taker_fills_and_locks_profit(env):
    s, db, risk = env
    books = Books()
    # Kalshi: buy YES A at 0.45 (no bid 0.55). Poly: buy YES B at 0.48 (no bid 0.52).
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 100)])
    books.set("polymarket_us", "B", [(0.45, 500)], [(0.52, 200)])
    plan = ExecPlan(
        "opp1",
        100,
        [ExLeg("kalshi", "A", "yes", 0.45, 100), ExLeg("polymarket_us", "B", "yes", 0.48, 200)],
    )
    t = await taker_taker(plan, PaperBroker(books), risk, db)
    assert t.status == "filled"
    assert t.cost == pytest.approx(93.0)
    assert t.locked_pnl == pytest.approx(100 - 93 - t.fees)


async def test_leg2_failure_unwinds(env):
    s, db, risk = env
    books = Books()
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 50)])  # thin: 50 at 0.45
    books.set("polymarket_us", "B", [(0.45, 500)], [(0.52, 10)])  # thinner
    plan = ExecPlan(
        "opp2",
        40,
        [ExLeg("kalshi", "A", "yes", 0.45, 50), ExLeg("polymarket_us", "B", "yes", 0.48, 10)],
    )
    t = await taker_taker(plan, PaperBroker(books), risk, db)
    assert t.status == "failed"  # thinnest leg went first and failed: no exposure
    plan.legs[1].depth_at_limit = 999  # force kalshi first, then poly fails
    t = await taker_taker(plan, PaperBroker(books), risk, db)
    assert t.status == "unwound" and t.locked_pnl < 0


async def test_caps_and_kill(env):
    s, db, risk = env
    books = Books()
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 1000)])
    books.set("polymarket_us", "B", [(0.45, 500)], [(0.52, 1000)])
    big = ExecPlan(
        "opp3",
        500,
        [ExLeg("kalshi", "A", "yes", 0.45, 1000), ExLeg("polymarket_us", "B", "yes", 0.48, 1000)],
    )
    assert (await taker_taker(big, PaperBroker(books), risk, db)).status == "blocked"
    risk.engage_kill("test")
    small = ExecPlan("opp4", 10, big.legs)
    assert (await taker_taker(small, PaperBroker(books), risk, db)).status == "blocked"
    risk.release_kill()
    assert (await taker_taker(small, PaperBroker(books), risk, db)).status == "filled"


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


async def test_maker_taker_trade_through(env):
    s, db, risk = env
    fees = FeeRegistry()
    books = Books()
    # Kalshi YES A: bid .44 ask .47 ; Poly YES B ask .50
    books.set("kalshi", "A", [(0.44, 100)], [(0.53, 100)])
    books.set("polymarket_us", "B", [(0.40, 100)], [(0.50, 300)])
    p = maker_price(0.44, 0.47, 0.50, fees, "kalshi", "polymarket_us", 0.005)
    assert p is not None and p <= 0.45
    broker = PaperBroker(books, fees)
    plan = ExecPlan("opp5", 50, [])
    t = await start_maker(
        plan,
        ExLeg("kalshi", "A", "yes", p),
        ExLeg("polymarket_us", "B", "yes", 0.50),
        broker,
        risk,
        db,
    )
    assert t.status == "resting"
    assert await poll_makers(books, broker, db, fees) == 0  # no trade-through yet
    books.set("kalshi", "A", [(0.40, 100)], [(1 - p, 100)])  # ask drops to our price
    assert await poll_makers(books, broker, db, fees) == 1


async def test_paper_fills_consume_liquidity(env):
    s, db, risk = env
    books = Books()
    books.set("kalshi", "A", [(0.40, 500)], [(0.55, 100)])  # 100 YES at 0.45
    broker = PaperBroker(books)
    o = {
        "venue": "kalshi",
        "market_id": "A",
        "side": "yes",
        "action": "buy",
        "count": 80,
        "limit_price": 0.45,
        "tif": "fok",
        "client_order_id": "x",
    }
    assert (await broker.place(o))["status"] == "filled"
    assert (await broker.place(o))["status"] == "rejected"  # only 20 left at 0.45
