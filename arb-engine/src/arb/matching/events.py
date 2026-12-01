"""Cross-venue event matching with a confidence score.

Matches below AUTO_THRESHOLD go to the review queue and are never auto-traded.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime

from arb.matching.teams import canonical, same_team
from arb.models import Event

AUTO_THRESHOLD = 0.90
TIME_TOLERANCE_S = 6 * 3600  # Kalshi/Polymarket start times can be approximate (close time based)


@dataclass
class EventMatch:
    match_id: str
    league: str
    home: str
    away: str
    start_time: datetime
    members: dict[str, Event] = field(default_factory=dict)  # venue -> event
    confidence: float = 1.0
    notes: list[str] = field(default_factory=list)

    @property
    def auto_ok(self) -> bool:
        return self.confidence >= AUTO_THRESHOLD

    def team_key(self, name: str) -> str | None:
        """Map a raw team name to 'home' / 'away' canonical name for this match."""
        if same_team(name, self.home, self.league) >= 0.75:
            return self.home
        if same_team(name, self.away, self.league) >= 0.75:
            return self.away
        return None


def _time_score(a: datetime, b: datetime) -> float:
    dt = abs((a - b).total_seconds())
    if dt <= 1800:
        return 1.0
    if dt >= TIME_TOLERANCE_S:
        return 0.0
    return 1.0 - 0.5 * (dt - 1800) / (TIME_TOLERANCE_S - 1800)


def pair_score(a: Event, b: Event) -> float:
    if a.league.upper() != b.league.upper():
        return 0.0
    direct = min(
        same_team(a.home_team, b.home_team, a.league),
        same_team(a.away_team, b.away_team, a.league),
    )
    swapped = min(
        same_team(a.home_team, b.away_team, a.league),
        same_team(a.away_team, b.home_team, a.league),
    )
    team = max(direct, swapped * 0.95)  # home/away disagreement costs a little confidence
    return team * _time_score(a.start_time, b.start_time)


def match_events(events: list[Event], anchor_venue: str | None = None) -> list[EventMatch]:
    """Greedy clustering: each event joins the best existing match scoring >= 0.5."""
    ordered = sorted(events, key=lambda e: (e.venue != anchor_venue, e.start_time))
    matches: list[EventMatch] = []
    for ev in ordered:
        best, best_s = None, 0.0
        for m in matches:
            if ev.venue in m.members:
                continue
            s = min(pair_score(ev, other) for other in m.members.values())
            if s > best_s:
                best, best_s = m, s
        if best is not None and best_s >= 0.5:
            best.members[ev.venue] = ev
            best.confidence = min(best.confidence, best_s)
            if best_s < AUTO_THRESHOLD:
                best.notes.append(f"{ev.venue} matched at {best_s:.2f}")
        else:
            home = canonical(ev.home_team, ev.league)[0]
            away = canonical(ev.away_team, ev.league)[0]
            mid = hashlib.sha1(
                f"{ev.league}|{home}|{away}|{ev.start_time.date()}".encode()
            ).hexdigest()[:12]
            matches.append(EventMatch(mid, ev.league, home, away, ev.start_time, {ev.venue: ev}))
    return matches
