"""Code-level trading lock.

LIVE_TRADING_ENABLED is a source constant, not an env var or config value. While it is False,
every code path that sends an order to a real-money venue raises LiveTradingLocked before any
network call, and the attempt is written to the Python log and to an append-only file.

Kalshi demo (demo-api.kalshi.co, play money) is allowed when keys exist; it is labeled DEMO.
Polymarket US has no sandbox, so every Polymarket US order counts as live.

To change this, edit this file by hand and get it reviewed. Nothing in the program sets it.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LIVE_TRADING_ENABLED = False

ROOT = Path(__file__).resolve().parents[2]
ATTEMPT_LOG = ROOT / "data" / "live_order_attempts.log"

PAPER, DEMO, LIVE = "PAPER", "DEMO", "LIVE"

log = logging.getLogger("arb.safety")


class LiveTradingLocked(PermissionError):
    """Raised when anything tries to send a real-money order while the lock is on."""


def _safe_order(order: dict[str, Any]) -> dict[str, Any]:
    keep = ("venue", "market_id", "side", "action", "count", "limit_price", "tif")
    return {k: order.get(k) for k in keep}


def record_attempt(venue: str, order: dict[str, Any], where: str) -> None:
    row = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "event": "LIVE_ORDER_BLOCKED",
        "venue": venue,
        "where": where,
        "order": _safe_order(order),
    }
    log.error("LIVE ORDER BLOCKED (LIVE_TRADING_ENABLED=False): %s", json.dumps(row))
    try:
        ATTEMPT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with ATTEMPT_LOG.open("a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:  # pragma: no cover  logging must never mask the block
        log.exception("could not write %s", ATTEMPT_LOG)


def assert_order_allowed(venue: str, env: str, order: dict[str, Any], where: str) -> None:
    """env is DEMO (play-money exchange) or LIVE (real money). Raises when LIVE is locked."""
    if env == DEMO:
        return
    if not LIVE_TRADING_ENABLED:
        record_attempt(venue, order, where)
        raise LiveTradingLocked(
            f"live order to {venue} blocked: LIVE_TRADING_ENABLED is False in arb/safety.py"
        )


def mode_label(mode: str) -> str:
    return {"paper": PAPER, "demo": DEMO, "live": LIVE}.get(mode.lower(), mode.upper())
