"""Brokers: one interface for paper (simulated), demo, and live order placement.

Order dict: {venue, market_id, side: 'yes'|'no', action: 'buy'|'sell', count: int,
             limit_price: float (dollars), tif: 'fok'|'ioc'|'gtc', client_order_id}
Fill dict:  {order_id, status: 'filled'|'partial'|'rejected'|'resting'|'canceled',
             filled: int, avg_price: float, fee: float, snapshot: dict | None}

Paper simulation rules (see DECISIONS.md):
- Taker: walk the book fetched at the moment of placement, up to the limit, charging the
  venue/market fee model per price level. FOK rejects if size is short; IOC fills partially.
- Liquidity consumption: paper fills never move the real book, so every contract a paper fill
  takes is subtracted from the physical bid ladder it came from (buy YES at p takes NO bids at
  1-p). The deduction lasts until the venue's book shows that level gone or smaller, so no two
  paper orders can ever fill against the same displayed quote.
- Maker (GTC remainder): we join the back of the queue. A resting buy of `side` at p fills only
  (a) from public trade prints where a seller of `side` traded through p (price < p: fills up to
  the print size) or at p (after the displayed queue ahead of us at placement is used up), or
  (b) when the opposite side of the book moves strictly through p (ask < p): fills up to the
  displayed size priced below p. A seller arriving exactly at p with no print is not a fill.
"""

from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from arb import safety
from arb.math.fees import FeeRegistry
from arb.models import BinaryBook

EPS = 1e-9


class BookSource(Protocol):
    async def get_book(self, venue: str, market_id: str) -> BinaryBook: ...


class Broker(Protocol):
    mode: str

    async def place(self, order: dict[str, Any]) -> dict[str, Any]: ...

    async def cancel(self, venue: str, order_id: str) -> dict[str, Any]: ...


def new_client_id() -> str:
    return f"arb-{uuid.uuid4().hex[:16]}"


def _utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _physical(side: str, action: str, price: float) -> tuple[str, float]:
    """Which bid ladder a taker order consumes, and at what price on that ladder.

    buy YES @p  -> NO bids @1-p     sell YES @p -> YES bids @p
    buy NO  @q  -> YES bids @1-q    sell NO  @q -> NO bids @q
    """
    if action == "buy":
        return ("no_bids" if side == "yes" else "yes_bids"), round(1.0 - price, 4)
    return ("yes_bids" if side == "yes" else "no_bids"), round(price, 4)


def snapshot_of(book: BinaryBook, side: str, action: str, depth: int = 10) -> dict[str, Any]:
    lv = book.asks(side) if action == "buy" else book.bids(side)
    return {
        "venue": book.venue,
        "market_id": book.market_id,
        "side": side,
        "book_side": "ask" if action == "buy" else "bid",
        "taken_at": book.ts.isoformat() if book.ts else _utc().isoformat(),
        "levels": [[round(x.price, 4), x.size] for x in lv[:depth]],
        "best_bid": book.best_bid(side),
        "best_ask": book.best_ask(side),
    }


@dataclass
class Resting:
    order_id: str
    venue: str
    market_id: str
    side: str
    price: float
    count: int
    remaining: int
    queue_ahead: float
    placed_at: datetime
    seen_trades: set[str] = field(default_factory=set)
    fills: list[dict[str, Any]] = field(default_factory=list)


class TradeSource(Protocol):
    async def get_trades(self, venue: str, market_id: str, since: datetime) -> list[dict]: ...


