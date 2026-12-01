"""Opportunity detection across all categories.

One evaluator covers every structure: buy `k` contracts of each leg; a complete set pays
`payout_per_set` dollars for sure.
  A (cross-venue, approved pair, same orientation): YES on one venue + NO on the other, payout 1
    (inverse orientation: YES + YES or NO + NO).
  C (single venue, EXHAUSTIVE set of n outcomes): YES on every outcome, payout 1; or NO on every
    outcome, payout n - 1 (exactly one outcome wins, so n - 1 of the NOs pay).
Fees are charged per price level with each market's fee model (rounded per venue).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from arb.math.fees import FeeModel

MIN_PROFIT = 0.005  # dollars per trade; below this it is float noise, not an arb


@dataclass
class SetLeg:
    venue: str
    market_id: str
    side: str  # 'yes' | 'no'
    asks: list[tuple[float, float]]  # ascending (price, size); size 0 = unknown depth
    fee: FeeModel
    label: str = ""
    price_ts: datetime | None = None
    settle: datetime | None = None

    @property
    def top(self) -> float | None:
        return self.asks[0][0] if self.asks else None


@dataclass
class Evaluation:
    sets: int = 0
    cost: float = 0.0
    fees: float = 0.0
    profit: float = 0.0
    per_leg: list[dict] = field(default_factory=list)
    max_profitable_sets: int = 0
    depth_known: bool = True


def _walk(asks, k: int, fee: FeeModel) -> tuple[float, float, float, bool]:
    """(cost, fee, worst price) to buy k; ok=False if depth runs out."""
    left, cost, fees, worst = k, 0.0, 0.0, 0.0
    for p, q in asks:
        if left <= 0:
            break
        take = left if q <= 0 else min(left, int(q))  # size 0 = unknown: assume enough
        if take <= 0:
            continue
        cost += take * p
        fees += fee.exchange_fee(take, p)
        worst = p
        left -= take
    return cost, fees, worst, left <= 0


def evaluate(legs: list[SetLeg], payout_per_set: float, budget: float) -> Evaluation:
    if not legs or any(not lg.asks for lg in legs):
        return Evaluation()
    known = all(all(q > 0 for _, q in lg.asks) for lg in legs)
    cap = min(
        (sum(int(q) for _, q in lg.asks) for lg in legs if all(q > 0 for _, q in lg.asks)),
        default=10**7,
    )
    top_cost = sum(lg.asks[0][0] for lg in legs)

    def spend(k: int) -> float | None:
        tot = 0.0
        for lg in legs:
            c, f, _, full = _walk(lg.asks, k, lg.fee)
            if not full:
                return None
            tot += c + f
        return tot

    # largest k whose cost plus fees fits the budget (binary search; spend is increasing in k)
    lo, hi = 0, max(1, min(cap, int(budget / max(top_cost, 1e-6) + 1e-9)))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        sp = spend(mid)
        if sp is not None and sp <= budget + 1e-9:
            lo = mid
        else:
            hi = mid - 1
    k_budget = lo
    points = {1, k_budget} - {0}
    for lg in legs:
        run = 0
        for _, q in lg.asks:
            if q > 0:
                run += int(q)
                points.add(run)
    best = Evaluation(depth_known=known)
    max_prof = 0
    for k in sorted(x for x in points if 1 <= x <= cap):
        tot_c = tot_f = 0.0
        per = []
        ok = True
        for lg in legs:
            c, f, w, full = _walk(lg.asks, k, lg.fee)
            ok &= full
            tot_c, tot_f = tot_c + c, tot_f + f
            per.append({"cost": c, "fee": f, "worst": w})
        if not ok:
            break
        profit = k * payout_per_set - tot_c - tot_f
        if profit > MIN_PROFIT:
            max_prof = k
        if tot_c + tot_f <= budget + 1e-9 and profit > best.profit:
            best = Evaluation(k, tot_c, tot_f, profit, per, 0, known)
    best.max_profitable_sets = max_prof
    return best


@dataclass
class Opp:
    strategy: str  # A | C
    key: str
    category: str
    title: str
    legs: list[SetLeg]
    payout_per_set: float
    ev: Evaluation
    gross_edge: float
    ref: dict[str, Any] = field(default_factory=dict)  # pair_id / group_id, side

    @property
    def net_edge(self) -> float:
        spent = self.ev.cost + self.ev.fees
        return self.ev.profit / spent if spent > 0 else -1.0

    @property
    def venues(self) -> list[str]:
        return sorted({lg.venue for lg in self.legs})

    @property
    def settle(self) -> datetime | None:
        s = [lg.settle for lg in self.legs if lg.settle]
        return max(s) if s else None

    def days_to_settle(self, now: datetime | None = None) -> float | None:
        if self.settle is None:
            return None
        now = now or datetime.now(UTC)
        st = self.settle if self.settle.tzinfo else self.settle.replace(tzinfo=UTC)
        return max((st - now).total_seconds() / 86400, 1 / 24)  # at least one hour

    def annualized(self, now: datetime | None = None) -> float | None:
        """Simple annualized return on the capital locked until settlement."""
        d = self.days_to_settle(now)
        if d is None or self.ev.sets == 0:
            return None
        return self.net_edge * 365.0 / d

    def capital_by_venue(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for lg, p in zip(self.legs, self.ev.per_leg, strict=False):
            out[lg.venue] = round(out.get(lg.venue, 0.0) + p["cost"] + p["fee"], 2)
        return out


def opp_key(strategy: str, legs: list[SetLeg]) -> str:
    s = strategy + "|" + "|".join(sorted(f"{lg.venue}:{lg.market_id}:{lg.side}" for lg in legs))
    return hashlib.sha1(s.encode()).hexdigest()[:16]


def gross(legs: list[SetLeg], payout: float) -> float:
    tops = [lg.top for lg in legs]
    if any(t is None or t <= 0 for t in tops):
        return -1.0
    return payout / sum(tops) - 1.0


def quick_net(legs: list[SetLeg], payout: float, k: int = 100) -> float:
    """Cheap screen at top of book (fees at k contracts) before the full walk."""
    tops = [lg.top for lg in legs]
    if any(t is None for t in tops):
        return -1.0
    cost = sum(tops) + sum(lg.fee.exchange_fee(k, lg.top) / k for lg in legs)
    return payout / cost - 1.0 if cost > 0 else -1.0
