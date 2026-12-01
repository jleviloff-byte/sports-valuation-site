"""Pull every open market on each venue (public endpoints only) into UMarket / UGroup rows.

Kalshi        GET /events?status=open&with_nested_markets=true (paged, 200/page) + GET /series
Polymarket US GET /v1/events?active=true&closed=false (paged, 100/page; nested markets)
PredictIt     GET /api/marketdata/all/  (5 requests/minute; read-only)
ForecastEx    daily prices CSV + 30 days of product summaries (read-only, end-of-day)

Each fetch goes through VenueHTTP (token bucket, backoff, 429 counters).
"""

from __future__ import annotations

import csv
import io
import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from arb.universe.model import (
    NOT_EXHAUSTIVE,
    UNSURE,
    UGroup,
    UMarket,
    classify_coverage,
    f,
    ts,
)
from arb.venues.http import VenueHTTP

log = logging.getLogger(__name__)

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
PM_GATEWAY = "https://gateway.polymarket.us"

KALSHI_CAT = {
    "Politics": "politics",
    "Elections": "politics",
    "World": "politics",
    "Economics": "economics",
    "Companies": "finance",
    "Financials": "finance",
    "Business": "finance",
    "Commodities": "finance",
    "Crypto": "crypto",
    "Climate and Weather": "weather",
    "Entertainment": "culture",
    "Social": "culture",
    "Mentions": "culture",
    "Culture": "culture",
    "Sports": "sports",
}
PM_CAT = {
    "sports": "sports",
    "politics": "politics",
    "geopolitics": "politics",
    "elections": "politics",
    "macro": "economics",
    "economics": "economics",
    "finance": "finance",
    "crypto": "crypto",
    "climate": "weather",
    "weather": "weather",
    "culture": "culture",
}
FX_CAT = {
    "Economic Indicators": "economics",
    "Financial Markets": "finance",
    "Environmental": "weather",
    "Government": "politics",
    "Elections": "politics",
}
FX_CRYPTO = {"CFBTC", "CFETH", "CFSOL", "CFXRP", "CFDOG"}


def _now() -> datetime:
    return datetime.now(UTC)


# ----------------------------------------------------------------- Kalshi
async def kalshi_series(http: VenueHTTP) -> dict[str, dict]:
    d = await http.get_json("/series")
    return {s["ticker"]: s for s in d.get("series", [])}


def _kalshi_market(
    ev: dict, m: dict, cat: str, src: str, now: datetime, sr_fee: tuple = (None, None)
) -> UMarket:
    rules = " ".join(x for x in (m.get("rules_primary"), m.get("rules_secondary")) if x)
    return UMarket(
        venue="kalshi",
        market_id=m["ticker"],
        event_id=ev["event_ticker"],
        category=cat,
        title=ev.get("title") or m.get("title", ""),
        outcome=m.get("yes_sub_title") or m.get("subtitle") or "Yes",
        rules_text=rules,
        resolution_source=src,
        close_time=ts(m.get("close_time")),
        expected_settle=ts(m.get("expected_expiration_time")) or ts(m.get("close_time")),
        url=f"https://kalshi.com/markets/{ev.get('series_ticker', '').lower()}",
        yes_bid=f(m.get("yes_bid_dollars")),
        yes_ask=f(m.get("yes_ask_dollars")),
        no_bid=f(m.get("no_bid_dollars")),
        no_ask=f(m.get("no_ask_dollars")),
        yes_ask_size=f(m.get("yes_ask_size_fp")),
        price_ts=now,
        extra={
            "series": ev.get("series_ticker"),
            "strike_type": m.get("strike_type"),
            "floor_strike": f(m.get("floor_strike")),
            "cap_strike": f(m.get("cap_strike")),
            "can_close_early": m.get("can_close_early"),
            "volume_24h": f(m.get("volume_24h_fp")),
            "fee_type": sr_fee[0],
            "fee_multiplier": sr_fee[1],
        },
    )


