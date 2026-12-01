"""Fee models, configurable and versioned.

Each model answers: given a fill of `contracts` at `price` (exchange) or a `stake` at a
sportsbook, how many dollars of fees does the bettor pay on top of the stake?

Fee schedules change. Every model carries `version` and `source` so opportunities can be
re-priced later. Verify against docs/research/03_prediction_markets.md and
02_sportsbooks.md before going live.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


def ceil_cents(x: float) -> float:
    """Round up to the next cent, tolerant of float noise (0.07000000001 -> 0.07)."""
    return math.ceil(round(x * 100.0, 6)) / 100.0


def bankers_cents(x: float) -> float:
    """Round half to even at the cent (Polymarket US fee rounding)."""
    return round(round(x * 100.0, 6)) / 100.0


@dataclass(frozen=True)
class FeeModel:
    name: str
    version: str
    source: str

    def exchange_fee(self, contracts: float, price: float, maker: bool = False) -> float:
        return 0.0

    def bet_fee(self, stake: float) -> float:
        return 0.0


@dataclass(frozen=True)
class ProbabilityScaledFee(FeeModel):
    """fee = ceil_to_cent(rate * C * P * (1 - P)). Kalshi's general schedule shape."""

    taker_rate: float = 0.07
    maker_rate: float = 0.0
    multiplier: float = 1.0
    rounding: str = "ceil"  # "ceil" (Kalshi) or "bankers" (Polymarket US)

    def exchange_fee(self, contracts: float, price: float, maker: bool = False) -> float:
        rate = (self.maker_rate if maker else self.taker_rate) * self.multiplier
        if rate <= 0 or contracts <= 0:
            return 0.0
        raw = rate * contracts * price * (1.0 - price)
        return bankers_cents(raw) if self.rounding == "bankers" else ceil_cents(raw)


@dataclass(frozen=True)
class NotionalBpsFee(FeeModel):
    """fee = ceil_to_cent(bps/10000 * C * P). Flat percentage of premium paid."""

    taker_bps: float = 0.0
    maker_bps: float = 0.0

    def exchange_fee(self, contracts: float, price: float, maker: bool = False) -> float:
        bps = self.maker_bps if maker else self.taker_bps
        if bps <= 0 or contracts <= 0:
            return 0.0
        return ceil_cents(bps / 10_000.0 * contracts * price)


@dataclass(frozen=True)
class FlatPerBetFee(FeeModel):
    """Sportsbook per-wager fee charged to the bettor (Illinois FanDuel/DraftKings style)."""

    per_bet: float = 0.0
    exempt_at_or_above: float | None = None  # straight bets at/above this stake pay no fee
    only_below: float | None = None  # fee applies only to stakes below this (bet365 style)

    def bet_fee(self, stake: float) -> float:
        if stake <= 0:
            return 0.0
        if self.exempt_at_or_above is not None and stake >= self.exempt_at_or_above:
            return 0.0
        if self.only_below is not None and stake >= self.only_below:
            return 0.0
        return self.per_bet


ZERO = FeeModel(name="zero", version="n/a", source="no fee")

# Kalshi: taker ceil(0.07*M*C*P*(1-P)); maker ceil(0.0175*M*C*P*(1-P)) only on series with
# fee_type quadratic_with_maker_fees. M = series fee_multiplier (MLB 0.5 on 2026-12-01).
# Docs: https://kalshi.com/docs/kalshi-fee-schedule.pdf , https://docs.kalshi.com/openapi.yaml
# (checked 2026-12-01, see research 03). The connector loads fee_type/multiplier per series.
KALSHI_V1 = ProbabilityScaledFee(
    name="kalshi",
    version="2026-12-01",
    source="https://kalshi.com/docs/kalshi-fee-schedule.pdf",
    taker_rate=0.07,
    maker_rate=0.0175,
)

# Polymarket US API takers: bankers_round(0.0695*C*p*(1-p)); makers pay 0. The 70% API taker
# rebate through 2026-12-31 is paid weekly and is NOT netted here (conservative).
# Doc: https://docs.polymarket.us/fees (checked 2026-12-01).
POLYMARKET_US_V1 = ProbabilityScaledFee(
    name="polymarket_us",
    version="2026-12-01",
    source="https://docs.polymarket.us/fees",
    taker_rate=0.0695,
    maker_rate=0.0,
    rounding="bankers",
)

# Sportsbook per-bet fees by (book, state): (fee, exempt_at_or_above, only_below).
# Source: docs/research/02_sportsbooks.md (checked 2026-12-01). FanDuel $0.50, straight bets of
# $25+ exempt (fee reinstated 2026-10-07). DraftKings $0.50, singles of $50+ exempt (2025 terms,
# no 2026 update found). Caesars and Fanatics $0.25. bet365 $0.25 on bets under $10.
# Odds API keys: williamhill_us = Caesars.
DEFAULT_IL_BOOK_FEE = 0.50
IL_BOOK_FEES: dict[str, tuple[float, float | None, float | None]] = {
    "fanduel": (0.50, 25.0, None),
    "draftkings": (0.50, 50.0, None),
    "williamhill_us": (0.25, None, None),
    "caesars": (0.25, None, None),
    "fanatics": (0.25, None, None),
    "bet365": (0.25, None, 10.0),
}


@dataclass
class FeeRegistry:
    state: str = "IL"
    exchange: dict[str, FeeModel] = field(
        default_factory=lambda: {"kalshi": KALSHI_V1, "polymarket_us": POLYMARKET_US_V1}
    )
    book_fees: dict[tuple[str, str], tuple[float, float | None, float | None]] = field(
        default_factory=lambda: {(b, "IL"): v for b, v in IL_BOOK_FEES.items()}
    )
    ignore_exemptions: bool = False  # True = brief's conservative flat-fee assumption
    market_overrides: dict[tuple[str, str], FeeModel] = field(default_factory=dict)

    def for_market(self, venue: str, market_id: str) -> FeeModel:
        return self.market_overrides.get((venue, market_id)) or self.for_venue(venue)

    def for_venue(self, venue: str) -> FeeModel:
        if venue in self.exchange:
            return self.exchange[venue]
        fee, exempt, below = self.book_fees.get((venue, self.state), (0.0, None, None))
        if self.ignore_exemptions:
            exempt = below = None
        return FlatPerBetFee(
            name=venue,
            version="2026-12-01",
            source="docs/research/02_sportsbooks.md",
            per_bet=fee,
            exempt_at_or_above=exempt,
            only_below=below,
        )
