"""Brokers: one interface for paper (simulated), demo, and live order placement.

Order dict: {venue, market_id, side: 'yes'|'no', action: 'buy'|'sell', count: int,
             limit_price: float (dollars), tif: 'fok'|'ioc'|'gtc', client_order_id}
Fill dict:  {order_id, status: 'filled'|'partial'|'rejected'|'resting'|'canceled',
             filled: int, avg_price: float, fee: float}
"""

from __future__ import annotations

import itertools
import uuid
from typing import Any, Protocol

from arb.math.fees import FeeRegistry
from arb.models import BinaryBook


class BookSource(Protocol):
    async def get_book(self, venue: str, market_id: str) -> BinaryBook: ...


class Broker(Protocol):
    mode: str

    async def place(self, order: dict[str, Any]) -> dict[str, Any]: ...

    async def cancel(self, venue: str, order_id: str) -> dict[str, Any]: ...


def new_client_id() -> str:
    return f"arb-{uuid.uuid4().hex[:16]}"


class PaperBroker:
    """Simulates fills against the current book. Taker orders walk depth up to the limit.

    GTC orders that do not cross rest locally; the paper maker engine decides later fills.
    """

    mode = "paper"
    _ids = itertools.count(1)

    def __init__(self, books: BookSource, fees: FeeRegistry | None = None):
        self.books = books
        self.fees = fees or FeeRegistry()
        self.resting: dict[str, dict[str, Any]] = {}
        # paper liquidity we already took: (venue, market, book side, price) -> (qty, time)
        self.consumed: dict[tuple, tuple[float, float]] = {}
        self.consume_ttl_s = 120.0

    def _taken(self, key: tuple) -> float:
        import time

        q, t = self.consumed.get(key, (0.0, 0.0))
        return q if time.monotonic() - t < self.consume_ttl_s else 0.0

    def _take(self, key: tuple, qty: float) -> None:
        import time

        self.consumed[key] = (self._taken(key) + qty, time.monotonic())

    async def place(self, order: dict[str, Any]) -> dict[str, Any]:
        book = await self.books.get_book(order["venue"], order["market_id"])
        side, count, limit = order["side"], int(order["count"]), float(order["limit_price"])
        fee_model = self.fees.for_venue(order["venue"])
        oid = f"paper-{next(self._ids)}"
        venue, mid, act = order["venue"], order["market_id"], order["action"]
        if act == "buy":
            raw = [(lv.price, lv.size) for lv in book.asks(side) if lv.price <= limit + 1e-9]
        else:
            raw = [(lv.price, lv.size) for lv in book.bids(side) if lv.price >= limit - 1e-9]
        # Paper fills do not move the real book; subtract what earlier paper fills already took.
        levels = [(p, q - self._taken((venue, mid, act, side, p))) for p, q in raw]
        levels = [(p, q) for p, q in levels if q > 0]
        avail = sum(q for _, q in levels)
        tif = order.get("tif", "fok")
        if tif == "fok" and avail < count:
            return {
                "order_id": oid,
                "status": "rejected",
                "filled": 0,
                "avg_price": 0.0,
                "fee": 0.0,
            }
        filled, cost, fee = 0, 0.0, 0.0
        for p, q in levels:
            take = int(min(q, count - filled))
            if take <= 0:
                break
            filled += take
            self._take((venue, mid, act, side, p), take)
            cost += take * p
            fee += fee_model.exchange_fee(take, p)
        if tif == "gtc" and filled < count:
            rest = dict(order, order_id=oid, remaining=count - filled)
            self.resting[oid] = rest
            status = "resting" if filled == 0 else "partial"
        else:
            status = "filled" if filled == count else ("partial" if filled else "rejected")
        return {
            "order_id": oid,
            "status": status,
            "filled": filled,
            "avg_price": cost / filled if filled else 0.0,
            "fee": fee,
        }

    async def cancel(self, venue: str, order_id: str) -> dict[str, Any]:
        self.resting.pop(order_id, None)
        return {"order_id": order_id, "status": "canceled"}


class ConnectorBroker:
    """Routes orders to a venue TradingConnector (demo or live)."""

    def __init__(self, mode: str, connectors: dict[str, Any]):
        assert mode in {"demo", "live"}
        self.mode = mode
        self.connectors = connectors

    async def place(self, order: dict[str, Any]) -> dict[str, Any]:
        return await self.connectors[order["venue"]].place_order(order)

    async def cancel(self, venue: str, order_id: str) -> dict[str, Any]:
        return await self.connectors[venue].cancel_order(order_id)
