"""Kalshi connector. Public market data without keys; trading on demo during development.

Docs (checked 2026-12-01, details in docs/research/03_prediction_markets.md):
  https://docs.kalshi.com/openapi.yaml
  GET  /markets?series_ticker=KXNBAGAME&status=open&limit=1000&cursor=
  GET  /markets/orderbooks?tickers=A&tickers=B  -> orderbooks[].{ticker, orderbook_fp}
  GET  /markets/{ticker}/orderbook              -> orderbook_fp.{yes_dollars,no_dollars}
       levels [["0.6300","2.00"], ...] ascending, best bid = last; bids only.
  GET  /series/{ticker}                         -> fee_type, fee_multiplier
  POST /portfolio/events/orders  {ticker, side: bid|ask, count, price, time_in_force,
       self_trade_prevention_type, client_order_id}   (legacy /portfolio/orders returns 410)
  DELETE /portfolio/events/orders/{id}?market_ticker=T ; DELETE /portfolio/events/orders
  GET  /portfolio/balance, /portfolio/positions
Rate limits are token buckets (Basic: 200 read / 100 write tokens/s, 10 tokens per request).
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from arb import safety
from arb.config import Settings
from arb.matching.rules import RuleSet, register
from arb.math.fees import KALSHI_V1, FeeRegistry
from arb.models import BinaryBook, Event, Market, Outcome, PriceLevel, Quote, Venue, VenueKind
from arb.venues import fixtures
from arb.venues.auth import KalshiSigner
from arb.venues.base import TradingConnector
from arb.venues.http import VenueHTTP

log = logging.getLogger(__name__)

PROD_URL = "https://api.elections.kalshi.com/trade-api/v2"
DEMO_URL = "https://demo-api.kalshi.co/trade-api/v2"
SERIES = {
    "NBA": "KXNBAGAME",
    "NHL": "KXNHLGAME",
    "NFL": "KXNFLGAME",
    "NCAAB": "KXNCAAMBGAME",
    "NCAAF": "KXNCAAFGAME",
    "MLB": "KXMLBGAME",
}
# occurrence_datetime / expected_expiration_time is ~3h after the scheduled start (observed live
# 2026-12-01: NBA MEM@PHI start 00:00Z, occurrence 03:00Z).
START_OFFSET = {"NFL": 3.5, "NCAAF": 3.5}
TIF = {"fok": "fill_or_kill", "ioc": "immediate_or_cancel", "gtc": "good_till_canceled"}

register(
    "kalshi:game_winner",
    RuleSet(
        includes_overtime=True,
        tie="split_0.50",
        postponement="48h_then_fair_price",
        source="Kalshi rules_primary/rules_secondary + BASKETBALLGAMEWIN terms (research 03)",
    ),
)


def _f(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def parse_book(ticker: str, ob: dict, venue: str = "kalshi") -> BinaryBook:
    fp = ob.get("orderbook_fp") or ob

    def lv(rows):
        out = [PriceLevel(price=_f(p), size=_f(q)) for p, q in (rows or []) if _f(q) > 0]
        return sorted(out, key=lambda x: -x.price)

    return BinaryBook(
        venue=venue,
        market_id=ticker,
        yes_bids=lv(fp.get("yes_dollars")),
        no_bids=lv(fp.get("no_dollars")),
    )


class KalshiConnector(TradingConnector):
    venue = Venue(key="kalshi", name="Kalshi", kind=VenueKind.EXCHANGE, tradable=True)

    def __init__(
        self,
        settings: Settings | None = None,
        leagues: list[str] | None = None,
        horizon_h: float = 48.0,
        fees: FeeRegistry | None = None,
        allow_prod_orders: bool = False,
        http: VenueHTTP | None = None,
        record: bool = False,
    ):
        self.s = settings or Settings()
        self.leagues = leagues or ["NBA", "NHL", "NFL", "NCAAB", "NCAAF", "MLB"]
        self.horizon = timedelta(hours=horizon_h)
        self.fees = fees
        self.record = record
        self.allow_prod_orders = allow_prod_orders
        self.using_fixtures = self.s.data_source == "fixtures"
        # Market data always from prod (public). Orders go to demo unless explicitly allowed.
        self.data_http = http or VenueHTTP(PROD_URL, rate_per_s=10.0, burst=20)
        trade_url = PROD_URL if (self.s.kalshi_env == "prod" and allow_prod_orders) else DEMO_URL
        self.trade_url = trade_url
        self.trade_http = VenueHTTP(trade_url, rate_per_s=5.0, burst=5)
        self.signer: KalshiSigner | None = None
        if self.s.kalshi_key_id and self.s.kalshi_private_key_path:
            try:
                self.signer = KalshiSigner.from_path(
                    self.s.kalshi_key_id, self.s.kalshi_private_key_path
                )
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "Kalshi key could not be loaded (%s); trading disabled", type(e).__name__
                )
        self._markets: dict[str, dict] = {}
        self._event_markets: dict[str, list[str]] = {}
        self._books: dict[str, BinaryBook] = {}
        self._series_fees: dict[str, Any] = {}

    @property
    def has_keys(self) -> bool:
        return self.signer is not None

    @property
    def env_label(self) -> str:
        return safety.DEMO if self.trade_url == DEMO_URL else safety.LIVE

    # ---------- public data ----------
    async def _get(self, path: str, params: Any = None, fixture: str | None = None):
        if not self.using_fixtures:
            try:
                data = await self.data_http.get_json(path, params=params)
                if self.record and fixture:
                    fixtures.record("kalshi", fixture, data)
                return data
            except httpx.HTTPStatusError as e:
                log.warning("kalshi %s returned %s", path, e.response.status_code)
                return None
            except Exception as e:  # noqa: BLE001  (network unreachable)
                log.warning("kalshi %s failed (%s); using fixtures", path, type(e).__name__)
                self.using_fixtures = True
        return fixtures.load("kalshi", fixture) if fixture else None

    async def _series_fee(self, series: str):
        if series in self._series_fees:
            return self._series_fees[series]
        data = await self._get(f"/series/{series}", fixture=f"series_{series}") or {}
        sr = data.get("series", {})
        fee_type = sr.get("fee_type", "quadratic_with_maker_fees")
        mult = _f(sr.get("fee_multiplier", 1)) or 1.0
        model = replace(
            KALSHI_V1,
            multiplier=mult,
            maker_rate=KALSHI_V1.maker_rate if "maker" in fee_type else 0.0,
            version=f"2026-12-01:{fee_type}:{mult}",
        )
        self._series_fees[series] = model
        return model

    async def list_events(self) -> list[Event]:
        """All series in parallel; the data bucket (10 req/s) paces the requests."""
        now = datetime.now(UTC)

        async def one(league: str) -> list[Event]:
            series = SERIES[league]
            markets, cursor, pages = [], None, 0
            while True:
                params = {"series_ticker": series, "status": "open", "limit": 1000}
                if cursor:
                    params["cursor"] = cursor
                data = await self._get("/markets", params=params, fixture=f"markets_{series}")
                if not data:
                    break
                markets.extend(data.get("markets", []))
                cursor = data.get("cursor")
                pages += 1
                if not cursor or self.using_fixtures or pages > 10:
                    break
            fee_model = await self._series_fee(series) if markets else None
            by_event: dict[str, list[dict]] = {}
            for m in markets:
                by_event.setdefault(m["event_ticker"], []).append(m)
                self._markets[m["ticker"]] = m
                if self.fees is not None and fee_model is not None:
                    self.fees.market_overrides[("kalshi", m["ticker"])] = fee_model
            out: list[Event] = []
            for et, ms in by_event.items():
                ev = self._event_from(league, et, ms)
                if ev is None:
                    continue
                if not self.using_fixtures and not (
                    now - timedelta(hours=4) <= ev.start_time <= now + self.horizon
                ):
                    continue
                self._event_markets[et] = [m["ticker"] for m in ms]
                out.append(ev)
            return out

        res = await asyncio.gather(*(one(lg) for lg in self.leagues))
        return [e for r in res for e in r]

    def _event_from(self, league: str, et: str, ms: list[dict]) -> Event | None:
        if len(ms) != 2:
            return None  # game winner events have exactly two team markets
        code = et.split("-", 1)[1] if "-" in et else ""
        code = re.sub(r"^\d{2}[A-Z]{3}\d{2}(\d{4})?", "", code)  # strip date (and time)
        sfx = [m["ticker"].rsplit("-", 1)[-1] for m in ms]
        away_i = 0 if code.startswith(sfx[0]) else 1
        away, home = ms[away_i], ms[1 - away_i]
        occ = _ts(away.get("occurrence_datetime") or away.get("expected_expiration_time"))
        if occ is None:
            return None
        start = occ - timedelta(hours=START_OFFSET.get(league, 3.0))
        return Event(
            venue="kalshi",
            venue_event_id=et,
            league=league,
            home_team=self._team_name(home, league),
            away_team=self._team_name(away, league),
            start_time=start,
            title=away.get("title", et),
        )

    @staticmethod
    def _team_name(m: dict, league: str) -> str:
        """Pro leagues: ticker suffix is a reliable abbreviation. College: yes_sub_title."""
        from arb.matching.teams import canonical

        abbr = m["ticker"].rsplit("-", 1)[-1]
        if league in {"NBA", "NHL", "NFL", "MLB"}:
            canon, conf = canonical(abbr, league)
            if conf >= 1.0:
                return canon
        return m.get("yes_sub_title") or abbr

    async def prefetch(self, events: list[Event]) -> None:
        """Batch orderbooks (100 tickers per request), chunks in parallel."""
        tickers = [t for e in events for t in self._event_markets.get(e.venue_event_id, [])]

        async def chunk(i: int) -> None:
            data = await self._get(
                "/markets/orderbooks",
                params=[("tickers", t) for t in tickers[i : i + 100]],
                fixture=f"orderbooks_{i // 100}",
            )
            for ob in (data or {}).get("orderbooks", []):
                self._books[ob["ticker"]] = parse_book(ob["ticker"], ob)

        await asyncio.gather(*(chunk(i) for i in range(0, len(tickers), 100)))

    def peek_book(self, ticker: str) -> BinaryBook | None:
        return self._books.get(ticker)

    async def get_markets(self, event: Event) -> list[Market]:
        out = []
        for t in self._event_markets.get(event.venue_event_id, []):
            m = self._markets[t]
            team = self._team_name(m, event.league)
            out.append(
                Market(
                    venue="kalshi",
                    venue_market_id=t,
                    event_id=event.venue_event_id,
                    market_type="binary_winner",
                    outcomes=[Outcome(key=team, label=m.get("title", ""), venue_outcome_id=t)],
                    rules_key="kalshi:game_winner",
                    rules_text=(
                        m.get("rules_primary", "") + " " + m.get("rules_secondary", "")
                    ).strip(),
                    closes_at=event.start_time,
                )
            )
        return out

    async def get_book(self, market_id: str) -> BinaryBook:
        if self.using_fixtures and market_id in self._books:
            return self._books[market_id]
        data = await self._get(
            f"/markets/{market_id}/orderbook", params={"depth": 0}, fixture=f"orderbook_{market_id}"
        )
        if data:
            self._books[market_id] = parse_book(market_id, data)
        return self._books.get(market_id) or BinaryBook(venue="kalshi", market_id=market_id)

    async def get_quotes(self, market: Market) -> list[Quote]:
        t = market.venue_market_id
        book = self._books.get(t)
        if book is None:
            book = await self.get_book(t)
        team = market.outcomes[0].key
        out = []
        for side in ("yes", "no"):
            asks = book.asks(side)
            if not asks or asks[0].price >= 1.0 or asks[0].price <= 0:
                continue
            out.append(
                Quote(
                    venue="kalshi",
                    market_id=t,
                    outcome_key=f"{side}:{team}",
                    decimal_odds=1.0 / asks[0].price,
                    best_ask=asks[0].price,
                    best_bid=book.best_bid(side),
                    asks=asks[:50],
                    ts=book.ts,
                )
            )
        return out

    async def get_result(self, market_id: str) -> dict[str, Any] | None:
        """Settlement of one market, or None while unsettled. yes_value is $ per YES contract."""
        if self.using_fixtures:
            return None
        d = (await self._get(f"/markets/{market_id}") or {}).get("market") or {}
        if d.get("status") not in {"finalized", "settled"}:
            return None
        res = (d.get("result") or "").lower()
        if res == "yes":
            v = 1.0
        elif res == "no":
            v = 0.0
        elif d.get("settlement_value_dollars") not in (None, ""):
            v = _f(d.get("settlement_value_dollars"))  # fair price / tie settlement
        else:
            return None
        return {"yes_value": v, "result": res or "scalar", "settled_at": d.get("settlement_ts")}

    async def get_trades(self, market_id: str, since: datetime) -> list[dict[str, Any]]:
        """Public trade prints, normalized for the paper maker-fill rule.

        taker_side 'yes' = taker bought YES, which fills a resting NO bid, so the seller of
        NO set the print at no_price. taker_side 'no' fills a resting YES bid at yes_price.
        """
        if self.using_fixtures:
            return []
        ts = (
            int(since.replace(tzinfo=UTC).timestamp())
            if since.tzinfo is None
            else int(since.timestamp())
        )
        data = await self._get(
            "/markets/trades", params={"ticker": market_id, "min_ts": ts, "limit": 1000}
        )
        out = []
        for t in (data or {}).get("trades", []):
            taker = t.get("taker_side") or t.get("taker_outcome_side")
            seller_of = "no" if taker == "yes" else "yes"
            px = _f(t.get("no_price_dollars" if seller_of == "no" else "yes_price_dollars"))
            out.append(
                {
                    "id": t.get("trade_id", ""),
                    "ts": t.get("created_time", ""),
                    "count": _f(t.get("count_fp", t.get("count"))),
                    "seller_of": seller_of,
                    "price": round(px, 4),
                }
            )
        return out

    # ---------- trading (demo during development) ----------
    def _auth(self, method: str, path: str) -> dict[str, str]:
        if self.signer is None:
            raise PermissionError("Kalshi keys not configured")
        if self.trade_url == PROD_URL and not self.allow_prod_orders:
            raise PermissionError("prod orders not allowed")
        return self.signer.headers(method, path)

    @staticmethod
    def order_body(order: dict[str, Any]) -> dict[str, Any]:
        """Map a normalized order to CreateOrderV2. Only the YES book is quoted:
        buy YES = bid@p ; buy NO@q = ask@(1-q) ; sell YES = ask@p ; sell NO@q = bid@(1-q)."""
        side, action, p = order["side"], order["action"], float(order["limit_price"])
        if side == "yes":
            book_side, price = ("bid" if action == "buy" else "ask"), p
        else:
            book_side, price = ("ask" if action == "buy" else "bid"), 1.0 - p
        return {
            "ticker": order["market_id"],
            "side": book_side,
            "count": f"{int(order['count'])}.00",
            "price": f"{price:.4f}",
            "time_in_force": TIF[order.get("tif", "fok")],
            "self_trade_prevention_type": "taker_at_cross",
            "client_order_id": order["client_order_id"],
            "post_only": order.get("tif") == "gtc" and order.get("post_only", False),
        }

    async def place_order(self, order: dict[str, Any]) -> dict[str, Any]:
        env = safety.DEMO if self.trade_url == DEMO_URL else safety.LIVE
        safety.assert_order_allowed("kalshi", env, order, "KalshiConnector.place_order")
        path = "/portfolio/events/orders"
        body = self.order_body(order)
        resp = await self.trade_http.request(
            "POST", path, json=body, headers=self._auth("POST", path)
        )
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
        filled = int(_f(d.get("fill_count")))
        remaining = int(_f(d.get("remaining_count")))
        avg_yes = _f(d.get("average_fill_price"))
        # average_fill_price is assumed to be YES-book terms (unverified: check on demo fills)
        avg = avg_yes if order["side"] == "yes" else (1.0 - avg_yes if avg_yes else 0.0)
        status = (
            "filled"
            if filled >= int(order["count"])
            else (
                "resting"
                if remaining and order.get("tif") == "gtc"
                else ("partial" if filled else "rejected")
            )
        )
        return {
            "order_id": d.get("order_id", ""),
            "status": status,
            "filled": filled,
            "avg_price": avg,
            "fee": _f(d.get("average_fee_paid")) * filled,
        }

    async def cancel_order(self, order_id: str, market_ticker: str | None = None) -> dict[str, Any]:
        path = f"/portfolio/events/orders/{order_id}"
        params = {"market_ticker": market_ticker} if market_ticker else None
        resp = await self.trade_http.request(
            "DELETE", path, params=params, headers=self._auth("DELETE", path)
        )
        return {"order_id": order_id, "status": "canceled" if resp.status_code < 400 else "error"}

    async def cancel_all(self) -> int:
        if self.signer is None:
            return 0
        path = "/portfolio/events/orders"
        resp = await self.trade_http.request("DELETE", path, headers=self._auth("DELETE", path))
        return 1 if resp.status_code < 400 else 0

    async def get_balance(self) -> dict[str, Any]:
        path = "/portfolio/balance"
        d = await self.trade_http.get_json(path, headers=self._auth("GET", path))
        return {
            "balance_dollars": d.get("balance_dollars", _f(d.get("balance")) / 100),
            "env": "prod" if self.trade_url == PROD_URL else "demo",
        }

    async def get_positions(self) -> list[dict[str, Any]]:
        path = "/portfolio/positions"
        d = await self.trade_http.get_json(
            path, params={"count_filter": "position"}, headers=self._auth("GET", path)
        )
        return d.get("market_positions", [])

    async def aclose(self) -> None:
        await self.data_http.aclose()
        await self.trade_http.aclose()
