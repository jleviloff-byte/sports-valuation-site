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

    def exchange_fee(self, contracts: float, price: float, maker: bool = False) -> float:
        rate = self.maker_rate if maker else self.taker_rate
        if rate <= 0 or contracts <= 0:
            return 0.0
        return ceil_cents(rate * contracts * price * (1.0 - price))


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

    def bet_fee(self, stake: float) -> float:
        return self.per_bet if stake > 0 else 0.0


ZERO = FeeModel(name="zero", version="n/a", source="no fee")

# Kalshi: taker 0.07*C*P*(1-P), maker 0.0175*C*P*(1-P) on markets that charge maker fees.
# Doc: https://kalshi.com/docs/kalshi-fee-schedule.pdf (checked 2026-12-01, see research 03).
KALSHI_V1 = ProbabilityScaledFee(
    name="kalshi",
    version="2026-12-01",
    source="https://kalshi.com/docs/kalshi-fee-schedule.pdf",
    taker_rate=0.07,
    maker_rate=0.0175,
)

# Polymarket US: values set from docs/research/03_prediction_markets.md. Overridable via
# config; see DECISIONS.md for the default chosen.
POLYMARKET_US_V1 = ProbabilityScaledFee(
    name="polymarket_us",
    version="2026-12-01",
    source="https://docs.polymarket.us (see research 03)",
    taker_rate=0.07,
    maker_rate=0.0,
)

# Sportsbook per-bet fees by (book, state). Default $0.50 for FanDuel and DraftKings in IL.
DEFAULT_IL_BOOK_FEE = 0.50


@dataclass
class FeeRegistry:
    state: str = "IL"
    exchange: dict[str, FeeModel] = field(
        default_factory=lambda: {"kalshi": KALSHI_V1, "polymarket_us": POLYMARKET_US_V1}
    )
    book_fees: dict[tuple[str, str], float] = field(
        default_factory=lambda: {
            ("fanduel", "IL"): DEFAULT_IL_BOOK_FEE,
            ("draftkings", "IL"): DEFAULT_IL_BOOK_FEE,
        }
    )

    def for_venue(self, venue: str) -> FeeModel:
        if venue in self.exchange:
            return self.exchange[venue]
        fee = self.book_fees.get((venue, self.state), 0.0)
        return FlatPerBetFee(
            name=venue,
            version="2026-12-01",
            source="docs/research/02_sportsbooks.md",
            per_bet=fee,
        )
