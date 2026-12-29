from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.chargekeeper.chemistry import Chemistry
from custom_components.chargekeeper.planner import (
    DEFAULTS,
    Charge,
    Need,
    PlanError,
    Reason,
    Situation,
    compare,
    explain,
    last_full,
    margin,
    plan,
    running,
    settings,
    shadow,
)
from custom_components.chargekeeper.sessions import ChargeSession
from custom_components.chargekeeper.solar import Sun
from custom_components.chargekeeper.tariff import Slot
from custom_components.chargekeeper.usage import Pattern, Profile, Weekday

LONDON = ZoneInfo("Europe/London")
CAPACITY = 52.5
# Sunday 1 November 2026, 20:00.
NOW = datetime(2026, 11, 1, 20, tzinfo=LONDON)
COMMUTE = Weekday(days=4, departures=4, usual=time(7, 30), spread_minutes=10)
HOME_DAY = Weekday(days=4, departures=0, usual=None, spread_minutes=None)
NO_SOLAR = DEFAULTS[Chemistry.NMC_NCA]


def _profile(weekdays: Sequence[Weekday], use: Mapping[int, float], pattern: Pattern) -> Profile:
    """Four weeks that used the same on each weekday."""
    first = NOW.date() - timedelta(days=28)
    days = [first + timedelta(days=offset) for offset in range(28)]
    return Profile(
        days_learned=28,
        daily_use={day: use.get(day.weekday(), 0.0) for day in days},
        daily_use_p90_percent=None,
        daily_use_p90_kwh=None,
        kwh_per_km=None,
        season_kwh_per_km={},
        weekdays=tuple(weekdays),
        pattern=pattern,
        next_departure=None,
    )


COMMUTER = _profile([COMMUTE] * 5 + [HOME_DAY] * 2, dict.fromkeys(range(5), 10.0), Pattern.COMMUTER)
IRREGULAR = _profile([HOME_DAY] * 7, {2: 30.0, 5: 30.0}, Pattern.IRREGULAR)


def _situation(**changes: object) -> Situation:
    base = Situation(
        now=NOW,
        tz=LONDON,
        level=40,
        capacity_kwh=CAPACITY,
        power_kw=7,
        efficiency=1,
        settings=NO_SOLAR,
        profile=COMMUTER,
        last_full=None,
        slots=None,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=LONDON)


def test_each_chemistry_has_the_researched_defaults() -> None:
    lfp = settings(Chemistry.LFP, {})
    nmc = settings(Chemistry.NMC_NCA, {})

    assert (lfp.reserve_floor, lfp.band_low, lfp.band_high, lfp.calibration) == (20, 30, 60, True)
    assert (nmc.reserve_floor, nmc.band_low, nmc.band_high, nmc.calibration) == (20, 30, 55, False)
    assert lfp.readiness_percentile == nmc.readiness_percentile == 90
    assert lfp.ready_before == nmc.ready_before == timedelta(hours=1)


