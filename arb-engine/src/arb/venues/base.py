"""Common venue interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from arb.models import Event, Market, Quote, Venue


class VenueConnector(ABC):
    venue: Venue

    @abstractmethod
    async def list_events(self) -> list[Event]: ...

    @abstractmethod
    async def get_markets(self, event: Event) -> list[Market]: ...

    @abstractmethod
    async def get_quotes(self, market: Market) -> list[Quote]: ...

    async def aclose(self) -> None:  # pragma: no cover
        return None


class TradingConnector(VenueConnector):
    """Exchanges with an official trading API only. Sportsbooks never implement this."""

    @abstractmethod
    async def get_balance(self) -> dict[str, Any]: ...

    @abstractmethod
    async def place_order(self, order: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    async def cancel_order(self, order_id: str) -> dict[str, Any]: ...

    @abstractmethod
    async def get_positions(self) -> list[dict[str, Any]]: ...

    async def cancel_all(self) -> int:
        return 0


class FixtureMissing(RuntimeError):
    pass
