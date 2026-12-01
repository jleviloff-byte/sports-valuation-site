"""Venue-neutral market universe: one row per binary market, grouped into outcome sets."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

CATEGORIES = ("politics", "economics", "finance", "crypto", "weather", "culture", "sports", "other")

# Coverage of an outcome set (Strategy C may only trade EXHAUSTIVE sets).
EXHAUSTIVE, NOT_EXHAUSTIVE, UNSURE = "EXHAUSTIVE", "NOT_EXHAUSTIVE", "UNSURE"


@dataclass
class UMarket:
    venue: str
    market_id: str
    event_id: str
    category: str
    title: str  # the question
    outcome: str  # the YES outcome label within its set ("Yes" for a plain binary)
    rules_text: str = ""
    resolution_source: str = ""
    close_time: datetime | None = None
    expected_settle: datetime | None = None
    url: str = ""
    yes_bid: float | None = None
    yes_ask: float | None = None
    no_bid: float | None = None
    no_ask: float | None = None
    yes_ask_size: float | None = None
    no_ask_size: float | None = None
    price_ts: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class UGroup:
    """Markets in one event. mutually_exclusive is what the venue says (None = not stated);
    coverage is EXHAUSTIVE only when the rules confirm one outcome must win."""

    venue: str
    event_id: str
    category: str
    title: str
    market_ids: list[str]
    mutually_exclusive: bool | None
    coverage: str = UNSURE
    coverage_reason: str = ""
    close_time: datetime | None = None
    expected_settle: datetime | None = None


def ts(s: Any) -> datetime | None:
    if not s or s in ("NA", "N/A"):
        return None
    if isinstance(s, datetime):
        return s if s.tzinfo else s.replace(tzinfo=UTC)
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def f(x: Any) -> float | None:
    if x is None or x == "":
        return None
    if isinstance(x, dict):
        x = x.get("value")
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


OTHER_RE = re.compile(
    r"^\s*(other|others|any other|someone else|anyone else|no one|nobody|none|none of (the )?above|"
    r"field|the field|another (candidate|team|person|company)|tie|no winner)\b",
    re.I,
)


def _decimals(x: float) -> int:
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return len(s.split(".")[1]) if "." in s else 0


def is_catch_all(label: str) -> bool:
    return bool(OTHER_RE.search(label or ""))


def classify_coverage(
    group: UGroup, markets: list[UMarket], strikes: list[tuple[str, float | None, float | None]]
) -> tuple[str, str]:
    """Rules-based coverage check for a mutually exclusive set.

    EXHAUSTIVE when (a) the venue marks the set mutually exclusive AND it has a catch-all
    outcome (Other / None / Field / Tie / No one), or (b) the outcomes are numeric ranges that
    tile the whole line: a lower tail, an upper tail, and contiguous ranges in between.
    Anything else is UNSURE (manual review) or NOT_EXHAUSTIVE (not mutually exclusive).
    """
    if group.mutually_exclusive is False:
        return NOT_EXHAUSTIVE, "venue says outcomes are not mutually exclusive"
    if len(markets) < 2:
        return NOT_EXHAUSTIVE, "fewer than 2 outcomes"
    if group.mutually_exclusive and any(is_catch_all(m.outcome) for m in markets):
        return EXHAUSTIVE, "mutually exclusive with a catch-all outcome"
    if strikes and len(strikes) == len(markets):
        lows = [s for s in strikes if s[0] in {"less", "less_or_equal"}]
        highs = [s for s in strikes if s[0] in {"greater", "greater_or_equal"}]
        mids = sorted(
            (s for s in strikes if s[0] == "between" and s[1] is not None and s[2] is not None),
            key=lambda s: s[1],
        )
        if len(lows) == 1 and len(highs) == 1 and len(mids) == len(strikes) - 2:
            edges = [lows[0][2]] + [x for m in mids for x in (m[1], m[2])] + [highs[0][1]]
            if all(e is not None for e in edges):
                gaps = [edges[i + 1] - edges[i] for i in range(0, len(edges) - 1, 2)]
                decimals = max(_decimals(e) for e in edges)
                tick = 10.0**-decimals
                if all(-1e-9 <= g <= tick + 1e-9 for g in gaps):
                    return EXHAUSTIVE, "numeric ranges tile the line (lower tail to upper tail)"
            return UNSURE, "range set with a gap or overlap"
    if group.mutually_exclusive:
        return UNSURE, "mutually exclusive but no catch-all outcome: needs review"
    return UNSURE, "venue does not state whether outcomes are mutually exclusive"
