from datetime import UTC, datetime, timedelta

from arb.matching.events import match_events
from arb.models import Event

T = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)


def ev(venue, home, away, dt=0, league="NBA"):
    return Event(
        venue=venue,
        venue_event_id=f"{venue}-{home}",
        league=league,
        home_team=home,
        away_team=away,
        start_time=T + timedelta(hours=dt),
    )


def test_matches_across_name_styles():
    ms = match_events(
        [
            ev("odds_api", "Chicago Bulls", "Los Angeles Lakers"),
            ev("kalshi", "Chicago", "LA Lakers", dt=0.25),
            ev("polymarket_us", "Bulls", "Lakers"),
        ]
    )
    assert len(ms) == 1
    assert set(ms[0].members) == {"odds_api", "kalshi", "polymarket_us"}
    assert ms[0].auto_ok


def test_time_far_apart_not_matched():
    ms = match_events(
        [
            ev("odds_api", "Chicago Bulls", "Boston Celtics"),
            ev("kalshi", "Chicago Bulls", "Boston Celtics", dt=30),
        ]
    )
    assert len(ms) == 2


def test_low_confidence_goes_to_review():
    ms = match_events(
        [
            ev("odds_api", "Chicago Bulls", "Boston Celtics"),
            ev("kalshi", "Chicago Bulls", "Boston Celtics", dt=4),
        ]
    )
    assert len(ms) == 1 and not ms[0].auto_ok
