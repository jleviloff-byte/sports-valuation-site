"""Polymarket US connector (CFTC-regulated polymarket.us, not the international site).

Docs (checked 2026-12-01, details in docs/research/03_prediction_markets.md):
  Public  https://gateway.polymarket.us
    GET /v2/leagues/{nba|nfl|nhl|cbb|cfb|mlb}/events?limit=&offset=  events[].markets[]
        moneyline: sportsMarketTypeV2 == SPORTS_MARKET_TYPE_MONEYLINE
        marketSides[].long marks the YES/long team; marketSides[].quote = ask for that side
    GET /v1/markets/{slug}/book  -> marketData.bids[]/offers[] {px:{value}, qty}  (YES side)
  Trading https://api.polymarket.us  (Ed25519; see auth.py)
    POST /v2/orders {marketSlug, side: BID|ASK, price:{value,currency}, quantity, time_in_force}
    POST /v1/order/{id}/cancel {marketSlug} ; POST /v1/orders/open/cancel
    GET  /v1/account/balances ; GET /v1/portfolio/positions
  Rate limit 25 req/s per IP. No sandbox: authenticated calls are never made during development.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from arb import safety
from arb.config import Settings
from arb.matching.rules import RuleSet, register
from arb.models import BinaryBook, Event, Market, Outcome, PriceLevel, Quote, Venue, VenueKind
from arb.venues import fixtures
from arb.venues.auth import PolymarketSigner
from arb.venues.base import TradingConnector
from arb.venues.http import VenueHTTP

log = logging.getLogger(__name__)

GATEWAY = "https://gateway.polymarket.us"
API = "https://api.polymarket.us"
LEAGUES = {"NBA": "nba", "NHL": "nhl", "NFL": "nfl", "NCAAB": "cbb", "NCAAF": "cfb", "MLB": "mlb"}
MONEYLINE = "SPORTS_MARKET_TYPE_MONEYLINE"
TIF = {
    "fok": "TIME_IN_FORCE_FILL_OR_KILL",
    "ioc": "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL",
    "gtc": "TIME_IN_FORCE_GOOD_TILL_CANCEL",
}

register(
    "polymarket_us:game_winner",
    RuleSet(
        includes_overtime=True,
        tie="split_0.50",
        postponement="48h_then_fair_price",
        source="market description + https://docs.polymarket.us/faqs/sports-faqs (research 03)",
    ),
)


def _f(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _px(d: Any) -> float:
    return _f(d.get("value")) if isinstance(d, dict) else _f(d)


def parse_book(slug: str, data: dict) -> BinaryBook:
    md = data.get("marketData", data)
    yes_bids = [
        PriceLevel(price=_px(b.get("px")), size=_f(b.get("qty")))
        for b in md.get("bids", [])
        if _f(b.get("qty")) > 0
    ]
    # a YES offer at a is a NO bid at 1-a
    no_bids = [
        PriceLevel(price=round(1.0 - _px(o.get("px")), 6), size=_f(o.get("qty")))
        for o in md.get("offers", [])
        if _f(o.get("qty")) > 0
    ]
    return BinaryBook(
        venue="polymarket_us",
        market_id=slug,
        yes_bids=sorted(yes_bids, key=lambda x: -x.price),
        no_bids=sorted(no_bids, key=lambda x: -x.price),
    )


class PolymarketUSConnector(TradingConnector):
    venue = Venue(key="polymarket_us", name="Polymarket US", kind=VenueKind.EXCHANGE, tradable=True)

    def __init__(
        self,
        settings: Settings | None = None,
        leagues: list[str] | None = None,
        horizon_h: float = 48.0,
        allow_orders: bool = False,
        http: VenueHTTP | None = None,
        record: bool = False,
    ):
        self.s = settings or Settings()
        self.leagues = leagues or list(LEAGUES)
        self.horizon = timedelta(hours=horizon_h)
        self.allow_orders = allow_orders
        self.record = record
        self.using_fixtures = self.s.data_source == "fixtures"
        self.http = http or VenueHTTP(GATEWAY, rate_per_s=4.0, burst=4)
        # /book is rate-limited far below the documented 25 req/s (measured 2026-12-01: most
        # requests 429 even at one per 2-3s). Fail fast instead of backing off for seconds,
        # and price the scan from the events listing; /book is only fetched for candidates.
        self.book_http = (
            VenueHTTP(GATEWAY, rate_per_s=1.0, burst=2, max_retries=0) if http is None else http
        )
        self._listing_ts: dict[str, datetime] = {}
        self.api = VenueHTTP(API, rate_per_s=8.0, burst=8)
        self.signer: PolymarketSigner | None = None
        if self.s.polymarket_key_id and self.s.polymarket_secret:
            try:
                self.signer = PolymarketSigner(self.s.polymarket_key_id, self.s.polymarket_secret)
            except Exception as e:  # noqa: BLE001
                log.warning("Polymarket key could not be loaded (%s)", type(e).__name__)
        self._markets: dict[str, dict] = {}
        self._books: dict[str, BinaryBook] = {}

    @property
    def has_keys(self) -> bool:
        return self.signer is not None

    async def _get(self, path: str, params: Any = None, fixture: str | None = None, client=None):
        if not self.using_fixtures:
            try:
                data = await (client or self.http).get_json(path, params=params)
                if self.record and fixture:
                    fixtures.record("polymarket_us", fixture, data)
                return data
            except httpx.HTTPStatusError as e:
                log.warning("polymarket %s returned %s", path, e.response.status_code)
                return None
            except Exception as e:  # noqa: BLE001  (network unreachable)
                log.warning("polymarket %s failed (%s); using fixtures", path, type(e).__name__)
                self.using_fixtures = True
        return fixtures.load("polymarket_us", fixture) if fixture else None

    async def list_events(self) -> list[Event]:
        """All leagues in parallel (one listing request each; the gateway bucket paces them)."""
        now = datetime.now(UTC)

        async def one(league: str) -> list[Event]:
            slug = LEAGUES[league]
            data = await self._get(
                f"/v2/leagues/{slug}/events", params={"limit": 100}, fixture=f"events_{slug}"
            )
            fetched = datetime.now(UTC)
            out: list[Event] = []
            for ev in (data or {}).get("events", []):
                for m in ev.get("markets", []):
                    if m.get("sportsMarketTypeV2") != MONEYLINE or m.get("closed"):
                        continue
                    sides = m.get("marketSides", [])
                    if len(sides) != 2:
                        continue
                    start = datetime.fromisoformat(
                        (m.get("gameStartTime") or ev.get("startTime")).replace("Z", "+00:00")
                    )
                    if not self.using_fixtures and not (
                        now - timedelta(hours=4) <= start <= now + self.horizon
                    ):
                        continue
                    by_order = {s["team"].get("ordering"): s for s in sides if s.get("team")}
                    home = by_order.get("home", sides[1])
                    away = by_order.get("away", sides[0])
                    self._markets[m["slug"]] = m
                    self._listing_ts[m["slug"]] = fetched
                    out.append(
                        Event(
                            venue="polymarket_us",
                            venue_event_id=m["slug"],
                            league=league,
                            home_team=home["team"]["name"],
                            away_team=away["team"]["name"],
                            start_time=start,
                            title=ev.get("title", m["slug"]),
                        )
                    )
            return out

        res = await asyncio.gather(*(one(lg) for lg in self.leagues))
        return [e for r in res for e in r]

    def long_team(self, slug: str) -> str:
        m = self._markets[slug]
        side = next(s for s in m["marketSides"] if s.get("long"))
        return side["team"]["name"]

    def listing_book(self, slug: str) -> BinaryBook | None:
        """Top of book from the events listing (no extra request). Sizes are unknown, so they
        are set to 0 depth marker; the scanner fetches the full book before sizing a trade.
        marketSides[long].price = best long bid, marketSides[].quote = ask for that side
        (observed live 2026-12-01: MEM bid .36 / ask .37, PHI quote .64 = 1 - .36)."""
        m = self._markets.get(slug)
        if not m:
            return None
        long_s = next((x for x in m["marketSides"] if x.get("long")), None)
        short_s = next((x for x in m["marketSides"] if not x.get("long")), None)
        if not long_s or not short_s:
            return None
        yes_ask, no_ask = _px(long_s.get("quote")), _px(short_s.get("quote"))
        yes_bid = _f(long_s.get("price"))
        if not (0 < yes_ask < 1 and 0 < no_ask < 1):
            return None
        return BinaryBook(
            venue="polymarket_us",
            market_id=slug,
            yes_bids=[PriceLevel(price=yes_bid, size=0)] if 0 < yes_bid < 1 else [],
            no_bids=[PriceLevel(price=round(1 - yes_ask, 6), size=0)],
            ts=self._listing_ts.get(slug) or datetime.now(UTC),
        )

    def peek_book(self, slug: str) -> BinaryBook | None:
        """Freshest book already in memory (full book or listing top of book), no request."""
        full, lst = self._books.get(slug), self.listing_book(slug)
        if full is None or (lst is not None and lst.ts > full.ts):
            return lst
        return full

    async def get_markets(self, event: Event) -> list[Market]:
        m = self._markets.get(event.venue_event_id)
        if m is None:
            return []
        long_t = self.long_team(m["slug"])
        return [
            Market(
                venue="polymarket_us",
                venue_market_id=m["slug"],
                event_id=m["slug"],
                market_type="binary_winner",
                outcomes=[
                    Outcome(key=long_t, label=f"{long_t} (long)", venue_outcome_id=m["slug"])
                ],
                rules_key="polymarket_us:game_winner",
                rules_text=m.get("description", ""),
                closes_at=event.start_time,
            )
        ]

    async def get_book(self, market_id: str) -> BinaryBook:
        if self.using_fixtures and market_id in self._books:
            return self._books[market_id]
        data = await self._get(
            f"/v1/markets/{market_id}/book", fixture=f"book_{market_id}", client=self.book_http
        )
        if data:
            self._books[market_id] = parse_book(market_id, data)
        return self._books.get(market_id) or BinaryBook(venue="polymarket_us", market_id=market_id)

    async def get_quotes(self, market: Market) -> list[Quote]:
        slug = market.venue_market_id
        team = market.outcomes[0].key
        book = self._books.get(slug)
        lst = self.listing_book(slug)
        if book is not None and lst is not None and lst.ts > book.ts:
            book = None  # the listing is newer than the cached full book: use the listing
        depth_known = book is not None
        if book is None:
            book = lst
        if book is None:
            book = await self.get_book(slug)
            depth_known = True
        out = []
        for side in ("yes", "no"):  # yes = long team, no = short team
            asks = book.asks(side)
            if not asks or not 0 < asks[0].price < 1:
                continue
            if side == "no" and not depth_known:
                ask = _px(
                    next(x for x in self._markets[slug]["marketSides"] if not x.get("long")).get(
                        "quote"
                    )
                )
                asks = [PriceLevel(price=ask, size=0)]
            out.append(
                Quote(
                    venue="polymarket_us",
                    market_id=slug,
                    outcome_key=f"{side}:{team}",
                    decimal_odds=1.0 / asks[0].price,
                    best_ask=asks[0].price,
                    best_bid=book.best_bid(side),
                    asks=asks[:50] if depth_known else [],
                    ts=book.ts,
                )
            )
        return out

    async def get_result(self, market_id: str) -> dict[str, Any] | None:
        """GET /v1/markets/{slug}/settlement -> {"settlement": <long/YES value>}; 404 until set."""
        if self.using_fixtures:
            return None
        d = await self._get(f"/v1/markets/{market_id}/settlement")
        if not d or d.get("settlement") in (None, ""):
            return None
        v = _f(d.get("settlement"))
        res = "yes" if v >= 1.0 else ("no" if v <= 0.0 else "scalar")
        return {"yes_value": v, "result": res, "settled_at": None}

    # ---------- trading (code path tested on mocks only) ----------
    def _auth(self, method: str, path: str) -> dict[str, str]:
        if self.signer is None:
            raise PermissionError("Polymarket US keys not configured")
        if not self.allow_orders:
            raise PermissionError("Polymarket US orders disabled (no sandbox; live mode only)")
        return self.signer.headers(method, path)

    @staticmethod
    def order_body(order: dict[str, Any]) -> dict[str, Any]:
        """v2 orders quote the YES/long book. Buy long = BID@p ; buy short@q = ASK@(1-q)."""
        side, action, p = order["side"], order["action"], float(order["limit_price"])
        if side == "yes":
            book_side, price = ("BID" if action == "buy" else "ASK"), p
        else:
            book_side, price = ("ASK" if action == "buy" else "BID"), 1.0 - p
        return {
            "marketSlug": order["market_id"],
            "side": book_side,
            "price": {"value": f"{price:.4f}".rstrip("0").rstrip("."), "currency": "USD"},
            "quantity": str(int(order["count"])),
            "time_in_force": TIF[order.get("tif", "fok")],
            "post_only": bool(order.get("post_only", False)),
        }

    async def place_order(self, order: dict[str, Any]) -> dict[str, Any]:
        # No sandbox exists: every Polymarket US order is a real-money order.
        safety.assert_order_allowed(
            "polymarket_us", safety.LIVE, order, "PolymarketUSConnector.place_order"
        )
        path = "/v2/orders"
        headers = self._auth("POST", path) | {"Idempotency-Key": order["client_order_id"]}
        resp = await self.api.request("POST", path, json=self.order_body(order), headers=headers)
        if resp.status_code >= 400:
            return {
                "order_id": "",
                "status": "rejected",
                "filled": 0,
                "avg_price": 0.0,
                "fee": 0.0,
                "error": resp.status_code,
            }
        d = resp.json()
        ex = [e for e in d.get("executions", []) if "FILL" in str(e.get("type", ""))]
        filled = sum(_f(e.get("lastShares")) for e in ex)
        notional = sum(_f(e.get("lastShares")) * _px(e.get("lastPx")) for e in ex)
        fee = sum(_px(e.get("commissionNotionalCollected")) for e in ex)
        avg_yes = notional / filled if filled else 0.0
        avg = avg_yes if order["side"] == "yes" else (1.0 - avg_yes if filled else 0.0)
        status = (
            "filled"
            if filled >= int(order["count"])
            else (
                "resting"
                if d.get("pending") or order.get("tif") == "gtc"
                else ("partial" if filled else "rejected")
            )
        )
        return {
            "order_id": d.get("id", ""),
            "status": status,
            "filled": int(filled),
            "avg_price": avg,
            "fee": fee,
        }

    async def cancel_order(self, order_id: str, market_slug: str | None = None) -> dict[str, Any]:
        path = f"/v1/order/{order_id}/cancel"
        resp = await self.api.request(
            "POST", path, json={"marketSlug": market_slug or ""}, headers=self._auth("POST", path)
        )
        return {"order_id": order_id, "status": "canceled" if resp.status_code < 400 else "error"}

    async def cancel_all(self) -> int:
        if self.signer is None or not self.allow_orders:
            return 0
        path = "/v1/orders/open/cancel"
        resp = await self.api.request("POST", path, json={}, headers=self._auth("POST", path))
        return 1 if resp.status_code < 400 else 0

    async def get_balance(self) -> dict[str, Any]:
        path = "/v1/account/balances"
        if self.signer is None:
            raise PermissionError("keys not configured")
        d = await self.api.get_json(path, headers=self.signer.headers("GET", path))
        b = (d.get("balances") or [{}])[0]
        return {"current_balance": b.get("currentBalance"), "buying_power": b.get("buyingPower")}

    async def get_positions(self) -> list[dict[str, Any]]:
        path = "/v1/portfolio/positions"
        if self.signer is None:
            raise PermissionError("keys not configured")
        d = await self.api.get_json(path, headers=self.signer.headers("GET", path))
        pos = d.get("positions", {})
        return [dict(v, slug=k) for k, v in pos.items()] if isinstance(pos, dict) else pos

    async def aclose(self) -> None:
        if self.book_http is not self.http:
            await self.book_http.aclose()
        await self.http.aclose()
        await self.api.aclose()