class PaperBroker:
    mode = "paper"
    _ids = itertools.count(1)

    def __init__(
        self,
        books: BookSource,
        fees: FeeRegistry | None = None,
        trades: TradeSource | None = None,
    ):
        self.books = books
        self.fees = fees or FeeRegistry()
        self.trades = trades
        self.resting: dict[str, Resting] = {}
        # (venue, market, ladder, price) -> contracts paper fills took from that displayed level
        self.consumed: dict[tuple[str, str, str, float], float] = {}

    # ----- liquidity bookkeeping -----
    def reconcile(self, book: BinaryBook) -> None:
        """Drop deductions whose level is gone; cap deductions at the displayed size."""
        if not book.yes_bids and not book.no_bids:
            return  # empty or failed fetch: keep deductions rather than forget them
        ladders = {"yes_bids": book.yes_bids, "no_bids": book.no_bids}
        for key in [k for k in self.consumed if k[0] == book.venue and k[1] == book.market_id]:
            shown = sum(lv.size for lv in ladders[key[2]] if abs(lv.price - key[3]) < 5e-5)
            if shown <= EPS:
                del self.consumed[key]
            elif self.consumed[key] > shown:
                self.consumed[key] = shown

    def available(self, book: BinaryBook, side: str, action: str, limit: float):
        """(price, qty, key) levels this order may take, after earlier paper fills."""
        lv = book.asks(side) if action == "buy" else book.bids(side)
        out = []
        for x in lv:
            if action == "buy" and x.price > limit + EPS:
                break
            if action == "sell" and x.price < limit - EPS:
                break
            ladder, pp = _physical(side, action, x.price)
            key = (book.venue, book.market_id, ladder, pp)
            q = x.size - self.consumed.get(key, 0.0)
            if q > EPS:
                out.append((round(x.price, 4), q, key))
        return out

    def _take(self, key, qty: float) -> None:
        self.consumed[key] = self.consumed.get(key, 0.0) + qty

    async def fresh_book(self, venue: str, market_id: str) -> BinaryBook:
        book = await self.books.get_book(venue, market_id)
        self.reconcile(book)
        return book

    # ----- orders -----
    async def place(self, order: dict[str, Any]) -> dict[str, Any]:
        venue, mid = order["venue"], order["market_id"]
        side, act = order["side"], order["action"]
        count, limit = int(order["count"]), float(order["limit_price"])
        tif = order.get("tif", "fok")
        book = await self.fresh_book(venue, mid)
        snap = snapshot_of(book, side, act)
        fee_model = self.fees.for_market(venue, mid)
        oid = f"paper-{next(self._ids)}"
        levels = self.available(book, side, act, limit)
        avail = sum(q for _, q, _ in levels)
        base = {"order_id": oid, "snapshot": snap, "placed_at": _utc()}
        if tif == "fok" and avail + EPS < count:
            return base | {"status": "rejected", "filled": 0, "avg_price": 0.0, "fee": 0.0}
        filled, cost, fee = 0, 0.0, 0.0
        for p, q, key in levels:
            take = int(min(q, count - filled))
            if take <= 0:
                break
            filled += take
            self._take(key, take)
            cost += take * p
            fee += fee_model.exchange_fee(take, p)
        res = base | {
            "filled": filled,
            "avg_price": cost / filled if filled else 0.0,
            "fee": round(fee, 4),
            "filled_at": _utc() if filled else None,
        }
        if tif == "gtc" and filled < count:
            own = book.bids(side) if act == "buy" else book.asks(side)
            ahead = sum(x.size for x in own if abs(x.price - limit) < 5e-5)
            self.resting[oid] = Resting(
                oid, venue, mid, side, limit, count, count - filled, ahead, _utc()
            )
            return res | {"status": "resting" if filled == 0 else "partial"}
        status = "filled" if filled == count else ("partial" if filled else "rejected")
        return res | {"status": status}

    async def cancel(self, venue: str, order_id: str) -> dict[str, Any]:
        r = self.resting.pop(order_id, None)
        return {
            "order_id": order_id,
            "status": "canceled",
            "remaining": r.remaining if r else 0,
            "cancelled_at": _utc(),
        }

    async def poll_resting(self, order_id: str) -> list[dict[str, Any]]:
        """Apply the conservative maker-fill rule to one resting buy. Returns new fills."""
        r = self.resting.get(order_id)
        if r is None or r.remaining <= 0:
            return []
        fee_model = self.fees.for_market(r.venue, r.market_id)
        new: list[dict[str, Any]] = []

        def fill(qty: float, rule: str, ref: str) -> None:
            q = int(min(qty, r.remaining))
            if q <= 0:
                return
            r.remaining -= q
            f = {
                "qty": q,
                "price": r.price,
                "fee": fee_model.exchange_fee(q, r.price, maker=True),
                "rule": rule,
                "ref": ref,
                "ts": _utc(),
            }
            r.fills.append(f)
            new.append(f)

        # (a) public trade prints (Kalshi publishes them; Polymarket US has no public feed)
        if self.trades is not None:
            prints = await self.trades.get_trades(r.venue, r.market_id, r.placed_at)
            for t in sorted(prints, key=lambda x: x["ts"]):
                if t["id"] in r.seen_trades or r.remaining <= 0:
                    continue
                r.seen_trades.add(t["id"])
                if t["seller_of"] != r.side:  # only sellers of our side can hit our bid
                    continue
                px, qty = t["price"], t["count"]
                if px < r.price - EPS:
                    fill(qty, "trade_through", t["id"])
                elif abs(px - r.price) < 5e-5:
                    eat = min(r.queue_ahead, qty)
                    r.queue_ahead -= eat
                    fill(qty - eat, "trade_at_price_after_queue", t["id"])
        # (b) opposite side moved strictly through our price. Check the in-memory book first
        # (no request); fetch the full book only when it shows a possible fill.
        peek = getattr(self.books, "peek_book", None)
        top = peek(r.venue, r.market_id) if peek else None
        if top is not None:
            ask = top.best_ask(r.side)
            if ask is None or ask >= r.price - EPS:
                return self._done(order_id, new)
        if r.remaining > 0:
            book = await self.fresh_book(r.venue, r.market_id)
            own = book.bids(r.side)
            shown_at = sum(x.size for x in own if abs(x.price - r.price) < 5e-5)
            r.queue_ahead = min(r.queue_ahead, shown_at)  # cancels ahead of us, never adds
            for p, q, key in self.available(book, r.side, "buy", r.price - 0.0001):
                if r.remaining <= 0:
                    break
                take = int(min(q, r.remaining))
                fill(take, "book_through", f"ask {p:.4f}")
                self._take(key, take)
        return self._done(order_id, new)

    def _done(self, order_id: str, new: list[dict[str, Any]]) -> list[dict[str, Any]]:
        r = self.resting.get(order_id)
        if r is not None and r.remaining <= 0:
            self.resting.pop(order_id, None)
        return new