async def kalshi_universe(
    http: VenueHTTP, series: dict[str, dict] | None = None, max_pages: int = 400
) -> tuple[list[UMarket], list[UGroup]]:
    series = series if series is not None else await kalshi_series(http)
    markets: list[UMarket] = []
    groups: list[UGroup] = []
    cursor, pages = None, 0
    while pages < max_pages:
        params = {"status": "open", "limit": 200, "with_nested_markets": "true"}
        if cursor:
            params["cursor"] = cursor
        d = await http.get_json("/events", params=params)
        now = _now()
        pages += 1
        for ev in d.get("events", []):
            sr = series.get(ev.get("series_ticker", ""), {})
            cat = KALSHI_CAT.get(ev.get("category") or sr.get("category", ""), "other")
            srcs = ev.get("settlement_sources") or sr.get("settlement_sources") or []
            src = "; ".join(f"{s.get('name', '')} {s.get('url', '')}".strip() for s in srcs)
            fee = (sr.get("fee_type"), f(sr.get("fee_multiplier")))
            ms = [_kalshi_market(ev, m, cat, src, now, fee) for m in ev.get("markets", [])]
            markets.extend(ms)
            g = UGroup(
                venue="kalshi",
                event_id=ev["event_ticker"],
                category=cat,
                title=ev.get("title", ""),
                market_ids=[m.market_id for m in ms],
                mutually_exclusive=ev.get("mutually_exclusive"),
                close_time=max((m.close_time for m in ms if m.close_time), default=None),
                expected_settle=max(
                    (m.expected_settle for m in ms if m.expected_settle), default=None
                ),
            )
            strikes = [
                (
                    m.extra.get("strike_type") or "",
                    m.extra.get("floor_strike"),
                    m.extra.get("cap_strike"),
                )
                for m in ms
                if m.extra.get("strike_type")
            ]
            g.coverage, g.coverage_reason = classify_coverage(g, ms, strikes)
            groups.append(g)
        cursor = d.get("cursor")
        if not cursor:
            break
    return markets, groups


async def kalshi_quotes(http: VenueHTTP, tickers: list[str]) -> dict[str, dict]:
    """Books for specific tickers via GET /markets/orderbooks (100 per request), one request
    at a time so the public per-IP limit is respected. A failed chunk is skipped, not fatal.
    Returns top of book plus ask ladders (price, size) for sizing."""
    from arb.venues.kalshi import parse_book

    out: dict[str, dict] = {}
    for i in range(0, len(tickers), 100):
        chunk = tickers[i : i + 100]
        try:
            d = await http.get_json("/markets/orderbooks", params=[("tickers", t) for t in chunk])
        except Exception as e:  # noqa: BLE001
            log.warning("kalshi orderbooks chunk failed: %s", type(e).__name__)
            continue
        now = _now()
        for ob in d.get("orderbooks", []):
            b = parse_book(ob["ticker"], ob)
            ya, na = b.asks("yes"), b.asks("no")
            out[ob["ticker"]] = {
                "yes_bid": b.best_bid("yes"),
                "yes_ask": ya[0].price if ya else None,
                "no_bid": b.best_bid("no"),
                "no_ask": na[0].price if na else None,
                "yes_ask_size": ya[0].size if ya else None,
                "price_ts": now,
                "yes_asks": [(x.price, x.size) for x in ya[:20]],
                "no_asks": [(x.price, x.size) for x in na[:20]],
            }
    return out


# ----------------------------------------------------------------- Polymarket US
def _pm_market(ev: dict, m: dict, cat: str, now: datetime) -> UMarket:
    sides = m.get("marketSides") or []
    long_s = next((s for s in sides if s.get("long")), {})
    short_s = next((s for s in sides if s.get("long") is False), {})
    yes_bid = f(m.get("bestBidQuote"))
    yes_ask = f(m.get("bestAskQuote")) or f(long_s.get("quote"))
    no_ask = f(short_s.get("quote"))
    if no_ask is None and yes_bid is not None:
        no_ask = round(1.0 - yes_bid, 4)
    no_bid = round(1.0 - yes_ask, 4) if yes_ask is not None else None
    outcome = m.get("title") or long_s.get("description") or "Yes"
    return UMarket(
        venue="polymarket_us",
        market_id=m["slug"],
        event_id=ev.get("slug") or ev.get("ticker") or m["slug"],
        category=cat,
        title=ev.get("title") or m.get("question", ""),
        outcome=outcome if outcome != ev.get("title") else (long_s.get("description") or "Yes"),
        rules_text=m.get("description", ""),
        resolution_source=m.get("contractTermsUrl", ""),
        close_time=ts(m.get("endDate")),
        expected_settle=ts(m.get("endDate")),
        url=f"https://polymarket.us/market/{m['slug']}",
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        no_bid=no_bid,
        no_ask=no_ask,
        price_ts=now,
        extra={"question": m.get("question", ""), "sports_type": m.get("sportsMarketTypeV2")},
    )


