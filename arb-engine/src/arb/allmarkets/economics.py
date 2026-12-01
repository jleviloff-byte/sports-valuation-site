"""Economics: hurdle rate, annualized return, and pre-funded cash per venue.

Hurdle (configurable): HURDLE_RATE if set, otherwise the higher of the 3-month T-bill yield and
the interest rate paid on positions at the opportunity's venues. The T-bill yield is read from
FRED (DGS3MO, bond-equivalent, daily) and cached for 12 hours; if FRED is unreachable it falls
back to TBILL_YIELD or 4.35% (DGS3MO on 2026-11-27, docs/research/ALL_MARKETS.md).

Annualized return is simple, not compounded: net edge x 365 / days until expected settlement.
A position on Kalshi or ForecastEx still earns that venue's rate while it waits, so the real
opportunity cost there is roughly (T-bill - venue rate); the stricter hurdle is applied as asked
and both numbers are shown.
"""

from __future__ import annotations

import logging
import os
import time

import httpx

log = logging.getLogger(__name__)

DEFAULT_TBILL = 0.0435
# Interest on cash and positions (docs/research/ALL_MARKETS.md, checked 2026-12-01)
DEFAULT_VENUE_RATES = {
    "kalshi": 0.035,
    "forecastex": 0.0338,
    "polymarket_us": 0.0,
    "predictit": 0.0,
}


def _env_float(name: str) -> float | None:
    v = os.getenv(name)
    if v in (None, ""):
        return None
    try:
        x = float(v)
    except ValueError:
        return None
    return x / 100.0 if x > 1 else x  # accept 4.35 or 0.0435


class Rates:
    def __init__(self, fetch: bool = True):
        self.fetch = fetch
        self._tbill: tuple[float, float, str] | None = None  # (rate, fetched_at, source)

    def venue_rate(self, venue: str) -> float:
        v = _env_float(f"VENUE_RATE_{venue.upper()}")
        return v if v is not None else DEFAULT_VENUE_RATES.get(venue, 0.0)

    def tbill(self) -> tuple[float, str]:
        env = _env_float("TBILL_YIELD")
        if env is not None:
            return env, "TBILL_YIELD"
        if self._tbill and time.time() - self._tbill[1] < 12 * 3600:
            return self._tbill[0], self._tbill[2]
        if self.fetch:
            try:
                r = httpx.get(
                    "https://fred.stlouisfed.org/graph/fredgraph.csv",
                    params={"id": "DGS3MO"},
                    timeout=15,
                )
                rows = [x.split(",") for x in r.text.strip().splitlines()[1:]]
                last = [x for x in rows if len(x) == 2 and x[1] not in ("", ".")][-1]
                rate = float(last[1]) / 100.0
                self._tbill = (rate, time.time(), f"FRED DGS3MO {last[0]}")
                return rate, self._tbill[2]
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "T-bill fetch failed (%s); using %.2f%%", type(e).__name__, DEFAULT_TBILL * 100
                )
        self._tbill = (DEFAULT_TBILL, time.time(), "default 4.35% (DGS3MO 2026-11-27)")
        return DEFAULT_TBILL, self._tbill[2]

    def hurdle(self, venues: list[str] | tuple[str, ...]) -> float:
        fixed = _env_float("HURDLE_RATE")
        if fixed is not None:
            return fixed
        tb, _ = self.tbill()
        return max([tb] + [self.venue_rate(v) for v in venues])

    def describe(self) -> dict:
        tb, src = self.tbill()
        return {
            "hurdle_override": _env_float("HURDLE_RATE"),
            "tbill": tb,
            "tbill_source": src,
            "venue_rates": {v: self.venue_rate(v) for v in DEFAULT_VENUE_RATES},
        }