class ConnectorBroker:
    """Routes orders to venue TradingConnectors.

    demo: Kalshi orders go to the Kalshi demo exchange (play money). Venues without a sandbox
          (Polymarket US) are simulated by the paper broker. Everything is labeled DEMO.
    live: every order passes safety.assert_order_allowed first. With LIVE_TRADING_ENABLED
          False (the only shipped value) each order raises LiveTradingLocked and is logged.
    """

    def __init__(self, mode: str, connectors: dict[str, Any], paper: PaperBroker | None = None):
        assert mode in {"demo", "live"}
        self.mode = mode
        self.connectors = connectors
        self.paper = paper

    def _route_demo(self, venue: str) -> Any | None:
        conn = self.connectors.get(venue)
        if conn is not None and getattr(conn, "env_label", safety.LIVE) == safety.DEMO:
            return conn
        return None

    async def place(self, order: dict[str, Any]) -> dict[str, Any]:
        venue = order["venue"]
        if self.mode == "live":
            safety.assert_order_allowed(venue, safety.LIVE, order, "ConnectorBroker.place")
            return await self.connectors[venue].place_order(order)
        conn = self._route_demo(venue)
        if conn is None:
            if self.paper is None:
                raise RuntimeError(f"DEMO: no sandbox for {venue} and no paper simulator")
            res = await self.paper.place(order)
            return dict(res, execution="simulated")
        res = await conn.place_order(order)
        return dict(res, execution="kalshi-demo")

    async def cancel(self, venue: str, order_id: str) -> dict[str, Any]:
        if self.mode == "demo" and self._route_demo(venue) is None and self.paper:
            return await self.paper.cancel(venue, order_id)
        return await self.connectors[venue].cancel_order(order_id)

    async def poll_resting(self, order_id: str) -> list[dict[str, Any]]:
        if self.paper and order_id in self.paper.resting:
            return await self.paper.poll_resting(order_id)
        return []  # real demo fills arrive via the venue; see BLOCKERS.md (needs a demo key)
