"""Fresh books for paper execution across all categories, plus fee models per market.

get_book() fetches the venue's book at the moment an order is simulated:
  Kalshi        GET /markets/{ticker}/orderbook (public)
  Polymarket US GET /v1/markets/{slug}/book on a fail-fast client (no retries). /bbo is
                blocked by Cloudflare from this host; if /book is rate-limited the leg sees an
                empty book and cannot fill, which is logged rather than guessed.
peek_book() returns the latest polled ladders with no request (maker-fill checks, marks).
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime

from arb.math.fees import KALSHI_V1, FeeRegistry
from arb.models import BinaryBook, PriceLevel
from arb.universe.service import UniverseService
from arb.venues.http import VenueHTTP

log = logging.getLogger(__name__)


def book_from_asks(venue: str, mid: str, yes_asks, no_asks, ts=None) -> BinaryBook:
    """Rebuild a bid-only book from ask ladders: YES bids = 1 - NO asks, and vice versa."""
    return BinaryBook(
        venue=venue,
        market_id=mid,
        yes_bids=[PriceLevel(price=round(1 - p, 6), size=q) for p, q in no_asks],
        no_bids=[PriceLevel(price=round(1 - p, 6), size=q) for p, q in yes_asks],
        ts=ts or datetime.now(UTC),
    )


class BookProvider:
    def __init__(self, uni: UniverseService, fees: FeeRegistry):
        self.uni = uni
        self.fees = fees
        self.pm_book_http = VenueHTTP(
            "https://gateway.polymarket.us", rate_per_s=1.0, burst=1, max_retries=0
        )
        self.failures: dict[str, int] = {"kalshi": 0, "polymarket_us": 0}
        self.cache: dict[tuple[str, str], BinaryBook] = {}

    async def aclose(self) -> None:
        await self.pm_book_http.aclose()

    def register_fees(self, venue: str, market_id: str, extra: dict | None) -> None:
        """Kalshi per-series fee type/multiplier from the universe row."""
        if venue != "kalshi" or not extra:
            return
        ft, mult = extra.get("fee_type"), extra.get("fee_multiplier")
        if ft is None and mult is None:
            return
        mult = 1.0 if mult is None else float(mult)
        self.fees.market_overrides[("kalshi", market_id)] = replace(
            KALSHI_V1,
            multiplier=mult,
            maker_rate=KALSHI_V1.maker_rate if "maker" in (ft or "") else 0.0,
            version=f"series:{ft}:{mult}",
        )

    async def get_book(self, venue: str, market_id: str) -> BinaryBook:
        try:
            if venue == "kalshi":
                from arb.venues.kalshi import parse_book

                d = await self.uni.http["kalshi"].get_json(f"/markets/{market_id}/orderbook")
                book = parse_book(market_id, d)
            elif venue == "polymarket_us":
                from arb.venues.polymarket_us import parse_book

                d = await self.pm_book_http.get_json(f"/v1/markets/{market_id}/book")
                book = parse_book(market_id, d)
            else:
                raise ValueError(f"{venue} is read-only")
        except Exception as e:  # noqa: BLE001
            self.failures[venue] = self.failures.get(venue, 0) + 1
            log.warning("book fetch failed %s %s: %s", venue, market_id, type(e).__name__)
            return BinaryBook(venue=venue, market_id=market_id)  # empty: nothing can fill
        self.cache[(venue, market_id)] = book
        return book

    def peek_book(self, venue: str, market_id: str) -> BinaryBook | None:
        d = self.uni.depth.get((venue, market_id))
        if d:
            return book_from_asks(venue, market_id, d["yes_asks"], d["no_asks"], d.get("price_ts"))
        return self.cache.get((venue, market_id))

    async def get_result(self, venue: str, market_id: str) -> dict | None:
        """Settlement for any Kalshi or Polymarket US market (None while unsettled)."""
        from arb.universe.model import f

        try:
            if venue == "kalshi":
                d = (await self.uni.http["kalshi"].get_json(f"/markets/{market_id}")).get(
                    "market"
                ) or {}
                if d.get("status") not in {"finalized", "settled"}:
                    return None
                res = (d.get("result") or "").lower()
                v = {"yes": 1.0, "no": 0.0}.get(res, f(d.get("settlement_value_dollars")))
                if v is None:
                    return None
                return {
                    "yes_value": v,
                    "result": res or "scalar",
                    "settled_at": d.get("settlement_ts"),
                }
            if venue == "polymarket_us":
                r = await self.uni.http["polymarket_us"].request(
                    "GET", f"/v1/markets/{market_id}/settlement"
                )
                if r.status_code != 200:
                    return None
                v = f(r.json().get("settlement"))
                if v is None:
                    return None
                res = "yes" if v >= 1 else "no" if v <= 0 else "scalar"
                return {"yes_value": v, "result": res, "settled_at": None}
        except Exception as e:  # noqa: BLE001
            log.warning("result fetch failed %s %s: %s", venue, market_id, type(e).__name__)
        return None

    async def get_trades(self, venue: str, market_id: str, since) -> list[dict]:
        if venue != "kalshi":
            return []  # no public trade feed on Polymarket US
        from arb.universe.model import f

        ts = int((since if since.tzinfo else since.replace(tzinfo=UTC)).timestamp())
        try:
            d = await self.uni.http["kalshi"].get_json(
                "/markets/trades", params={"ticker": market_id, "min_ts": ts, "limit": 1000}
            )
        except Exception:  # noqa: BLE001
            return []
        out = []
        for t in d.get("trades", []):
            seller_of = "no" if (t.get("taker_side") == "yes") else "yes"
            px = f(t.get("no_price_dollars" if seller_of == "no" else "yes_price_dollars")) or 0.0
            out.append(
                {
                    "id": t.get("trade_id", ""),
                    "ts": t.get("created_time", ""),
                    "count": f(t.get("count_fp", t.get("count"))) or 0.0,
                    "seller_of": seller_of,
                    "price": round(px, 4),
                }
            )
        return out
