"""Arbitrage detection, stake sizing, and orderbook depth walking.

Model: N mutually exclusive, exhaustive outcomes. We buy each outcome once. Sizing targets an
equal gross payout P on every outcome:
  * exchange leg: buy floor(P) contracts, each pays $1 (integer contracts),
  * sportsbook leg: stake = ceil_to_cent(P / decimal_odds), payout truncated to cents.
Total cost = stakes + fees. Guaranteed profit = min(payout_i) - total cost.

Gross edge ignores fees and rounding: 1 / sum(1/d_i) - 1.
Net edge is guaranteed profit / total cost at the evaluated size.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum

from arb.math.fees import ZERO, FeeModel, ceil_cents


class LegKind(StrEnum):
    EXCHANGE = "exchange"
    SPORTSBOOK = "sportsbook"


@dataclass
class Leg:
    outcome_key: str
    venue: str
    kind: LegKind
    decimal_odds: float  # top-of-book; for exchanges = 1 / best ask
    fee: FeeModel = ZERO
    asks: list[tuple[float, float]] | None = None  # exchange depth: (price, contracts)
    max_stake: float | None = None  # sportsbook limit or per-leg cap in dollars
    maker: bool = False
    market_id: str = ""

    @property
    def price(self) -> float:
        return 1.0 / self.decimal_odds


@dataclass
class LegFill:
    outcome_key: str
    venue: str
    kind: LegKind
    contracts: float  # exchange contracts; 0 for sportsbook
    stake: float  # dollars paid excluding fees
    fee: float
    payout: float  # gross payout if this outcome wins
    avg_price: float  # exchange VWAP, or 1/decimal for books

    @property
    def cost(self) -> float:
        return self.stake + self.fee


@dataclass
class Evaluation:
    feasible: bool
    payout_target: float
    fills: list[LegFill] = field(default_factory=list)
    reason: str = ""

    @property
    def total_cost(self) -> float:
        return sum(f.cost for f in self.fills)

    @property
    def total_fees(self) -> float:
        return sum(f.fee for f in self.fills)

    @property
    def profits(self) -> list[float]:
        tc = self.total_cost
        return [f.payout - tc for f in self.fills]

    @property
    def min_profit(self) -> float:
        return min(self.profits) if self.fills else 0.0

    @property
    def net_edge(self) -> float:
        tc = self.total_cost
        return self.min_profit / tc if tc > 0 else 0.0


@dataclass
class ArbResult:
    is_arb: bool
    gross_edge: float  # fraction, e.g. 0.02 = 2%
    net_edge: float  # fraction at the evaluated size, after fees and rounding
    implied_sum: float
    evaluation: Evaluation
    max_profitable_payout: float = 0.0
    best_payout: float = 0.0
    best_profit: float = 0.0

    @property
    def stakes(self) -> dict[str, float]:
        return {f.outcome_key: round(f.stake, 2) for f in self.evaluation.fills}


# ---------- depth walk ----------


def walk_book(asks: list[tuple[float, float]], contracts: float) -> tuple[float, float, list]:
    """Cost to buy `contracts` walking ascending asks.

    Returns (cost_dollars, filled_contracts, [(price, qty), ...] per level used).
    """
    remaining = contracts
    cost = 0.0
    used: list[tuple[float, float]] = []
    for price, size in sorted(asks, key=lambda x: x[0]):
        if remaining <= 0:
            break
        take = min(size, remaining)
        if take <= 0:
            continue
        cost += take * price
        used.append((price, take))
        remaining -= take
    return cost, contracts - remaining, used


def vwap(asks: list[tuple[float, float]], contracts: float) -> float | None:
    cost, filled, _ = walk_book(asks, contracts)
    if filled + 1e-9 < contracts or filled <= 0:
        return None
    return cost / filled


def _exchange_fill(leg: Leg, contracts: int) -> LegFill | None:
    if leg.asks:
        cost, filled, used = walk_book(leg.asks, contracts)
        if filled + 1e-9 < contracts:
            return None
        # Conservative: fee computed and rounded up per price level.
        fee = sum(leg.fee.exchange_fee(q, p, maker=leg.maker) for p, q in used)
    else:
        cost = contracts * leg.price
        fee = leg.fee.exchange_fee(contracts, leg.price, maker=leg.maker)
    if leg.max_stake is not None and cost > leg.max_stake + 1e-9:
        return None
    avg = cost / contracts if contracts else leg.price
    return LegFill(
        leg.outcome_key, leg.venue, leg.kind, contracts, cost, fee, float(contracts), avg
    )


def _book_fill(leg: Leg, payout_target: float) -> LegFill | None:
    stake = ceil_cents(payout_target / leg.decimal_odds)
    if leg.max_stake is not None and stake > leg.max_stake + 1e-9:
        return None
    payout = math.floor(round(stake * leg.decimal_odds * 100.0, 6)) / 100.0
    return LegFill(
        leg.outcome_key,
        leg.venue,
        leg.kind,
        0.0,
        stake,
        leg.fee.bet_fee(stake),
        payout,
        1.0 / leg.decimal_odds,
    )


def evaluate(legs: list[Leg], payout_target: float) -> Evaluation:
    """Size every leg for an equal gross payout and price it with fees and depth."""
    has_exchange = any(leg.kind == LegKind.EXCHANGE for leg in legs)
    target = math.floor(payout_target) if has_exchange else payout_target
    if target <= 0:
        return Evaluation(False, target, reason="size rounds to zero")
    fills: list[LegFill] = []
    for leg in legs:
        fill = (
            _exchange_fill(leg, int(target))
            if leg.kind == LegKind.EXCHANGE
            else _book_fill(leg, target)
        )
        if fill is None:
            return Evaluation(False, target, reason=f"capacity exceeded on {leg.venue}")
        fills.append(fill)
    return Evaluation(True, target, fills)


def gross_edge(legs: list[Leg]) -> tuple[float, float]:
    s = sum(1.0 / leg.decimal_odds for leg in legs)
    return 1.0 / s - 1.0, s


def capacity_payout(legs: list[Leg]) -> float:
    """Upper bound on payout target imposed by depth and per-leg caps."""
    cap = math.inf
    for leg in legs:
        if leg.kind == LegKind.EXCHANGE and leg.asks:
            cap = min(cap, sum(q for _, q in leg.asks))
        if leg.max_stake is not None:
            cap = min(cap, leg.max_stake * leg.decimal_odds)
    return cap


def max_profitable_size(
    legs: list[Leg], hard_cap_payout: float = 50_000.0, max_steps: int = 4000
) -> tuple[float, float, float]:
    """Scan payout sizes. Returns (best_payout, best_profit, max_payout_with_profit>0)."""
    upper = min(capacity_payout(legs), hard_cap_payout)
    if not math.isfinite(upper) or upper < 1:
        upper = max(upper if math.isfinite(upper) else hard_cap_payout, 1.0)
    step = max(1, int(upper // max_steps))
    best_p, best_profit, max_ok = 0.0, 0.0, 0.0
    n = 1
    while n <= upper:
        ev = evaluate(legs, n)
        if not ev.feasible:
            break
        mp = ev.min_profit
        if mp > best_profit:
            best_p, best_profit = ev.payout_target, mp
        if mp > 0.005:
            max_ok = ev.payout_target
        n += step
    return best_p, best_profit, max_ok


def find_arb(legs: list[Leg], budget: float = 100.0, scan_depth: bool = True) -> ArbResult:
    """Detect and size an arb across N mutually exclusive, exhaustive outcomes.

    budget: target total outlay in dollars (before fees). Sizes shrink to respect caps.
    """
    if len(legs) < 2:
        raise ValueError("need at least two outcomes")
    g_edge, s = gross_edge(legs)
    target = budget / s
    target = min(target, capacity_payout(legs))
    ev = evaluate(legs, target)
    best_p = best_profit = max_ok = 0.0
    if scan_depth and g_edge > 0:
        best_p, best_profit, max_ok = max_profitable_size(legs)
    is_arb = ev.feasible and ev.min_profit > 0.005  # at least half a cent, beats float noise
    return ArbResult(
        is_arb=is_arb,
        gross_edge=g_edge,
        net_edge=ev.net_edge if ev.feasible else 0.0,
        implied_sum=s,
        evaluation=ev,
        max_profitable_payout=max_ok,
        best_payout=best_p,
        best_profit=best_profit,
    )
