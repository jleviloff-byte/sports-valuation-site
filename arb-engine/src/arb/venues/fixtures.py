"""Fixture loading and recording. Recorded responses must be stripped of account data."""

from __future__ import annotations

import json
import re
from pathlib import Path

from arb.config import ROOT

FIXTURES = ROOT / "fixtures"
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")

# Keys never written to fixtures.
_STRIP = {"apiKey", "api_key", "member_id", "user_id", "account_id", "client_order_id", "balance"}


def _name(name: str) -> str:
    return _SAFE.sub("_", name)


def load(venue: str, name: str):
    path = FIXTURES / venue / f"{_name(name)}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text())


def _scrub(obj):
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items() if k not in _STRIP}
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    return obj


def record(venue: str, name: str, payload) -> Path:
    path = FIXTURES / venue / f"{_name(name)}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_scrub(payload), indent=1, default=str))
    return path
