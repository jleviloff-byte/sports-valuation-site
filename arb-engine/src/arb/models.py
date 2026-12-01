"""Shared normalized schema. Every venue connector maps into these types."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class VenueKind(StrEnum):
    SPORTSBOOK = "sportsbook"  # read-only, manual bet slips only
    EXCHANGE = "exchange"  # prediction market with a documented trading API


class Venue(BaseModel):
    key: str  # "kalshi", "polymarket_us", "draftkings", ...
    name: str
    kind: VenueKind
    tradable: bool = False  # True only for venues with an official trading API


class Event(BaseModel):
    venue: str
    venue_event_id: str
    league: str  # "NFL", "NBA", "NHL", "MLB", "NCAAF", "NCAAB"
    home_team: str
    away_team: str
    start_time: datetime
    title: str = ""


class Outcome(BaseModel):
    """One side of a market, for example 'Bears win'."""

    key: str  # normalized: team name, "draw", "over", "under"
    label: str
    venue_outcome_id: str = ""  # Kalshi ticker+side, Polymarket slug+side, book outcome name
    point: float | None = None  # spread / total line


class PriceLevel(BaseModel):
    price: float  # dollars per $1 contract, 0 < price < 1
    size: float  # contracts available


class Quote(BaseModel):
    """Executable price to BUY an outcome.

    Exchanges: best_ask is a dollar price per $1-payout contract, asks is depth.
    Sportsbooks: decimal_odds is the posted price, no depth, max_stake optional.
    """

    venue: str
    market_id: str
    outcome_key: str
    decimal_odds: float = Field(gt=1.0)
    best_ask: float | None = None
    best_bid: float | None = None
    asks: list[PriceLevel] = Field(default_factory=list)
    max_stake: float | None = None
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    stale_after_s: float = 60.0


class Market(BaseModel):
    venue: str
    venue_market_id: str
    event_id: str
    market_type: str  # "moneyline", "spread", "total", "binary_winner"
    outcomes: list[Outcome]
    line: float | None = None
    rules_key: str = ""  # key into matching.rules registry
    rules_text: str = ""
    closes_at: datetime | None = None
