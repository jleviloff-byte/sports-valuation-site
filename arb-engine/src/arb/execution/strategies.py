"""Execution strategies for prediction-market legs only.

A. Taker-taker: thinner leg first with FOK; if leg 2 fails, unwind leg 1 at market (IOC sell).
B. Maker-taker: rest a limit on the venue with the cheaper maker fee; when it fills, hedge as
   taker on the other venue. Paper fills use a conservative trade-through rule: the resting
   bid fills only when a later book shows the ask at or below our price.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from arb.execution.broker import BookSource, Broker, new_client_id
from arb.math.fees import FeeRegistry
from arb.risk.manager import RiskError, RiskManager
from arb.storage.db import DB, OrderRecord, PaperTrade, now

log = logging.getLogger(__name__)
TICK = 0.01


@dataclass
class ExLeg:
    venue: str
    market_id: str
    side: str  # 'yes' | 'no'
    limit_price: float  # worst acceptable price for this leg
    depth_at_limit: float = 0.0
    label: str = ""


@dataclass
class ExecPlan:
    opp_key: str
    contracts: int
    legs: list[ExLeg]
    expected_profit: float = 0.0
    data_source: str = "live"
    meta: dict[str, Any] = field(default_factory=dict)


def _record_order(
    db: DB,
    mode: str,
    leg: ExLeg,
    action: str,
    count: int,
    price: float,
    tif: str,
    cid: str,
    res: dict,
) -> None:
    with db.session() as s:
        s.add(
            OrderRecord(
                mode=mode,
                venue=leg.venue,
                market_id=leg.market_id,
                side=f"{action}:{leg.side}",
                price=price,
                count=count,
                tif=tif,
                client_order_id=cid,
                venue_order_id=str(res.get("order_id", "")),
                status=res.get("status", ""),
                filled=int(res.get("filled", 0)),
            )
        )
        s.commit()


async def _send(
    broker: Broker, db: DB, leg: ExLeg, action: str, count: int, price: float, tif: str
) -> dict:
    cid = new_client_id()
    order = {
        "venue": leg.venue,
        "market_id": leg.market_id,
        "side": leg.side,
        "action": action,
        "count": count,
        "limit_price": price,
        "tif": tif,
        "client_order_id": cid,
    }
    res = await broker.place(order)
    _record_order(db, broker.mode, leg, action, count, price, tif, cid, res)
    return res


async def taker_taker(plan: ExecPlan, broker: Broker, risk: RiskManager, db: DB) -> PaperTrade:
    est_cost = sum(leg.limit_price for leg in plan.legs) * plan.contracts
    trade = PaperTrade(
        opp_key=plan.opp_key, strategy="A", mode=broker.mode, data_source=plan.data_source, legs=[]
    )
    try:
        risk.check_trade(est_cost, broker.mode)
    except RiskError as e:
        trade.status, trade.notes = "blocked", str(e)
        return _save(db, trade)

    legs = sorted(plan.legs, key=lambda lg: lg.depth_at_limit)  # thinnest first
    fills = []
    for i, leg in enumerate(legs):
        res = await _send(broker, db, leg, "buy", plan.contracts, leg.limit_price, "fok")
        if res["status"] != "filled":
            if i == 0:
                trade.status, trade.notes = "failed", f"leg 1 ({leg.venue}) not filled, no exposure"
                return _save(db, trade)
            # unwind everything filled so far at market
            loss = 0.0
            for done_leg, done in fills:
                u = await _send(broker, db, done_leg, "sell", done["filled"], TICK, "ioc")
                proceeds = u["filled"] * u["avg_price"] - u.get("fee", 0.0)
                loss += done["filled"] * done["avg_price"] + done["fee"] - proceeds
                trade.legs.append(
                    {
                        "venue": done_leg.venue,
                        "unwind_filled": u["filled"],
                        "unwind_price": round(u["avg_price"], 4),
                    }
                )
            trade.status = "unwound"
            trade.locked_pnl = -round(loss, 2)
            trade.notes = f"leg {i + 1} ({leg.venue}) failed; unwound"
            trade.cost = round(sum(d["filled"] * d["avg_price"] for _, d in fills), 2)
            trade.fees = round(sum(d["fee"] for _, d in fills), 2)
            return _save(db, trade)
        fills.append((leg, res))
        trade.legs.append(
            {
                "venue": leg.venue,
                "market_id": leg.market_id,
                "side": leg.side,
                "filled": res["filled"],
                "avg_price": round(res["avg_price"], 4),
                "fee": round(res["fee"], 2),
            }
        )
    cost = sum(r["filled"] * r["avg_price"] for _, r in fills)
    fees = sum(r["fee"] for _, r in fills)
    trade.cost, trade.fees = round(cost, 2), round(fees, 2)
    trade.locked_pnl = round(plan.contracts - cost - fees, 2)
    trade.status = "filled"
    return _save(db, trade)


def maker_price(
    maker_best_bid: float | None,
    maker_best_ask: float | None,
    taker_ask: float,
    fees: FeeRegistry,
    maker_venue: str,
    taker_venue: str,
    min_edge: float,
) -> float | None:
    """Highest maker bid that still locks >= min_edge after both fees; None if impossible."""
    fm, ft = fees.for_venue(maker_venue), fees.for_venue(taker_venue)
    # per-contract fee approximations at size 100 (rounding amortized)
    ft_pc = ft.exchange_fee(100, taker_ask) / 100
    p = 1.0 - taker_ask - ft_pc
    best = None
    price = math.floor(p / TICK) * TICK
    while price >= TICK:
        fm_pc = fm.exchange_fee(100, price, maker=True) / 100
        cost = price + fm_pc + taker_ask + ft_pc
        if (1.0 - cost) / cost >= min_edge:
            best = round(price, 2)
            break
        price -= TICK
    if best is None:
        return None
    if maker_best_bid is not None:
        best = min(best, round(maker_best_bid + TICK, 2))  # just improve the bid
    if maker_best_ask is not None and best >= maker_best_ask - 1e-9:
        return None  # would cross: that is a taker-taker arb, not a maker order
    return best


async def start_maker(
    plan: ExecPlan,
    maker: ExLeg,
    taker: ExLeg,
    broker: Broker,
    risk: RiskManager,
    db: DB,
    ttl_s: float = 300.0,
) -> PaperTrade:
    trade = PaperTrade(
        opp_key=plan.opp_key, strategy="B", mode=broker.mode, data_source=plan.data_source, legs=[]
    )
    est = (maker.limit_price + taker.limit_price) * plan.contracts
    try:
        risk.check_trade(est, broker.mode)
    except RiskError as e:
        trade.status, trade.notes = "blocked", str(e)
        return _save(db, trade)
    res = await _send(broker, db, maker, "buy", plan.contracts, maker.limit_price, "gtc")
    trade.status = "resting" if res["status"] in {"resting", "partial"} else res["status"]
    trade.cost = round(est, 2)
    trade.legs = [
        {
            "role": "maker",
            "venue": maker.venue,
            "market_id": maker.market_id,
            "side": maker.side,
            "price": maker.limit_price,
            "order_id": res["order_id"],
            "expires": (now() + timedelta(seconds=ttl_s)).isoformat(),
        },
        {
            "role": "taker",
            "venue": taker.venue,
            "market_id": taker.market_id,
            "side": taker.side,
            "planned_price": taker.limit_price,
        },
    ]
    trade.notes = f"maker resting {plan.contracts} @ {maker.limit_price:.2f}"
    return _save(db, trade)


async def poll_makers(books: BookSource, broker: Broker, db: DB, fees: FeeRegistry) -> int:
    """Paper maker engine: trade-through fills, then hedge at the current taker ask."""
    from sqlalchemy import select

    changed = 0
    with db.session() as s:
        resting = list(
            s.scalars(
                select(PaperTrade).where(PaperTrade.strategy == "B", PaperTrade.status == "resting")
            )
        )
    for t in resting:
        mk, tk = t.legs[0], t.legs[1]
        contracts = int(round(t.cost / max(mk["price"] + tk["planned_price"], 1e-6)))
        if now().isoformat() > mk["expires"]:
            await broker.cancel(mk["venue"], mk["order_id"])
            t.status, t.notes = "expired", "maker order expired unfilled"
            t.cost = 0.0
            _save(db, t)
            changed += 1
            continue
        mb = await books.get_book(mk["venue"], mk["market_id"])
        ask = mb.best_ask(mk["side"])
        if ask is None or ask > mk["price"] + 1e-9:
            continue
        await broker.cancel(mk["venue"], mk["order_id"])
        maker_fee = fees.for_venue(mk["venue"]).exchange_fee(contracts, mk["price"], maker=True)
        hedge = await _send(broker, db, _leg(tk), "buy", contracts, 0.99, "ioc")
        h_filled = hedge["filled"]
        cost = contracts * mk["price"] + h_filled * hedge["avg_price"]
        fee = maker_fee + hedge["fee"]
        t.cost, t.fees = round(cost, 2), round(fee, 2)
        t.locked_pnl = round(min(contracts, h_filled) - cost - fee, 2) if h_filled else 0.0
        slip = hedge["avg_price"] - tk["planned_price"] if h_filled else None
        t.status = "filled" if h_filled == contracts else ("partial" if h_filled else "naked")
        t.notes = f"maker filled; hedge {h_filled}/{contracts}" + (
            f", slippage {slip:+.3f}" if slip is not None else ""
        )
        _save(db, t)
        changed += 1
    return changed


def _leg(d: dict) -> ExLeg:
    return ExLeg(
        venue=d["venue"],
        market_id=d["market_id"],
        side=d["side"],
        limit_price=d.get("planned_price", d.get("price", 0.99)),
    )


def _save(db: DB, trade: PaperTrade) -> PaperTrade:
    with db.session() as s:
        trade = s.merge(trade)
        s.commit()
        s.refresh(trade)
    return trade
