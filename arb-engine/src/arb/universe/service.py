"""Universe refresh (every 30 minutes) and price polling for watched markets (every 1-2 min).

Each venue has its own HTTP client and token bucket, sized below its limit:
  Kalshi public reads      8 req/s  (signed Basic tier is 20 req/s; public limit unpublished)
  Polymarket US gateway    2 req/s  (documented 25/s; measured heavy 429s on /book and /bbo)
  PredictIt                5 req/min (X-Rate-Limit-Limit-Minute: 5)
  ForecastEx static CSVs   2 req/s, once per refresh (files change daily / every 10 minutes)
Every request and 429 is counted and written to universe_refreshes.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import asdict
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert

from arb.storage.db import DB, UniverseGroup, UniverseMarket, UniverseRefresh, now
from arb.universe import ingest
from arb.universe.model import UGroup, UMarket
from arb.venues.http import VenueHTTP

log = logging.getLogger(__name__)

VENUES = ("kalshi", "polymarket_us", "predictit", "forecastex")
TRADABLE = {"kalshi", "polymarket_us"}
MARKET_COLS = {c.name for c in UniverseMarket.__table__.columns} - {"id"}
GROUP_COLS = {c.name for c in UniverseGroup.__table__.columns} - {
    "id"
}  # PredictIt and ForecastEx are read-only data sources


def _naive(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d.astimezone(UTC).replace(tzinfo=None) if d.tzinfo else d


class UniverseService:
    def __init__(self, db: DB, venues: Iterable[str] = VENUES, include_pm_sports: bool = False):
        self.db = db
        self.venues = [v for v in venues if v in VENUES]
        self.include_pm_sports = include_pm_sports
        self.http = {
            "kalshi": VenueHTTP(ingest.KALSHI, rate_per_s=8.0, burst=8),
            "polymarket_us": VenueHTTP(ingest.PM_GATEWAY, rate_per_s=2.0, burst=2),
            "predictit": VenueHTTP("https://www.predictit.org", rate_per_s=5 / 60, burst=1),
            "forecastex": VenueHTTP("https://forecastex.com", rate_per_s=2.0, burst=2),
        }
        self._kalshi_series: dict | None = None
        self.last_universe: datetime | None = None
        self.last_predictit: float = 0.0
        # latest ask ladders from price polls: (venue, market_id) -> {yes_asks, no_asks, price_ts}
        self.depth: dict[tuple[str, str], dict] = {}

    async def aclose(self) -> None:
        for h in self.http.values():
            await h.aclose()

    # ----- persistence -----
    def _save(self, venue: str, markets: list[UMarket], groups: list[UGroup]) -> None:
        ts = now()
        rows = []
        for m in markets:
            d = asdict(m)
            for k in ("close_time", "expected_settle", "price_ts"):
                d[k] = _naive(d[k])
            d.update(status="open", seen_at=ts)
            rows.append({k: v for k, v in d.items() if k in MARKET_COLS})
        grows = []
        for g in groups:
            d = asdict(g)
            for k in ("close_time", "expected_settle"):
                d[k] = _naive(d[k])
            d.update(status="open", seen_at=ts)
            grows.append({k: v for k, v in d.items() if k in GROUP_COLS})
        with self.db.engine.begin() as con:
            for i in range(0, len(rows), 500):
                chunk = rows[i : i + 500]
                stmt = insert(UniverseMarket).values(chunk)
                cols = {c: stmt.excluded[c] for c in chunk[0] if c not in ("venue", "market_id")}
                con.execute(
                    stmt.on_conflict_do_update(index_elements=["venue", "market_id"], set_=cols)
                )
            for i in range(0, len(grows), 500):
                chunk = grows[i : i + 500]
                stmt = insert(UniverseGroup).values(chunk)
                cols = {c: stmt.excluded[c] for c in chunk[0] if c not in ("venue", "event_id")}
                con.execute(
                    stmt.on_conflict_do_update(index_elements=["venue", "event_id"], set_=cols)
                )
            # markets and groups not seen in this full refresh are no longer open
            con.execute(
                update(UniverseMarket)
                .where(UniverseMarket.venue == venue, UniverseMarket.seen_at < ts)
                .values(status="gone")
            )
            con.execute(
                update(UniverseGroup)
                .where(UniverseGroup.venue == venue, UniverseGroup.seen_at < ts)
                .values(status="gone")
            )

    def _log(self, kind: str, venue: str, n: int, g: int, secs: float, s0, err: str = "") -> dict:
        s1 = self.http[venue].stats
        row = {
            "kind": kind,
            "venue": venue,
            "markets": n,
            "groups": g,
            "seconds": round(secs, 2),
            "requests": s1["requests"] - s0["requests"],
            "http_429": s1["429"] - s0["429"],
            "error": err,
        }
        with self.db.session() as s:
            s.add(UniverseRefresh(**row))
            s.commit()
        if row["http_429"]:
            log.warning(
                "%s %s: %s x 429 in %s requests", kind, venue, row["http_429"], row["requests"]
            )
        return row

    # ----- full refresh -----
    async def _one(self, venue: str) -> dict:
        h = self.http[venue]
        s0 = dict(h.stats)
        s0.setdefault("requests", 0)
        s0.setdefault("429", 0)
        t = time.monotonic()
        try:
            if venue == "kalshi":
                if self._kalshi_series is None:
                    self._kalshi_series = await ingest.kalshi_series(h)
                ms, gs = await ingest.kalshi_universe(h, self._kalshi_series)
            elif venue == "polymarket_us":
                ms, gs = await ingest.polymarket_universe(h, self.include_pm_sports)
            elif venue == "predictit":
                ms, gs = await ingest.predictit_universe(h)
                self.last_predictit = time.monotonic()
            else:
                ms, gs = await ingest.forecastex_universe(h)
        except Exception as e:  # noqa: BLE001
            log.warning("universe %s failed: %s", venue, type(e).__name__)
            return self._log("universe", venue, 0, 0, time.monotonic() - t, s0, type(e).__name__)
        self._save(venue, ms, gs)
        row = self._log("universe", venue, len(ms), len(gs), time.monotonic() - t, s0)
        log.info(
            "universe %s: %s markets, %s sets in %.1fs (%s requests, %s x 429)",
            venue,
            len(ms),
            len(gs),
            row["seconds"],
            row["requests"],
            row["http_429"],
        )
        return row

    async def refresh(self) -> list[dict]:
        rows = await asyncio.gather(*(self._one(v) for v in self.venues))
        self.last_universe = datetime.now(UTC)
        return list(rows)

    # ----- price polling -----
    async def poll_prices(self, keys: Iterable[tuple[str, str]]) -> dict[str, int]:
        """Refresh top of book for (venue, market_id) pairs. PredictIt is one request for
        everything and is skipped if polled in the last 60s."""
        by: dict[str, list[str]] = {}
        for v, m in keys:
            by.setdefault(v, []).append(m)
        out: dict[str, int] = {}

        async def go(venue: str, ids: list[str]) -> None:
            h = self.http[venue]
            s0 = {"requests": h.stats["requests"], "429": h.stats["429"]}
            t = time.monotonic()
            q: dict[str, dict] = {}
            err = ""
            try:
                if venue == "kalshi":
                    q = await ingest.kalshi_quotes(h, ids)
                elif venue == "polymarket_us":
                    q = await ingest.polymarket_quotes(h, ids)
                elif venue == "predictit" and time.monotonic() - self.last_predictit >= 60:
                    ms, _ = await ingest.predictit_universe(h)
                    self.last_predictit = time.monotonic()
                    want = set(ids)
                    q = {
                        m.market_id: {
                            "yes_bid": m.yes_bid,
                            "yes_ask": m.yes_ask,
                            "no_bid": m.no_bid,
                            "no_ask": m.no_ask,
                            "price_ts": m.price_ts,
                        }
                        for m in ms
                        if m.market_id in want
                    }
            except Exception as e:  # noqa: BLE001
                err = type(e).__name__
                log.warning("price poll %s failed: %s", venue, err)
            self._apply(venue, q)
            out[venue] = len(q)
            self._log("prices", venue, len(q), 0, time.monotonic() - t, s0, err)

        await asyncio.gather(*(go(v, ids) for v, ids in by.items() if v in self.http))
        return out

    def _apply(self, venue: str, quotes: dict[str, dict]) -> None:
        if not quotes:
            return
        for mid, q in quotes.items():
            if "yes_asks" in q:
                self.depth[(venue, mid)] = {
                    "yes_asks": q["yes_asks"],
                    "no_asks": q["no_asks"],
                    "price_ts": q.get("price_ts"),
                }
        with self.db.engine.begin() as con:
            for mid, q in quotes.items():
                vals = {k: q.get(k) for k in ("yes_bid", "yes_ask", "no_bid", "no_ask")}
                if "yes_ask_size" in q:
                    vals["yes_ask_size"] = q["yes_ask_size"]
                vals["price_ts"] = _naive(q.get("price_ts"))
                if q.get("status") and q["status"] not in ("active", "open"):
                    vals["status"] = q["status"]
                con.execute(
                    update(UniverseMarket)
                    .where(UniverseMarket.venue == venue, UniverseMarket.market_id == mid)
                    .values(**vals)
                )

    # ----- queries -----
    def markets(self, venue: str | None = None, ids: Iterable[str] | None = None):
        with self.db.session() as s:
            q = select(UniverseMarket).where(UniverseMarket.status == "open")
            if venue:
                q = q.where(UniverseMarket.venue == venue)
            if ids is not None:
                q = q.where(UniverseMarket.market_id.in_(list(ids)))
            return list(s.scalars(q))

    def groups(self, coverage: str | None = None, venue: str | None = None):
        with self.db.session() as s:
            q = select(UniverseGroup).where(UniverseGroup.status == "open")
            if coverage:
                q = q.where(UniverseGroup.coverage == coverage)
            if venue:
                q = q.where(UniverseGroup.venue == venue)
            return list(s.scalars(q))


class UniverseLoop:
    """Runs the full refresh every `refresh_s` (default 30 min) and polls prices for the
    watched set every `poll_s` (default 90 s). `watch()` returns the (venue, market_id) keys
    to poll (matched pairs + Strategy C candidates); `on_prices()` runs after each poll."""

    def __init__(
        self,
        svc: UniverseService,
        watch=None,
        on_prices=None,
        on_refresh=None,
        refresh_s: float = 1800.0,
        poll_s: float = 90.0,
    ):
        self.svc = svc
        self.watch = watch or (lambda: [])
        self.on_prices = on_prices
        self.on_refresh = on_refresh
        self.refresh_s = refresh_s
        self.poll_s = poll_s

    async def run(self, duration_s: float | None = None) -> None:
        loop = asyncio.get_event_loop()
        start = loop.time()
        next_refresh = start
        while True:
            t = loop.time()
            if t >= next_refresh:
                await self.svc.refresh()
                next_refresh = t + self.refresh_s
                if self.on_refresh is not None:
                    try:
                        r = self.on_refresh()
                        if asyncio.iscoroutine(r):
                            await r
                    except Exception:  # noqa: BLE001
                        log.exception("on_refresh failed")
            keys = list(self.watch())
            if keys:
                await self.svc.poll_prices(keys)
            if self.on_prices is not None:
                try:
                    r = self.on_prices()
                    if asyncio.iscoroutine(r):
                        await r
                except Exception:  # noqa: BLE001
                    log.exception("on_prices failed")
            if duration_s and loop.time() - start >= duration_s:
                return
            await asyncio.sleep(max(0.0, self.poll_s - (loop.time() - t)))