def test_an_override_keeps_the_other_defaults() -> None:
    chosen = settings(Chemistry.LFP, {"band_high": 70, "ready_before_minutes": 30})

    assert chosen.band_high == 70
    assert chosen.ready_before == timedelta(minutes=30)
    assert chosen.band_low == 30
    assert settings(Chemistry.LFP, chosen.to_json()) == chosen


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"reserve_floor": 40}, "reserve floor"),
        ({"band_low": 60}, "band low"),
        ({"band_high": 101}, "band high"),
        ({"readiness_percentile": 80}, "p80"),
        ({"ready_before_minutes": 300}, "Ready before"),
        ({"solar_start_w": 99000}, "Solar starts above"),
        ({"solar_start_minutes": -1}, "Solar starts after"),
        ({"solar_import_w": 5000}, "import allowed"),
        ({"solar_margin": -5}, "solar margin"),
    ],
)
def test_settings_that_cannot_hold_are_refused(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(PlanError, match=message):
        settings(Chemistry.LFP, overrides)


def test_the_margin_is_the_chosen_day_of_use() -> None:
    days = {date(2026, 10, day): float(day) for day in range(1, 21)}

    assert margin({}, 90) == 0
    assert margin({date(2026, 10, 1): 12.0}, 90) == 12
    assert margin(days, 90) == pytest.approx(18.1)
    assert margin(days, 75) < margin(days, 95)


def test_a_commuter_charges_as_late_as_possible_to_be_ready_an_hour_before_leaving() -> None:
    result = plan(_situation())

    # A p90 day is 10%, so the ready floor is the band's 30%. Monday's and Tuesday's commutes take 40% to 20%.
    assert result.ready_level == 30
    first = result.charges[0]
    assert first.label == "Leaves Wednesday 07:30"
    assert (first.start, first.end) == (_at(4, 5, 45), _at(4, 6, 30))
    assert first.level_from == pytest.approx(20)
    assert first.level_to == pytest.approx(30)
    assert first.energy_kwh == pytest.approx(5.25)
    assert first.cost is None
    assert not first.short
    # Every weekday after that needs the 10% back, and Saturday morning needs Friday's commute back.
    assert [charge.label for charge in result.charges] == [
        "Leaves Wednesday 07:30",
        "Leaves Thursday 07:30",
        "Leaves Friday 07:30",
        "Ready Saturday morning",
    ]
    assert all(level >= 20 for _, level in result.forecast)


def test_a_skipped_departure_needs_no_charge_and_no_morning() -> None:
    result = plan(_situation(skipped=frozenset({"departure-2026-11-04"})))

    # The Owner is not driving on Wednesday: Thursday's charge now brings back Tuesday's use too.
    assert result.charges[0].label == "Leaves Thursday 07:30"
    assert result.charges[0].need == "departure-2026-11-05"
    assert "Ready Wednesday morning" not in {need.label for need in result.needs}


def test_each_need_has_a_key_that_lasts_across_replans() -> None:
    first = plan(_situation(profile=IRREGULAR, level=35))
    later = plan(_situation(profile=IRREGULAR, level=35, now=_at(2, 3)))

    assert first.needs[1].key == later.needs[1].key == "morning-2026-11-03"


def test_a_departure_within_the_hour_must_be_ready_now() -> None:
    result = plan(_situation(now=_at(2, 7), level=10))

    assert result.needs[0].ready_by == _at(2, 7)
    # No time is left before Monday's departure, so the first charge is for Tuesday.
    assert result.charges[0].label == "Leaves Tuesday 07:30"


def test_an_irregular_car_stays_at_the_floor_every_morning() -> None:
    result = plan(_situation(profile=IRREGULAR, level=35))

    # Wednesdays and Saturdays use 30%: a p90 day of 30% plus the 20% reserve.
    assert result.ready_level == 50
    assert {need.reason for need in result.needs} == {Reason.MORNING}
    assert result.needs[0].ready_by == _at(2, 7)
    first = result.charges[0]
    assert first.label == "Ready Monday morning"
    assert first.end == _at(2, 7)
    assert first.level_to == pytest.approx(50)
    # Wednesday's midday use takes the car to 20%, so Thursday morning needs 30% back after it.
    thursday = next(charge for charge in result.charges if charge.label == "Ready Thursday morning")
    assert thursday.level_from == pytest.approx(20)
    assert thursday.start >= _at(4, 12)


def test_a_floor_above_the_band_wins() -> None:
    heavy = _profile([HOME_DAY] * 7, dict.fromkeys(range(7), 50.0), Pattern.IRREGULAR)

    result = plan(_situation(profile=heavy))

    assert result.ready_level == 70
    assert "readiness wins" in explain(result)[0].text


def test_the_floor_never_passes_full() -> None:
    heavy = _profile([HOME_DAY] * 7, dict.fromkeys(range(7), 95.0), Pattern.IRREGULAR)

    assert plan(_situation(profile=heavy)).ready_level == 100


def test_lfp_calibrates_to_full_just_before_the_first_departure_once_due() -> None:
    lfp = DEFAULTS[Chemistry.LFP]

    result = plan(_situation(settings=lfp, last_full=_at(1, 12) - timedelta(days=4)))

    # Last full at noon on Wednesday 28 October, so due at noon a week later: Thursday's departure is the next need.
    assert result.calibration_due == _at(4, 12)
    calibration = next(charge for charge in result.charges if charge.label == "Weekly calibration charge")
    assert calibration.end == _at(5, 6, 30)
    assert calibration.need == "calibration-2026-11-05"
    assert calibration.level_to == pytest.approx(100)
    assert "Weekly calibration to 100% finishes Thu 06:30" in explain(result)[1].text


def test_a_skipped_calibration_needs_no_charge() -> None:
    lfp = DEFAULTS[Chemistry.LFP]

    result = plan(
        _situation(
            settings=lfp, last_full=_at(1, 12) - timedelta(days=4), skipped=frozenset({"calibration-2026-11-05"})
        )
    )

    assert "Weekly calibration charge" not in {charge.label for charge in result.charges}


def test_lfp_never_calibrated_is_due_now() -> None:
    result = plan(_situation(settings=DEFAULTS[Chemistry.LFP]))

    assert result.calibration_due == NOW
    assert result.charges[0].label == "Weekly calibration charge"
    assert result.charges[0].end == _at(2, 6, 30)


def test_a_calibration_due_after_the_week_waits() -> None:
    result = plan(_situation(settings=DEFAULTS[Chemistry.LFP], last_full=NOW + timedelta(days=1)))

    assert all(need.reason is not Reason.CALIBRATION for need in result.needs)
    assert "is due Mon 20:00" in explain(result)[1].text


def test_the_cheapest_block_wins_over_the_latest() -> None:
    slots = []
    start = NOW.astimezone(UTC)
    for hour in range(24 * 9):
        at = start + timedelta(hours=hour)
        cheap = 1 <= at.astimezone(LONDON).hour < 5
        slots.append(Slot(start=at, end=at + timedelta(hours=1), price=0.07 if cheap else 0.30))

    result = plan(_situation(slots=slots))

    first = result.charges[0]
    assert first.end == _at(4, 5)
    assert first.cost == pytest.approx(5.25 * 0.07)
    assert result.flat is False
    assert "cheapest block" in explain(result)[3].text
    assert "costs 0.37" in explain(result)[4].text


def test_a_flat_tariff_charges_late() -> None:
    slots = [Slot(start=NOW.astimezone(UTC), end=(NOW + timedelta(days=9)).astimezone(UTC), price=0.25)]

    result = plan(_situation(slots=slots))

    assert result.flat is True
    assert result.charges[0].end == _at(4, 6, 30)
    assert "Flat tariff" in explain(result)[3].text


def test_a_need_without_enough_time_falls_short() -> None:
    result = plan(_situation(now=_at(2, 5), level=0, settings=DEFAULTS[Chemistry.LFP]))

    first = result.charges[0]
    assert first.short
    assert (first.start, first.end) == (_at(2, 5), _at(2, 6, 30))
    assert first.energy_kwh == pytest.approx(10.5)
    assert "falls short" in explain(result)[4].text


def test_a_need_short_by_float_noise_is_met() -> None:
    idle = _profile([HOME_DAY] * 7, {}, Pattern.IRREGULAR)
    noise = _event(_at(2, 8), 70 + 1e-9, "Noise")

    result = plan(_situation(profile=idle, level=70, events=[noise]))

    assert result.charges == ()


def test_a_full_car_with_no_use_needs_no_charge() -> None:
    idle = _profile([HOME_DAY] * 7, {}, Pattern.IRREGULAR)

    result = plan(_situation(profile=idle, level=80))

    assert result.charges == ()
    assert result.forecast == ((NOW, 80),)
    assert "No charge this week" in explain(result)[4].text
    assert "No calibration charge" in explain(result)[1].text
    assert "No tariff" in explain(result)[3].text


def test_a_learning_car_says_so() -> None:
    learning = replace(_profile([HOME_DAY] * 7, {}, Pattern.LEARNING), days_learned=5)

    steps = explain(plan(_situation(profile=learning)))

    assert [step.title for step in steps] == ["Hard limits", "Need", "Sun first", "Rest from grid", "Charges"]
    assert "Still learning: 5 of 21 days" in steps[0].text
    assert "No regular departure" in steps[1].text


def test_charges_across_the_clock_change_take_the_real_time() -> None:
    # The clocks went back at 02:00 on Sunday 25 October 2026.
    now = datetime(2026, 10, 25, 0, tzinfo=LONDON)
    idle = _profile([HOME_DAY] * 7, {}, Pattern.IRREGULAR)

    result = plan(_situation(now=now, profile=idle, level=0, power_kw=1))

    # 7 h of real time to 07:00, though the wall clock moves 7 h too, the first hour twice.
    first = result.charges[0]
    assert first.short
    assert first.energy_kwh == pytest.approx(8)


def _session(ended: datetime, level_after: float, kwh: float, location: str = "home") -> ChargeSession:
    return ChargeSession(
        started_at=ended - timedelta(hours=2),
        ended_at=ended,
        level_before=level_after - 10,
        level_after=level_after,
        energy_added_kwh=kwh,
        location=location,
        charger_type=None,
        wall_before_kwh=None,
    )


def test_the_last_full_charge_is_the_latest_session_that_ended_full() -> None:
    sessions = [_session(_at(1, 6), 100, 5), _session(_at(2, 6), 60, 5), _session(_at(3, 6), 99.5, 5, "away")]

    assert last_full(sessions) == _at(3, 6)
    assert last_full(sessions[1:2]) is None


def test_a_near_miss_counts_as_this_weeks_calibration() -> None:
    assert last_full([_session(_at(1, 6), 95, 5)]) == _at(1, 6)
    assert last_full([_session(_at(1, 6), 94, 5)]) is None


def test_a_calibration_charge_starts_early_by_the_buffer_and_still_ends_at_the_need() -> None:
    lfp = DEFAULTS[Chemistry.LFP]
    due = _at(1, 12) - timedelta(days=4)

    def calibration(buffer: timedelta) -> Charge:
        result = plan(_situation(settings=lfp, last_full=due, calibration_buffer=buffer))
        return next(charge for charge in result.charges if charge.label == "Weekly calibration charge")

    plain, early = calibration(timedelta()), calibration(timedelta(minutes=20))
    assert early.start == plain.start - timedelta(minutes=20)
    assert (early.end, early.level_to, early.energy_kwh) == (plain.end, plain.level_to, plain.energy_kwh)
    assert early.cost == plain.cost


def test_a_buffer_longer_than_the_time_left_starts_at_once_and_does_not_fall_short() -> None:
    lfp = DEFAULTS[Chemistry.LFP]
    due = _at(1, 12) - timedelta(days=4)

    def calibration(buffer: timedelta) -> Charge:
        result = plan(_situation(settings=lfp, last_full=due, calibration_buffer=buffer))
        return next(charge for charge in result.charges if charge.label == "Weekly calibration charge")

    plain, early = calibration(timedelta()), calibration(timedelta(days=30))
    assert early.start < plain.start
    assert (early.end, early.level_to, early.short) == (plain.end, plain.level_to, False)


def test_the_explanation_gives_the_calibration_buffer() -> None:
    lfp = DEFAULTS[Chemistry.LFP]
    due = _at(1, 12) - timedelta(days=4)

    result = plan(_situation(settings=lfp, last_full=due, calibration_buffer=timedelta(minutes=15)))

    assert result.calibration_buffer == timedelta(minutes=15)
    assert "It starts 15 min early, learned from past calibration charges." in explain(result)[1].text
    assert "min early" not in explain(plan(_situation(settings=lfp, last_full=due)))[1].text


def _charge(start: datetime, cost: float | None = 0.5) -> Charge:
    return Charge(
        start=start,
        end=start + timedelta(hours=1),
        level_from=30,
        level_to=40,
        need_level=40,
        energy_kwh=5,
        cost=cost,
        label="Leaves Monday 07:30",
        need="departure-2026-12-07",
        short=False,
    )


def test_started_shadow_charges_stay_as_planned() -> None:
    old = _charge(_at(1, 1))
    replaced = _charge(_at(2, 1))
    latest = plan(_situation())

    log = shadow([_charge(_at(1, 1) - timedelta(days=30)), old, replaced], latest)

    assert log == (old, *latest.charges)
    assert Charge.from_json(old.to_json()) == old
    # A charge logged before needs had keys.
    assert Charge.from_json({k: v for k, v in old.to_json().items() if k != "need"}).need == ""


def test_a_replan_never_logs_a_second_charge_for_a_need_whose_charge_started() -> None:
    slots = [Slot(start=NOW.astimezone(UTC), end=(NOW + timedelta(days=9)).astimezone(UTC), price=0.25)]
    first = plan(_situation(slots=slots)).charges[0]
    later = first.start + timedelta(minutes=10)

    # The car charged faster than planned, so the replan's charge for the same need starts later.
    replan = plan(_situation(now=later, level=first.level_from + 5, slots=slots))
    log = shadow(shadow((), plan(_situation(slots=slots))), replan)

    assert [charge.need for charge in log].count(first.need) == 1
    assert replan.charges[0].start > later


def test_a_charge_that_starts_as_it_is_planned_is_logged() -> None:
    latest = plan(_situation(now=_at(2, 5), level=0, settings=DEFAULTS[Chemistry.LFP]))

    assert latest.charges[0].start == latest.planned_at
    assert shadow((), latest)[0] == latest.charges[0]


def test_a_started_grid_charge_runs_on_from_now_rather_than_move_later() -> None:
    slots = [Slot(start=NOW.astimezone(UTC), end=(NOW + timedelta(days=9)).astimezone(UTC), price=0.25)]
    first = plan(_situation(slots=slots)).charges[0]
    later = first.start + timedelta(minutes=10)

    replan = plan(_situation(now=later, level=first.level_from + 5, slots=slots, running=frozenset({first.need})))

    charge = replan.charges[0]
    assert (charge.need, charge.start) == (first.need, later)
    assert charge.end == later + timedelta(hours=charge.energy_kwh / 7)
    assert not charge.short


def test_a_running_charge_without_the_time_left_runs_to_the_need_and_falls_short() -> None:
    first = plan(_situation(now=_at(2, 5), level=0, settings=DEFAULTS[Chemistry.LFP])).charges[0]

    replan = plan(
        _situation(now=_at(2, 5, 10), level=1, settings=DEFAULTS[Chemistry.LFP], running=frozenset({first.need}))
    )

    assert (replan.charges[0].start, replan.charges[0].end, replan.charges[0].short) == (_at(2, 5, 10), first.end, True)


def test_the_running_needs_are_the_started_grid_charges_not_yet_ended() -> None:
    started = _charge(_at(2, 1))
    ended = replace(_charge(_at(1, 1)), need="departure-2026-11-01")
    future = replace(_charge(_at(3, 1)), need="departure-2026-11-03")
    solar = replace(_charge(_at(2, 1)), need="cal-sunny", solar=True)
    unkeyed = replace(_charge(_at(2, 1)), need="")

    assert running([started, ended, future, solar, unkeyed], _at(2, 1, 30)) == frozenset({started.need})


def test_the_shadow_plan_is_compared_with_what_the_car_did() -> None:
    log = [_charge(_at(2, 1)), _charge(_at(2, 3)), _charge(_at(3, 1), cost=None), _charge(_at(9, 1))]
    sessions = [_session(_at(2, 7), 70, 8), _session(_at(2, 9), 90, 3, "away")]

    first, second = compare(log, sessions, _at(4, 0), LONDON)

    assert (first.day, first.planned_kwh, first.planned_cost, first.planned_level) == (date(2026, 11, 2), 10, 1, 40)
    assert (first.actual_kwh, first.actual_level) == (8, 70)
    assert (second.day, second.planned_cost, second.actual_kwh, second.actual_level) == (
        date(2026, 11, 3),
        None,
        0,
        None,
    )


def _event(ready_by: datetime, level: float, label: str = "Event") -> Need:
    return Need(ready_by=ready_by, level=level, reason=Reason.EVENT, label=label, key=f"cal-{label}")


def test_event_needs_in_the_week_join_the_plan() -> None:
    soon = _event(_at(4, 8), 70, "Oxford")
    later = _event(_at(9, 8), 70, "Too late")

    result = plan(_situation(events=[soon, later]))

    assert soon in result.needs
    assert later not in result.needs
    text = explain(result)[1].text
    assert "Event needs: Oxford 70% by Wed 08:00." in text
    assert "except for calibration and event needs" in explain(result)[0].text


def test_a_full_event_after_calibration_is_due_replaces_the_calibration_charge() -> None:
    lfp = settings(Chemistry.LFP, {})
    full = _event(_at(4, 8), 100, "Manchester")

    result = plan(_situation(settings=lfp, events=[full]))

    assert result.calibration_replaced_by == full
    assert not [need for need in result.needs if need.reason is Reason.CALIBRATION]
    assert "Manchester needs a full battery, so it replaces this week's calibration charge." in explain(result)[1].text


def test_a_full_event_before_calibration_is_due_does_not_replace_it() -> None:
    lfp = settings(Chemistry.LFP, {})
    full = _event(_at(3, 8), 100)

    result = plan(_situation(settings=lfp, events=[full], last_full=datetime(2026, 10, 30, 20, tzinfo=LONDON)))

    assert result.calibration_replaced_by is None
    assert [need for need in result.needs if need.reason is Reason.CALIBRATION]


BATH = _event(_at(7, 16), 55, "Bath")


def _sun(day: int, hours: range, kwh: float) -> tuple[Sun, ...]:
    return tuple(Sun(start=_at(day, hour), kwh=kwh) for hour in hours)


def test_an_event_waits_for_sun_that_beats_it_by_the_margin_with_a_grid_fallback() -> None:
    result = plan(_situation(events=[BATH], sun=_sun(7, range(8, 15), 4.0), export_price=0.15))

    sunlit = result.charges[-1]
    # The first five sunny hours give 20 kWh against 13.1 kWh: the 30% margin needs 17.1 kWh.
    assert (sunlit.start, sunlit.end, sunlit.solar, sunlit.surplus_kwh) == (_at(7, 8), _at(7, 13), True, 20.0)
    assert sunlit.cost == pytest.approx(13.125 * 0.15)
    (fallback,) = result.fallbacks
    assert (fallback.start, fallback.end, fallback.need, fallback.solar) == (
        _at(7, 14, 7) + timedelta(seconds=30),
        _at(7, 16),
        "cal-Bath",
        False,
    )
    text = explain(result)[2].text
    assert "Sat 08:00 to 13:00: forecast surplus gives 20.0 kWh against 13.1 kWh needed, a 52% margin" in text
    assert "Grid fallback Sat 14:07 to 16:00 stays booked" in text
    assert "from spare solar" in explain(result)[4].text
    assert plan(_situation(events=[BATH], sun=_sun(7, range(8, 15), 4.0))).charges[-1].cost is None


def test_a_running_grid_charge_does_not_wait_for_the_sun() -> None:
    result = plan(
        _situation(events=[BATH], sun=_sun(7, range(8, 15), 4.0), export_price=0.15, running=frozenset({"cal-Bath"}))
    )

    assert (result.charges[-1].need, result.charges[-1].solar, result.fallbacks) == ("cal-Bath", False, ())


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        # Six hours of 1.2 kWh is short of the margin.
        ({"sun": _sun(7, range(8, 15), 1.2)}, "margin"),
        # Enough sun, but it ends too late for a grid fallback before 16:00.
        ({"sun": _sun(7, range(9, 15), 3.0)}, "fallback"),
        # Too little to charge on at the lowest current.
        ({"sun": _sun(7, range(8, 15), 1.0)}, "margin"),
        # The car is out that day.
        ({"sun": _sun(4, range(8, 15), 7.0), "events": [_event(_at(4, 18), 55, "Bath")]}, "away"),
        # Short of the floor when the sun comes: the morning charge could not finish.
        (
            {"sun": _sun(7, range(8, 13), 7.0), "now": _at(7, 6, 55), "level": 10, "events": [_event(_at(7, 18), 55)]},
            "floor",
        ),
    ],
)
def test_the_grid_charges_unless_the_sun_beats_the_need_safely(changes: dict[str, object], why: str) -> None:
    result = plan(_situation(**{"events": [BATH], **changes}))

    assert not any(charge.solar for charge in result.charges), why
    assert result.fallbacks == ()
    assert explain(result)[2].text.startswith("No sun window beats a need by the 30% margin")


def test_the_sun_step_says_when_solar_is_off_or_has_no_forecast() -> None:
    off = replace(NO_SOLAR, solar=False)

    assert explain(plan(_situation(sun=_sun(7, range(8, 15), 4.0), settings=off)))[2].text == "Solar charging is off."
    assert explain(plan(_situation()))[2].text.startswith("No solar forecast, so the grid charges.")
