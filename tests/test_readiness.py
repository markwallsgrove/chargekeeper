from datetime import UTC, datetime, timedelta

from custom_components.chargekeeper.planner import Charge
from custom_components.chargekeeper.readiness import Readiness, planned_levels, readiness, summary
from custom_components.chargekeeper.sessions import ChargeSession
from custom_components.chargekeeper.usage import Trip

T0 = datetime(2026, 12, 1, 18, tzinfo=UTC)


def _charge(start: datetime, hours: float, level_from: float, level_to: float) -> Charge:
    return Charge(
        start=start,
        end=start + timedelta(hours=hours),
        level_from=level_from,
        level_to=level_to,
        need_level=level_to,
        energy_kwh=0,
        cost=None,
        label="Need",
        need="cal-need",
        short=False,
    )


def _session(start: datetime, hours: float, before: float, after: float, location: str = "home") -> ChargeSession:
    return ChargeSession(
        started_at=start,
        ended_at=start + timedelta(hours=hours),
        level_before=before,
        level_after=after,
        energy_added_kwh=0,
        location=location,
        charger_type=None,
        wall_before_kwh=None,
        wall_after_kwh=None,
    )


def _hourly(*levels: float) -> list[tuple[datetime, float]]:
    return [(T0 + timedelta(hours=hour), level) for hour, level in enumerate(levels)]


def test_no_levels_no_plan() -> None:
    assert planned_levels([], [], []) == []


def test_the_plan_charges_less_than_the_car_did() -> None:
    # The car charged 40 → 90 from 19:00 to 21:00. The plan would have charged 40 → 70 in the same time.
    levels = _hourly(40, 40, 65, 90, 90)
    actual = [_session(T0 + timedelta(hours=1), 2, 40, 90)]
    shadow = [_charge(T0 + timedelta(hours=1), 2, 40, 70)]

    assert [level for _, level in planned_levels(levels, shadow, actual)] == [40, 40, 55, 70, 70]


def test_away_sessions_stay_in_the_plan_and_levels_stay_in_range() -> None:
    levels = _hourly(95, 98)
    away = [_session(T0, 1, 95, 98, location="Supercharger")]
    shadow = [_charge(T0, 1, 95, 100)]

    assert [level for _, level in planned_levels(levels, shadow, away)] == [95, 100]


def test_a_day_is_short_when_a_trip_would_have_dropped_below_the_floor() -> None:
    levels = _hourly(40, 40, 65, 90, 90)
    actual = [_session(T0 + timedelta(hours=1), 2, 40, 90)]
    shadow = [_charge(T0 + timedelta(hours=1), 2, 40, 70)]
    # Leaves at 22:00 on the plan's 70% and uses 45%: 25% is below the 30% floor. The car had 90%.
    trips = [
        Trip(left_at=T0 + timedelta(hours=4), returned_at=T0 + timedelta(hours=5), used_percent=45, km=None),
        # Before the first logged level: the plan's first level stands in.
        Trip(left_at=T0 - timedelta(hours=1), returned_at=T0, used_percent=5, km=None),
        # On a day with no logged level: not counted.
        Trip(left_at=T0 - timedelta(days=3), returned_at=T0, used_percent=90, km=None),
    ]

    report = readiness(levels, shadow, actual, trips, reserve_floor=30, band_high=80, tz=UTC)

    assert report == Readiness(days=1, ready_days=0, hours_above=2, planned_hours_above=0)
    assert report.less_time_above == 100


def test_with_no_time_above_the_band_there_is_no_share() -> None:
    report = readiness(_hourly(50, 50), [], [], [], reserve_floor=30, band_high=80, tz=UTC)

    assert report == Readiness(days=1, ready_days=1, hours_above=0, planned_hours_above=0)
    assert report.less_time_above is None


def test_the_summary_waits_for_four_weeks() -> None:
    report = Readiness(days=10, ready_days=10, hours_above=0, planned_hours_above=0)

    assert summary("Tessi", 10, 28, report, 60) == "Only 10 of 28 days are learned, so departures are still guesses."


def test_the_summary_after_four_weeks() -> None:
    ready = "Tessi is ready for Active mode: 28 days learned. Its plans would have kept you ready on 27 of 28 days"

    assert summary("Tessi", 28, 28, Readiness(days=28, ready_days=27, hours_above=0, planned_hours_above=0), 60) == (
        f"{ready}."
    )
    less = Readiness(days=28, ready_days=27, hours_above=200, planned_hours_above=50)
    assert summary("Tessi", 28, 28, less, 60) == f"{ready} and spent 75% less time above 60%."
    more = Readiness(days=28, ready_days=27, hours_above=20, planned_hours_above=30)
    assert summary("Tessi", 28, 28, more, 60) == f"{ready} and spent 50% more time above 60%."
