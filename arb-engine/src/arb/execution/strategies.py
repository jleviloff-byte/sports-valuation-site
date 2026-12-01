"""Execution strategies for prediction-market legs only.

A. Taker-taker: thinnest leg first (IOC), then the other leg (IOC) sized to what leg 1 got.
   Any leg-1 contracts left unhedged are unwound at the current bid (IOC, fees charged) and
   recorded as their own unwind leg and cash entries. Contracts that cannot be sold stay open.
B. Maker-taker: rest a bid (GTC) on one venue; each simulated maker fill is hedged right away
   with an IOC taker on the other venue. Hedge shortfall is unwound like A.

Every order, fill and cash movement goes through a Recorder (the ledger).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Protocol

from arb.execution.broker import Broker, new_client_id
from arb.math.fees import FeeRegistry
from arb.risk.manager import RiskError, RiskManager
from arb.safety import mode_label
from arb.storage.db import now

log = logging.getLogger(__name__)
TICK = 0.01
HEDGE_SLIPPAGE_CAP = 0.02  # B: pay at most 2c/contract worse than break-even before unwinding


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
    meta: dict[str, Any] = field(default_factory=dict)  # sport, game, edges, detected_at


class Recorder(Protocol):
    def new_trade(self, strategy: str, mode: str, plan: ExecPlan, **meta: Any) -> str: ...

    def record_leg(self, trade_id: str, leg: dict[str, Any], leg_id: str | None = None) -> str: ...

    def cash(
        self,
        trade_id: str,
        leg_id: str | None,
        kind: str,
        amount: float,
        note: str = "",
        realized: float | None = None,
    ) -> None: ...

    def set_status(self, trade_id: str, status: str, notes: str = "", **meta: Any) -> None: ...

    def open_makers(self) -> list[dict[str, Any]]: ...


async def _send(
    broker: Broker, leg: ExLeg, action: str, count: int, price: float, tif: str
) -> tuple[dict, dict]:
    order = {
        "venue": leg.venue,
        "market_id": leg.market_id,
        "side": leg.side,
        "action": action,
        "count": int(count),
        "limit_price": round(price, 4),
        "tif": tif,
        "client_order_id": new_client_id(),
    }
    res = await broker.place(order)
    return order, res


def _leg_row(order: dict, res: dict, role: str, order_type: str) -> dict[str, Any]:
    return {
        "venue": order["venue"],
        "market_id": order["market_id"],
        "side": order["side"],
        "action": order["action"],
        "role": role,
        "order_type": order_type,
        "tif": order["tif"],
        "limit_price": order["limit_price"],
        "qty_ordered": order["count"],
        "qty_filled": int(res.get("filled", 0)),
        "fill_price": round(res.get("avg_price", 0.0), 6) if res.get("filled") else None,
        "fee": round(res.get("fee", 0.0), 4),
        "placed_at": res.get("placed_at") or now(),
        "filled_at": res.get("filled_at"),
        "cancelled_at": res.get("cancelled_at"),
        "status": res.get("status", ""),
        "order_id": str(res.get("order_id", "")),
        "client_order_id": order["client_order_id"],
        "execution": res.get("execution", "simulated"),
        "snapshot": res.get("snapshot"),
    }


def _book_buy(rec: Recorder, tid: str, lid: str, qty: int, price: float, fee: float, what: str):
    if qty > 0:
        rec.cash(tid, lid, "stake", -round(qty * price, 6), f"{what}: buy {qty} @ {price:.4f}")
    if fee:
        rec.cash(tid, lid, "fee", -round(fee, 6), f"{what} fee")


async def unwind(
    rec: Recorder,
    broker: Broker,
    tid: str,
    leg: ExLeg,
    qty: int,
    basis_price: float,
) -> int:
    """Sell `qty` of a filled leg at the current bid (IOC, walks depth). Returns unsold qty."""
    if qty <= 0:
        return 0
    order, u = await _send(broker, leg, "sell", qty, TICK, "ioc")
    lid = rec.record_leg(tid, _leg_row(order, u, "unwind", "taker"))
    sold = int(u.get("filled", 0))
    if sold:
        proceeds = sold * u["avg_price"]
        rec.cash(
            tid,
            lid,
            "unwind_proceeds",
            round(proceeds, 6),
            f"unwind: sell {sold} @ {u['avg_price']:.4f} (basis {basis_price:.4f})",
            realized=round(proceeds - sold * basis_price, 6),
        )
    if u.get("fee"):
        rec.cash(tid, lid, "fee", -round(u["fee"], 6), "unwind fee")
    return qty - sold


async def taker_taker(plan: ExecPlan, broker: Broker, risk: RiskManager, rec: Recorder) -> str:
    tid = rec.new_trade("A", mode_label(broker.mode), plan)
    est_cost = sum(leg.limit_price for leg in plan.legs) * plan.contracts
    try:
        risk.check_trade(est_cost, broker.mode)
    except RiskError as e:
        rec.set_status(tid, "failed", f"blocked by risk: {e}")
        return tid
    l1, l2 = sorted(plan.legs, key=lambda lg: lg.depth_at_limit)  # thinnest first
    o1, r1 = await _send(broker, l1, "buy", plan.contracts, l1.limit_price, "ioc")
    id1 = rec.record_leg(tid, _leg_row(o1, r1, "entry", "taker"))
    f1 = int(r1.get("filled", 0))
    if f1 == 0:
        rec.set_status(tid, "failed", f"leg 1 ({l1.venue}) got no fill; no exposure")
        return tid
    _book_buy(rec, tid, id1, f1, r1["avg_price"], r1.get("fee", 0.0), "leg 1")
    o2, r2 = await _send(broker, l2, "buy", f1, l2.limit_price, "ioc")
    id2 = rec.record_leg(tid, _leg_row(o2, r2, "entry", "taker"))
    f2 = int(r2.get("filled", 0))
    _book_buy(rec, tid, id2, f2, r2.get("avg_price", 0.0), r2.get("fee", 0.0), "leg 2")
    naked = await unwind(rec, broker, tid, l1, f1 - f2, r1["avg_price"])
    status = _final_status(f2, naked)
    note = f"leg1 {f1}/{plan.contracts}, leg2 {f2}/{f1}"
    if f1 - f2:
        note += f"; unwound {f1 - f2 - naked}, unsold {naked}"
    rec.set_status(tid, status, note, hedged_qty=f2, naked_qty=naked)
    return tid


async def taker_set(
    plan: ExecPlan, broker: Broker, risk: RiskManager, rec: Recorder, strategy: str = "C"
) -> str:
    """Buy `plan.contracts` of every leg (N legs, IOC, thinnest first). Later legs are sized to
    the complete sets so far; any leg holding more than the final complete-set count is unwound
    at the bid. Used by Strategy C (all outcomes of one exhaustive set on one venue)."""
    tid = rec.new_trade(strategy, mode_label(broker.mode), plan)
    est_cost = sum(leg.limit_price for leg in plan.legs) * plan.contracts
    try:
        risk.check_trade(est_cost, broker.mode)
    except RiskError as e:
        rec.set_status(tid, "failed", f"blocked by risk: {e}")
        return tid
    legs = sorted(plan.legs, key=lambda lg: lg.depth_at_limit)
    target = plan.contracts
    filled: list[tuple[ExLeg, int, float]] = []
    for i, leg in enumerate(legs):
        o, r = await _send(broker, leg, "buy", target, leg.limit_price, "ioc")
        lid = rec.record_leg(tid, _leg_row(o, r, "entry", "taker"))
        f = int(r.get("filled", 0))
        _book_buy(rec, tid, lid, f, r.get("avg_price", 0.0), r.get("fee", 0.0), f"leg {i + 1}")
        filled.append((leg, f, r.get("avg_price", 0.0)))
        target = min(target, f)
        if target == 0:
            break
    sets = min(f for _, f, _ in filled) if len(filled) == len(legs) else 0
    naked = 0
    for leg, f, px in filled:
        naked += await unwind(rec, broker, tid, leg, f - sets, px)
    if sets == 0 and not any(f for _, f, _ in filled):
        rec.set_status(tid, "failed", "first leg got no fill; no exposure")
        return tid
    status = _final_status(sets, naked)
    rec.set_status(
        tid,
        status,
        f"{sets} complete sets of {len(legs)} legs; unsold {naked}",
        hedged_qty=sets,
        naked_qty=naked,
    )
    return tid


def _final_status(hedged: int, naked: int) -> str:
    if naked > 0:
        return "open"  # unhedged contracts held to settlement
    return "hedged" if hedged > 0 else "unwound"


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
    ft_pc = ft.exchange_fee(100, taker_ask) / 100  # per-contract at size 100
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
    rec: Recorder,
    ttl_s: float = 300.0,
) -> str:
    tid = rec.new_trade("B", mode_label(broker.mode), plan)
    est = (maker.limit_price + taker.limit_price) * plan.contracts
    try:
        risk.check_trade(est, broker.mode)
    except RiskError as e:
        rec.set_status(tid, "failed", f"blocked by risk: {e}")
        return tid
    order, res = await _send(broker, maker, "buy", plan.contracts, maker.limit_price, "gtc")
    lid = rec.record_leg(tid, _leg_row(order, res, "maker", "maker"))
    f = int(res.get("filled", 0))  # a GTC that crosses on arrival fills as taker
    _book_buy(rec, tid, lid, f, res.get("avg_price", 0.0), res.get("fee", 0.0), "maker (crossed)")
    meta = {
        "maker_leg_id": lid,
        "maker_order_id": res.get("order_id", ""),
        "maker": vars(maker),
        "taker": vars(taker),
        "expires": (now() + timedelta(seconds=ttl_s)).isoformat(),
        "filled": f,
        "hedged": 0,
        "naked": 0,
        "unwound": 0,
        "game_id": plan.meta.get("match_id", ""),
        "size": plan.contracts,
    }
    if res.get("status") not in {"resting", "partial", "filled"}:
        rec.set_status(tid, "failed", f"maker order {res.get('status')}", **meta)
        return tid
    rec.set_status(tid, "open", f"maker resting {plan.contracts} @ {maker.limit_price:.2f}", **meta)
    if f:
        await _hedge(rec, broker, tid, meta, f, res["avg_price"])
        rec.set_status(tid, "open", "maker crossed on arrival; hedged", **meta)
    return tid


async def _hedge(rec: Recorder, broker: Broker, tid: str, meta: dict, qty: int, px: float) -> None:
    tk = ExLeg(**meta["taker"])
    mk = ExLeg(**meta["maker"])
    cap = min(0.99, round(1.0 - px + HEDGE_SLIPPAGE_CAP, 4))
    order, h = await _send(broker, tk, "buy", qty, cap, "ioc")
    lid = rec.record_leg(tid, _leg_row(order, h, "hedge", "taker"))
    hf = int(h.get("filled", 0))
    _book_buy(rec, tid, lid, hf, h.get("avg_price", 0.0), h.get("fee", 0.0), "hedge")
    left = await unwind(rec, broker, tid, mk, qty - hf, px)
    meta["hedged"] += hf
    meta["unwound"] += qty - hf - left
    meta["naked"] += left


async def poll_makers(broker: Broker, rec: Recorder) -> int:
    """Check every open maker order: simulated fills (conservative rule), hedge, expire."""
    changed = 0
    for t in rec.open_makers():
        tid, meta = t["trade_id"], dict(t["meta"])
        oid = meta.get("maker_order_id", "")
        fills = await broker.poll_resting(oid) if hasattr(broker, "poll_resting") else []
        for f in fills:
            leg = {
                **ExLeg(**meta["maker"]).__dict__,
                "action": "buy",
                "role": "maker",
                "order_type": "maker",
                "tif": "gtc",
                "qty_ordered": f["qty"],
                "qty_filled": f["qty"],
                "fill_price": f["price"],
                "fee": round(f["fee"], 4),
                "placed_at": None,
                "filled_at": f["ts"],
                "status": f"maker_fill:{f['rule']}",
                "order_id": oid,
                "execution": "simulated, conservative",
                "snapshot": {"rule": f["rule"], "ref": f["ref"]},
            }
            leg.pop("depth_at_limit", None)
            leg.pop("label", None)
            lid = rec.record_leg(tid, leg)
            _book_buy(rec, tid, lid, f["qty"], f["price"], f["fee"], f"maker fill ({f['rule']})")
            meta["filled"] += f["qty"]
            await _hedge(rec, broker, tid, meta, f["qty"], f["price"])
            changed += 1
        expired = now().isoformat() > meta["expires"]
        resting = oid in getattr(getattr(broker, "paper", broker), "resting", {})
        if expired or not resting:
            if resting:
                await broker.cancel(meta["maker"]["venue"], oid)
            if meta["filled"] == 0:
                rec.set_status(tid, "failed", "maker expired unfilled", **meta)
            else:
                st = _final_status(meta["hedged"], meta["naked"])
                rec.set_status(
                    tid, st, f"maker filled {meta['filled']}; hedged {meta['hedged']}", **meta
                )
            changed += 1
        elif fills:
            rec.set_status(tid, "open", f"maker filled {meta['filled']} so far", **meta)
    return changed
