"""Runtime config from environment variables. Secrets are read, never logged."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

SECRET_KEYS = {
    "ODDS_API_KEY",
    "KALSHI_API_KEY_ID",
    "POLYMARKET_US_KEY_ID",
    "POLYMARKET_US_SECRET_KEY",
}


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


def _live_flag() -> bool:
    from arb import safety

    return safety.LIVE_TRADING_ENABLED


@dataclass
class Settings:
    trading_mode: str = field(default_factory=lambda: os.getenv("TRADING_MODE", "paper").lower())
    kalshi_env: str = field(default_factory=lambda: os.getenv("KALSHI_ENV", "demo").lower())
    max_stake_per_arb: float = field(default_factory=lambda: _f("MAX_STAKE_PER_ARB", 100.0))
    max_daily_exposure: float = field(default_factory=lambda: _f("MAX_DAILY_EXPOSURE", 500.0))
    min_net_edge_pct: float = field(default_factory=lambda: _f("MIN_NET_EDGE_PCT", 0.5))
    state: str = field(default_factory=lambda: os.getenv("STATE", "IL").upper())
    data_source: str = field(default_factory=lambda: os.getenv("DATA_SOURCE", "auto").lower())
    db_path: Path = field(
        default_factory=lambda: Path(os.getenv("ARB_DB", str(ROOT / "data" / "arb.db")))
    )
    ledger_path: Path = field(
        default_factory=lambda: Path(os.getenv("ARB_LEDGER", str(ROOT / "data" / "ledger.db")))
    )
    paper_bankroll: float = field(default_factory=lambda: _f("PAPER_BANKROLL", 10_000.0))

    def venue_funding(self, venues=("kalshi", "polymarket_us")) -> dict[str, float]:
        """Pre-funded paper cash per venue: PAPER_CASH_<VENUE>, else an equal split."""
        out = {}
        for v in venues:
            env = os.getenv(f"PAPER_CASH_{v.upper()}")
            out[v] = float(env) if env else round(self.paper_bankroll / len(venues), 2)
        return out

    fixtures_dir: Path = ROOT / "fixtures"
    live_confirmed_file: Path = ROOT / "LIVE_CONFIRMED"
    kill_switch_file: Path = ROOT / "KILL_SWITCH"

    @property
    def odds_api_key(self) -> str | None:
        return os.getenv("ODDS_API_KEY") or None

    @property
    def kalshi_key_id(self) -> str | None:
        return os.getenv("KALSHI_API_KEY_ID") or None

    @property
    def kalshi_private_key_path(self) -> str | None:
        return os.getenv("KALSHI_PRIVATE_KEY_PATH") or None

    @property
    def polymarket_key_id(self) -> str | None:
        return os.getenv("POLYMARKET_US_KEY_ID") or None

    @property
    def polymarket_secret(self) -> str | None:
        return os.getenv("POLYMARKET_US_SECRET_KEY") or None

    @property
    def fixtures_mode(self) -> bool:
        if self.data_source == "fixtures":
            return True
        if self.data_source == "live":
            return False
        return False  # auto: try live, fall back to fixtures per venue on failure

    def public_view(self) -> dict:
        """Config safe to display: no secrets, only whether keys are present."""
        return {
            "trading_mode": self.trading_mode,
            "kalshi_env": self.kalshi_env,
            "max_stake_per_arb": self.max_stake_per_arb,
            "max_daily_exposure": self.max_daily_exposure,
            "min_net_edge_pct": self.min_net_edge_pct,
            "state": self.state,
            "paper_bankroll": self.paper_bankroll,
            "data_source": self.data_source,
            "keys_present": {
                "odds_api": bool(self.odds_api_key),
                "kalshi": bool(self.kalshi_key_id and self.kalshi_private_key_path),
                "polymarket_us": bool(self.polymarket_key_id and self.polymarket_secret),
            },
            "live_confirmed_file": self.live_confirmed_file.exists(),
            "live_trading_enabled_in_code": _live_flag(),
            "kill_switch_engaged": self.kill_switch_file.exists(),
        }