async def polymarket_universe(
    http: VenueHTTP, include_sports: bool = False, page_size: int = 100, max_pages: int = 300
) -> tuple[list[UMarket], list[UGroup]]:
    """Events with nested markets. Sports games are handled by the fast sports scan, so by
    default only non-sports categories are ingested (this cuts ~55k markets)."""
    cats = [c for c in PM_CAT if include_sports or PM_CAT[c] != "sports"]
    markets: list[UMarket] = []
    groups: list[UGroup] = []
    seen: set[str] = set()
    for c in sorted(set(cats)):
        off = 0
        for _ in range(max_pages):
            params = {
                "limit": page_size,
                "offset": off,
                "active": "true",
                "closed": "false",
                "categories": c,
            }
            d = await http.get_json("/v1/events", params=params)
            evs = d.get("events", [])
            now = _now()
            for ev in evs:
                key = ev.get("slug") or ev.get("id")
                if key in seen:
                    continue
                seen.add(key)
                cat = PM_CAT.get((ev.get("category") or c).lower(), "other")
                ms = [
                    _pm_market(ev, m, cat, now)
                    for m in ev.get("markets", [])
                    if not m.get("closed") and m.get("active", True)
                ]
                if not ms:
                    continue
                markets.extend(ms)
                g = UGroup(
                    venue="polymarket_us",
                    event_id=ms[0].event_id,
                    category=cat,
                    title=ev.get("title", ""),
                    market_ids=[m.market_id for m in ms],
                    mutually_exclusive=None,  # not exposed in the public listing
                    close_time=max((m.close_time for m in ms if m.close_time), default=None),
                    expected_settle=max(
                        (m.expected_settle for m in ms if m.expected_settle), default=None
                    ),
                )
                if len(ms) == 1:
                    g.coverage, g.coverage_reason = NOT_EXHAUSTIVE, "single binary market"
                else:
                    g.coverage, g.coverage_reason = classify_coverage(g, ms, [])
                groups.append(g)
            if len(evs) < page_size:
                break
            off += page_size
    return markets, groups


async def polymarket_quotes(http: VenueHTTP, slugs: list[str]) -> dict[str, dict]:
    """Top of book for specific markets: GET /v1/markets?slug=a&slug=b... (50 per request)."""
    out: dict[str, dict] = {}
    for i in range(0, len(slugs), 50):
        chunk = slugs[i : i + 50]
        d = await http.get_json(
            "/v1/markets", params=[("slug", s) for s in chunk] + [("limit", len(chunk))]
        )
        now = _now()
        for m in d.get("markets", []):
            um = _pm_market({}, m, "other", now)
            out[m["slug"]] = {
                "yes_bid": um.yes_bid,
                "yes_ask": um.yes_ask,
                "no_bid": um.no_bid,
                "no_ask": um.no_ask,
                "price_ts": now,
                "status": "closed" if m.get("closed") else "open",
            }
    return out


# ----------------------------------------------------------------- PredictIt (read-only)
def _pi_cat(name: str) -> str:
    n = name.lower()
    econ = ("fed ", "interest rate", "cpi", "inflation", "gdp", "unemployment", "recession")
    return "economics" if any(w in n for w in econ) else "politics"


async def predictit_universe(http: VenueHTTP) -> tuple[list[UMarket], list[UGroup]]:
    d = await http.get_json("/api/marketdata/all/")
    now = _now()
    markets, groups = [], []
    for mk in d.get("markets", []):
        cs = [c for c in mk.get("contracts", []) if c.get("status", "Open") == "Open"]
        if not cs:
            continue
        cat = _pi_cat(mk.get("name", ""))
        ms = []
        for c in cs:
            ms.append(
                UMarket(
                    venue="predictit",
                    market_id=str(c["id"]),
                    event_id=str(mk["id"]),
                    category=cat,
                    title=mk.get("name", ""),
                    outcome=c.get("name") or c.get("shortName") or "Yes",
                    rules_text="",  # not in the public feed; see the market page
                    close_time=ts(c.get("dateEnd")),
                    expected_settle=ts(c.get("dateEnd")),
                    url=mk.get("url", ""),
                    yes_ask=f(c.get("bestBuyYesCost")),
                    no_ask=f(c.get("bestBuyNoCost")),
                    yes_bid=f(c.get("bestSellYesCost")),
                    no_bid=f(c.get("bestSellNoCost")),
                    price_ts=ts(mk.get("timeStamp")) or now,
                    extra={"last": f(c.get("lastTradePrice")), "read_only": True},
                )
            )
        markets.extend(ms)
        g = UGroup(
            venue="predictit",
            event_id=str(mk["id"]),
            category=cat,
            title=mk.get("name", ""),
            market_ids=[m.market_id for m in ms],
            mutually_exclusive=None,
        )
        g.coverage, g.coverage_reason = (
            (NOT_EXHAUSTIVE, "single contract") if len(ms) == 1 else classify_coverage(g, ms, [])
        )
        groups.append(g)
    return markets, groups


