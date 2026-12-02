from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

from hypothesis import given, strategies as st
import pytest

from custom_components.chargekeeper.const import Role
from custom_components.chargekeeper.sessions import Poll
from custom_components.chargekeeper.usage import EMPTY, Pattern, Usage, Weekday, profile, step

LONDON = ZoneInfo("Europe/London")
START = datetime(2026, 11, 2, 6, tzinfo=UTC)


def _run(polls: list[tuple[datetime, dict[Role, str]]]) -> Usage:
    usage = EMPTY
    for at, values in polls:
        usage = step(usage, Poll(at=at, values=values), LONDON)
    return usage


def test_a_trip_without_the_odometer_has_no_distance() -> None:
    usage = _run(
        [
            (START, {Role.LOCATION: "home", Role.LEVEL: "80"}),
            (START + timedelta(hours=1), {Role.LOCATION: "not_home", Role.LEVEL: "79"}),
            (START + timedelta(hours=2), {Role.LEVEL: "70"}),
            (START + timedelta(hours=3), {Role.LEVEL: "75"}),
            (START + timedelta(hours=4), {Role.LOCATION: "home", Role.LEVEL: "73"}),
        ]
    )

    (trip,) = usage.trips
    assert trip.used_percent == 12
    assert trip.km is None
    assert usage.days == {date(2026, 11, 2): 12}
    assert usage.away is None


def test_the_first_location_is_not_a_departure() -> None:
    usage = _run([(START, {Role.LOCATION: "not_home"}), (START + timedelta(hours=1), {Role.LOCATION: "home"})])

    assert usage.departures == ()
    assert usage.trips == ()


def test_days_are_local_days() -> None:
    summer = datetime(2026, 7, 1, 22, 30, tzinfo=UTC)

    usage = _run([(summer, {Role.LEVEL: "80"}), (summer + timedelta(minutes=40), {Role.LEVEL: "78"})])

    # 23:10 UTC is ten past midnight in London.
    assert usage.days == {date(2026, 7, 2): 2}


def test_four_weeks_and_a_day_are_kept() -> None:
    polls = []
    for offset in range(40):
        at = START + timedelta(days=offset)
        polls += [
            (at, {Role.LOCATION: "home", Role.LEVEL: "80"}),
            (at + timedelta(hours=1), {Role.LOCATION: "not_home", Role.LEVEL: "75"}),
            (at + timedelta(hours=2), {Role.LOCATION: "home"}),
        ]

    usage = _run(polls)

    assert min(usage.days) == date(2026, 12, 11) - timedelta(days=29)
    assert len(usage.departures) == len(usage.trips) == 30


def test_stored_usage_reads_back_the_same() -> None:
    usage = _run(
        [
            (START, {Role.LOCATION: "home", Role.LEVEL: "80", Role.ODOMETER: "100.0"}),
            (START + timedelta(hours=1), {Role.LOCATION: "not_home", Role.LEVEL: "79"}),
            (START + timedelta(hours=2), {Role.LOCATION: "home", Role.LEVEL: "70", Role.ODOMETER: "160.5"}),
            (START + timedelta(hours=3), {Role.LOCATION: "not_home"}),
        ]
    )

    assert Usage.from_json(usage.to_json()) == usage
    assert Usage.from_json(EMPTY.to_json()) == EMPTY
    assert usage.trips[0].km == 60.5


def test_nothing_learned_yet() -> None:
    learned = profile(EMPTY, datetime(2026, 11, 2, 12, tzinfo=LONDON), 52.5)

    assert learned.days_learned == 0
    assert learned.daily_use_p90_percent is None
    assert learned.daily_use_p90_kwh is None
    assert learned.kwh_per_km is None
    assert learned.pattern is Pattern.LEARNING
    assert learned.next_departure is None


def test_one_complete_day_is_its_own_p90() -> None:
    usage = _run([(START, {Role.LEVEL: "80"}), (START + timedelta(hours=1), {Role.LEVEL: "80"})])
    usage = step(usage, Poll(at=START + timedelta(days=1), values={Role.LEVEL: "71"}), LONDON)

    learned = profile(usage, datetime(2026, 11, 4, 12, tzinfo=LONDON), 50)

    assert learned.days_learned == 1
    assert learned.daily_use_p90_percent == 9
    assert learned.daily_use_p90_kwh == 4.5


@pytest.mark.parametrize(
    ("weekday", "regular"),
    [
        (Weekday(days=4, departures=3, usual=time(8), spread_minutes=60), True),
        (Weekday(days=4, departures=2, usual=time(8), spread_minutes=10), False),
        (Weekday(days=2, departures=2, usual=time(8), spread_minutes=10), False),
        (Weekday(days=4, departures=4, usual=time(8), spread_minutes=61), False),
        (Weekday(days=4, departures=1, usual=time(8), spread_minutes=None), False),
    ],
)
def test_a_regular_weekday(weekday: Weekday, regular: bool) -> None:
    assert weekday.regular is regular


LEVELS = st.lists(st.integers(min_value=0, max_value=100), min_size=1, max_size=60)
PLACES = st.lists(st.sampled_from(["home", "not_home", "work"]), min_size=1, max_size=60)


@given(levels=LEVELS, places=PLACES)
def test_use_is_every_drop_and_trips_use_no_more(levels: list[int], places: list[str]) -> None:
    levels = levels[: len(places)]
    polls = [
        (START + timedelta(minutes=30 * index), {Role.LEVEL: str(level), Role.LOCATION: place})
        for index, (level, place) in enumerate(zip(levels, places, strict=False))
    ]

    usage = _run(polls)

    drops = sum(max(before - after, 0) for before, after in pairwise(levels))
    assert sum(usage.days.values()) == drops
    away = 0 if usage.away is None else usage.away.used_percent
    assert sum(trip.used_percent for trip in usage.trips) + away <= drops
    assert len(usage.trips) <= len(usage.departures) <= len(usage.trips) + 1
    assert Usage.from_json(usage.to_json()) == usage
