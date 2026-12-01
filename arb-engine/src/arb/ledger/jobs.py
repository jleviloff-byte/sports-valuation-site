"""Ledger jobs: settlement polling and mark-to-market of open positions."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from arb.execution.broker import BookSource
from arb.ledger.store import OPEN, Ledger, _ts
from arb.math.fees import FeeRegistry

log = logging.getLogger(__name__)
DISAGREE_TOL = 0.005


class ResultSource(Protocol):
    async def get_result(self, venue: str, market_id: str) -> dict[str, Any] | None: ...


def side_value(yes_value: float, side: str) -> float:
    return yes_value if side == "yes" else 1.0 - yes_value


async def settle(
    ledger: Ledger, results: ResultSource, due_within_h: float | None = None
) -> dict[str, int]:
    """Settle every open/hedged trade whose markets have all settled on their venues.

    Writes one settlements row and one settlement_payout entry per position, then a new trade
    version with status 'settled'. Flags venues_disagree when the hedged legs' values do not
    sum to $1 per pair (the two venues settled the same game differently).
    """
    out = {"checked": 0, "settled": 0, "disagree": 0}
    cache: dict[tuple[str, str], dict | None] = {}
    horizon = None
    if due_within_h is not None:
        horizon = (datetime.now(UTC) + timedelta(hours=due_within_h)).replace(tzinfo=None)
    for t in ledger.current_trades(f"t.status IN {OPEN}"):
        sa = t.get("settle_at")
        if horizon is not None and sa and sa > horizon.isoformat():
            continue  # long-dated: checked by the daily full sweep, not every cycle
        pos = ledger.positions(t["trade_id"])
        if not pos:
            continue  # e.g. a maker quote with no fills yet
        out["checked"] += 1
        res = {}
        for key in pos:
            ck = (key[0], key[1])
            if ck not in cache:
                try:
                    cache[ck] = await results.get_result(*ck)
                except Exception as e:  # noqa: BLE001
                    log.warning("result fetch failed %s: %s", ck, type(e).__name__)
                    cache[ck] = None
            if cache[ck] is None:
                break
            res[key] = cache[ck]
        if len(res) != len(pos):
            continue
        values = {k: side_value(r["yes_value"], k[2]) for k, r in res.items()}
        disagree, note = False, ""
        venues = {k[0] for k in pos}
        if len(pos) == 2 and len(venues) == 2:
            total = sum(values.values())
            if abs(total - 1.0) > DISAGREE_TOL:
                disagree = True
                note = "; ".join(
                    f"{k[0]} {k[2]} {k[1]} -> {res[k]['result']} ({values[k]:.2f})" for k in pos
                )
                note = f"hedged legs pay {total:.2f} per pair, not 1.00: {note}"
        for key, qty in pos.items():
            payout = round(qty * values[key], 6)
            ledger._ins(
                "settlements",
                trade_id=t["trade_id"],
                venue=key[0],
                market_id=key[1],
                side=key[2],
                qty=qty,
                result=res[key]["result"],
                settle_value=values[key],
                payout=payout,
                settled_at=_ts(res[key].get("settled_at")) if res[key].get("settled_at") else _ts(),
                venues_disagree=int(disagree),
                mismatch_note=note,
                recorded_at=_ts(),
            )
            if payout:
                ledger.cash(
                    t["trade_id"],
                    None,
                    "settlement_payout",
                    payout,
                    f"{key[0]} {key[1]} {key[2]} x{qty} settled {values[key]:.4f}",
                    venue=key[0],
                )
        ledger.set_status(
            t["trade_id"],
            "settled",
            ("VENUES DISAGREE: " + note) if disagree else "settled",
            venues_disagree=disagree,
        )
        out["settled"] += 1
        out["disagree"] += int(disagree)
    return out


def bid_value(book, side: str, qty: int, fee_model) -> tuple[float, int]:
    """Proceeds from selling qty now (walk bids, minus taker fee per level)."""
    left, val = qty, 0.0
    bids = book.bids(side)
    if bids and all(lv.size <= 0 for lv in bids):  # top of book only (listing): no depth
        p = bids[0].price
        return qty * p - fee_model.exchange_fee(qty, p), qty
    for lv in bids:
        if left <= 0:
            break
        take = int(min(left, lv.size))
        val += take * lv.price - fee_model.exchange_fee(take, lv.price)
        left -= take
    return val, qty - left


async def mark_to_market(
    ledger: Ledger,
    books: BookSource,
    fees: FeeRegistry,
    min_interval_s: float = 120.0,
) -> int:
    """Append a mark per open position: value at mid, and at what we could sell for now."""
    last = ledger.latest_marks()
    cutoff = (
        datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=min_interval_s)
    ).isoformat()
    n = 0
    for t in ledger.current_trades(f"t.status IN {OPEN}"):
        for key, qty in ledger.positions(t["trade_id"]).items():
            if qty <= 0:
                continue
            prev = last.get((t["trade_id"], *key))
            if prev is not None and prev["qty"] == qty and prev["marked_at"] > cutoff:
                continue
            peek = getattr(books, "peek_book", None)
            book = peek(key[0], key[1]) if peek else None  # this cycle's book, no request
            if book is None:
                try:
                    book = await books.get_book(key[0], key[1])
                except Exception as e:  # noqa: BLE001
                    log.warning("mark book failed %s: %s", key, type(e).__name__)
                    continue
            bid, ask = book.best_bid(key[2]), book.best_ask(key[2])
            if bid is None and ask is None:
                continue
            mid = (bid + ask) / 2 if bid is not None and ask is not None else (bid or ask)
            vb, _ = bid_value(book, key[2], qty, fees.for_market(key[0], key[1]))
            ledger.record_mark(t["trade_id"], key, qty, mid, bid, round(qty * mid, 6), round(vb, 6))
            n += 1
    return n