# ----------------------------------------------------------------- ForecastEx (read-only)
async def forecastex_universe(
    http: VenueHTTP, days_back: int = 30
) -> tuple[list[UMarket], list[UGroup]]:
    day = _now() - timedelta(days=1)
    prices = None
    for _ in range(5):
        r = await http.request(
            "GET", "/api/download", params={"type": "prices", "date": day.strftime("%Y%m%d")}
        )
        if r.status_code == 200 and len(r.text) > 100:
            prices = r.text
            break
        day -= timedelta(days=1)
    if prices is None:
        return [], []
    raw_cat: dict[str, str] = {}
    names: dict[str, str] = {}
    for back in range(days_back):
        r = await http.request(
            "GET",
            "/api/download",
            params={"type": "summary", "date": (day - timedelta(days=back)).strftime("%Y%m%d")},
        )
        if r.status_code != 200:
            continue
        for row in csv.DictReader(io.StringIO(r.text)):
            raw_cat.setdefault(row["product_id"], row["product_category"])
            names.setdefault(row["product_id"], row["product_name"])
    now = _now()
    by_contract: dict[str, dict] = defaultdict(dict)
    for row in csv.DictReader(io.StringIO(prices)):
        by_contract[row["event_contract"]][row["subtype"]] = row
    markets: list[UMarket] = []
    by_event: dict[str, list[UMarket]] = defaultdict(list)
    for ec, sides in by_contract.items():
        y = sides.get("YES") or next(iter(sides.values()))
        exp = ts(y.get("expiration_date"))
        if exp and exp < now:
            continue
        prod = ec.split("_", 1)[0]
        cat = "crypto" if prod in FX_CRYPTO else FX_CAT.get(raw_cat.get(prod, ""), "other")
        parts = ec.split("_")
        event_id = "_".join(parts[:2]) if len(parts) >= 3 else ec
        um = UMarket(
            venue="forecastex",
            market_id=ec,
            event_id=event_id,
            category=cat,
            title=f"{names.get(prod, prod)} {parts[1] if len(parts) > 1 else ''}".strip(),
            outcome=f"above {parts[-1]}" if len(parts) >= 3 else "Yes",
            close_time=exp,
            expected_settle=exp,
            url=f"https://forecastex.com/markets/{prod}",
            yes_ask=None,
            no_ask=None,
            price_ts=ts(y.get("date")),
            extra={
                "close_yes": f(sides.get("YES", {}).get("end_price")),
                "close_no": f(sides.get("NO", {}).get("end_price")),
                "open_interest": f(y.get("open_interest")),
                "read_only": True,
                "end_of_day": True,
            },
        )
        markets.append(um)
        by_event[event_id].append(um)
    groups = [
        UGroup(
            venue="forecastex",
            event_id=k,
            category=v[0].category,
            title=v[0].title,
            market_ids=[m.market_id for m in v],
            mutually_exclusive=False,  # strike ladders: "above X" contracts nest, they do not partition
            coverage=NOT_EXHAUSTIVE,
            coverage_reason="strike ladder (each contract is 'above X')",
            close_time=v[0].close_time,
            expected_settle=v[0].expected_settle,
        )
        for k, v in by_event.items()
    ]
    return markets, groups


def coverage_counts(groups: list[UGroup]) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for g in groups:
        out[g.coverage] += 1
    return dict(out)


__all__ = [
    "UNSURE",
    "coverage_counts",
    "forecastex_universe",
    "kalshi_quotes",
    "kalshi_series",
    "kalshi_universe",
    "polymarket_quotes",
    "polymarket_universe",
    "predictit_universe",
]
