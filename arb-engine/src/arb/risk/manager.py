"""Risk controls: live gating, per-arb and daily caps, kill switch."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import func, select

from arb import safety
from arb.config import Settings
from arb.storage.db import DB, PaperTrade, now

log = logging.getLogger(__name__)


class RiskError(RuntimeError):
    pass


class RiskManager:
    def __init__(self, settings: Settings, db: DB, exposure_fn=None):
        self.s = settings
        self.db = db
        self.exposure_fn = exposure_fn  # ledger-backed open exposure; legacy table otherwise

    # ----- kill switch -----
    @property
    def killed(self) -> bool:
        return self.s.kill_switch_file.exists()

    def engage_kill(self, reason: str = "manual") -> None:
        self.s.kill_switch_file.write_text(f"{now().isoformat()} {reason}\n")
        self.db.audit("kill_switch", {"reason": reason})
        log.warning("KILL SWITCH ENGAGED: %s", reason)

    def release_kill(self) -> None:
        if self.s.kill_switch_file.exists():
            self.s.kill_switch_file.unlink()
        self.db.audit("kill_switch_release", "manual")

    # ----- mode gating -----
    def live_allowed(self) -> tuple[bool, list[str]]:
        why = []
        if not safety.LIVE_TRADING_ENABLED:
            why.append("LIVE_TRADING_ENABLED is False in code (src/arb/safety.py)")
        if self.s.trading_mode != "live":
            why.append("TRADING_MODE is not 'live'")
        if not self.s.live_confirmed_file.exists():
            why.append("LIVE_CONFIRMED file missing (create it by hand)")
        if self.s.max_stake_per_arb <= 0:
            why.append("MAX_STAKE_PER_ARB not set")
        if self.s.max_daily_exposure <= 0:
            why.append("MAX_DAILY_EXPOSURE not set")
        if self.killed:
            why.append("kill switch engaged")
        return (not why, why)

    def effective_mode(self) -> str:
        mode = self.s.trading_mode
        if mode == "live":
            ok, why = self.live_allowed()
            if not ok:
                log.warning(
                    "live requested but blocked: %s. Falling back to paper.", "; ".join(why)
                )
                return "paper"
        if mode == "demo" and not (self.s.kalshi_key_id and self.s.kalshi_private_key_path):
            log.warning("DEMO requested but no Kalshi demo key is configured. Using PAPER.")
            return "paper"
        if mode == "demo" and self.s.kalshi_env != "demo":
            log.warning("DEMO requires KALSHI_ENV=demo. Using PAPER.")
            return "paper"
        if mode not in {"paper", "demo", "live"}:
            return "paper"
        return mode

    def mode_label(self) -> str:
        return safety.mode_label(self.effective_mode())

    # ----- caps -----
    def daily_exposure(self, mode: str) -> float:
        if self.exposure_fn is not None:
            return float(self.exposure_fn(mode))
        since: datetime = now() - timedelta(hours=24)
        with self.db.session() as s:
            total = s.scalar(
                select(func.coalesce(func.sum(PaperTrade.cost), 0.0)).where(
                    PaperTrade.mode == mode,
                    PaperTrade.ts >= since,
                    PaperTrade.status.in_(["filled", "partial", "resting"]),
                )
            )
        return float(total or 0.0)

    def check_trade(self, cost: float, mode: str) -> None:
        if self.killed:
            raise RiskError("kill switch engaged")
        if cost > self.s.max_stake_per_arb + 1e-9:
            raise RiskError(f"cost {cost:.2f} exceeds MAX_STAKE_PER_ARB {self.s.max_stake_per_arb}")
        if self.daily_exposure(mode) + cost > self.s.max_daily_exposure + 1e-9:
            raise RiskError("MAX_DAILY_EXPOSURE would be exceeded")
