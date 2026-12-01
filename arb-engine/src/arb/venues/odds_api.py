"""The Odds API v4 connector. Read-only sportsbook odds.

Docs: https://the-odds-api.com/liveapi/guides/v4/ (checked 2026-12-01, see
docs/research/02_sportsbooks.md).
  GET /v4/sports/{sport}/odds?apiKey=&regions=us,us2&markets=h2h,spreads,totals&oddsFormat=decimal
  Cost per call = (number of markets) x (number of regions). Empty responses cost nothing.
  Quota headers: x-requests-remaining, x-requests-used, x-requests-last.
Sportsbooks have no public bet-placement API, so this connector never trades.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

from arb.config import Settings
from arb.models import Event, Market, Outcome, Quote, Venue, VenueKind
from arb.venues import fixtures
from arb.venues.base import VenueConnector
from arb.venues.http import VenueHTTP

log = logging.getLogger(__name__)

BASE_URL = "https://api.the-odds-api.com"
SPORTS = {
    "NFL": "americanfootball_nfl",
    "NCAAF": "americanfootball_ncaaf",
    "NBA": "basketball_nba",
    "NCAAB": "basketball_ncaab",
    "NHL": "icehockey_nhl",
    "MLB": "baseball_mlb",
}
LEAGUE_BY_KEY = {v: k for k, v in SPORTS.items()}
MARKET_TYPES = {"h2h": "moneyline", "spreads": "spread", "totals": "total"}

# Books licensed in Illinois (see research 02). Others are still shown but flagged.
IL_BOOKS = {
    "draftkings",
    "fanduel",
    "betmgm",
    "williamhill_us",
    "caesars",
    "fanatics",
    "espnbet",
    "betrivers",
    "ballybet",
    "hardrockbet",
    "circasports",
}


def request_cost(markets: list[str], regions: list[str]) -> int:
    return len(markets) * len(regions)


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


class OddsAPIConnector(VenueConnector):
    venue = Venue(key="odds_api", name="The Odds API", kind=VenueKind.SPORTSBOOK, tradable=False)

    def __init__(
        self,
        settings: Settings | None = None,
        sports: list[str] | None = None,
        markets: list[str] | None = None,
        regions: list[str] | None = None,
        cache_ttl_s: float = 120.0,
        http: VenueHTTP | None = None,
    ):
        self.s = settings or Settings()
        self.sports = sports or list(SPORTS)
        self.markets = markets or ["h2h", "spreads", "totals"]
        self.regions = regions or ["us", "us2"]
        self.cache_ttl_s = cache_ttl_s
        self._cache: dict[str, tuple[float, list]] = {}
        self.quota = {"remaining": None, "used": None, "last": None}
        self.using_fixtures = self.s.fixtures_mode or not self.s.odds_api_key
        self.http = http or VenueHTTP(BASE_URL, rate_per_s=1.0, burst=2)
        self._events: dict[str, dict] = {}

    async def fetch_sport(self, sport_key: str) -> list[dict]:
        now = time.monotonic()
        hit = self._cache.get(sport_key)
        if hit and now - hit[0] < self.cache_ttl_s:
            return hit[1]
        data = None
        if not self.using_fixtures:
            try:
                resp = await self.http.request(
                    "GET",
                    f"/v4/sports/{sport_key}/odds",
                    params={
                        "apiKey": self.s.odds_api_key,
                        "regions": ",".join(self.regions),
                        "markets": ",".join(self.markets),
                        "oddsFormat": "decimal",
                        "dateFormat": "iso",
                    },
                )
                for h in ("remaining", "used", "last"):
                    v = resp.headers.get(f"x-requests-{h}")
                    if v is not None:
                        self.quota[h] = float(v)
                if resp.status_code == 200:
                    data = resp.json()
                else:  # do not echo the URL: it contains the key
                    log.warning("odds api %s returned %s", sport_key, resp.status_code)
            except Exception as e:  # network blocked etc.
                log.warning("odds api unavailable (%s), falling back to fixtures", type(e).__name__)
                self.using_fixtures = True
        if data is None:
            data = fixtures.load("odds_api", sport_key) or []
        self._cache[sport_key] = (now, data)
        return data

    async def list_events(self) -> list[Event]:
        out: list[Event] = []
        for league in self.sports:
            for ev in await self.fetch_sport(SPORTS[league]):
                self._events[ev["id"]] = ev
                out.append(
                    Event(
                        venue="odds_api",
                        venue_event_id=ev["id"],
                        league=league,
                        home_team=ev["home_team"],
                        away_team=ev["away_team"],
                        start_time=_ts(ev["commence_time"]),
                        title=f"{ev['away_team']} @ {ev['home_team']}",
                    )
                )
        return out

    async def get_markets(self, event: Event) -> list[Market]:
        raw = self._events.get(event.venue_event_id)
        if raw is None:
            return []
        out: list[Market] = []
        for bm in raw.get("bookmakers", []):
            for mk in bm.get("markets", []):
                mtype = MARKET_TYPES.get(mk["key"])
                if not mtype:
                    continue
                outcomes = [
                    Outcome(
                        key=o["name"],
                        label=o["name"] + (f" {o['point']:+g}" if "point" in o else ""),
                        venue_outcome_id=o["name"],
                        point=o.get("point"),
                    )
                    for o in mk["outcomes"]
                ]
                line = None
                if mtype == "total" and outcomes:
                    line = outcomes[0].point
                elif mtype == "spread":
                    home = [o for o in outcomes if o.key == raw["home_team"]]
                    line = home[0].point if home else None
                m = Market(
                    venue=bm["key"],
                    venue_market_id=f"{raw['id']}:{bm['key']}:{mk['key']}",
                    event_id=raw["id"],
                    market_type=mtype,
                    outcomes=outcomes,
                    line=line,
                    rules_key=f"sportsbook:{mtype}",
                )
                m._prices = {o["name"]: o["price"] for o in mk["outcomes"]}  # type: ignore[attr-defined]
                out.append(m)
        return out

    async def get_quotes(self, market: Market) -> list[Quote]:
        prices: dict = getattr(market, "_prices", {})
        return [
            Quote(
                venue=market.venue,
                market_id=market.venue_market_id,
                outcome_key=o.key,
                decimal_odds=float(prices[o.key]),
            )
            for o in market.outcomes
            if o.key in prices and float(prices[o.key]) > 1.0
        ]

    async def aclose(self) -> None:
        await self.http.aclose()
