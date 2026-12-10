from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
import math

from custom_components.chargekeeper.active import (
    COMMAND_BUDGET,
    SOLAR_KEEPS,
    Budget,
    Command,
    Reading,
    Solar,
    commands,
    spent,
)
from custom_components.chargekeeper.const import Role
from custom_components.chargekeeper.planner import Charge
from custom_components.chargekeeper.solar import (
    CURRENT_GAP,
    LOW_PAUSE,
    VOLTS,
    Follow,
    Rules,
    Sun,
    Want,
    chargeable,
    clear_sky,
    follow,
    from_production,
    from_weather,
    sample,
)

NOW = datetime(2026, 6, 3, 12, tzinfo=UTC)
TODAY = NOW.date()
RULES = Rules(start_w=1400, start_after=timedelta(minutes=10), import_w=300)
# Plugged in at home on the Zaptec charger, which is off: its current is a charger setting, not a car command.
READING = Reading(
    now=NOW,
    today=TODAY,
    level=60,
    plugged_in=True,
    home=True,
    online=False,
    limit=80,
    with_charger=True,
    charger_on=False,
    car_switch_on=True,
    current=16,
    max_current=32,
)


def _solar(charging: bool, amps: int | None, level: float = 80) -> Solar:
    return Solar(level=level, want=Want(charging=charging, amps=amps, follow=Follow()))


def test_a_sun_hour_round_trips_and_ends_an_hour_later() -> None:
    sun = Sun(start=NOW, kwh=1.5)

    assert Sun.from_json(sun.to_json()) == sun
    assert sun.end == NOW + timedelta(hours=1)


def test_an_hour_is_chargeable_from_the_lowest_current_less_the_import_allowed() -> None:
    assert chargeable(Sun(start=NOW, kwh=1.08), 300)
    assert not chargeable(Sun(start=NOW, kwh=1.0), 300)
    assert not chargeable(Sun(start=NOW, kwh=1.08), 0)


def test_production_from_each_face_adds_up_less_the_house() -> None:
    sse = {"2026-06-03T11:00:00+00:00": 2000.0, "2026-06-03T12:00:00+00:00": 2400.0, "2026-06-03T21:00:00+00:00": 0}
    wsw = {"2026-06-03T11:00:00+00:00": 400.0, "2026-06-03T12:30:00+00:00": 600.0, "2026-06-03T13:00:00+00:00": 100}

    assert from_production([sse, wsw]) == (
        Sun(start=NOW - timedelta(hours=1), kwh=2.0),
        Sun(start=NOW, kwh=2.6),
        Sun(start=NOW + timedelta(hours=1), kwh=0.0),
    )


def test_the_weather_scales_the_clear_sky_seen_by_cloud_cover() -> None:
    clear = clear_sky([(NOW, 2.0), (NOW + timedelta(days=1), 3.0), (NOW + timedelta(hours=1), 1.0)])

    assert clear == {12: 3.0, 13: 1.0}
    found = from_weather(clear, [(NOW, 0.0), (NOW + timedelta(hours=1), 100.0), (NOW + timedelta(hours=5), 0.0)])
    assert found == (Sun(start=NOW, kwh=3.0), Sun(start=NOW + timedelta(hours=1), kwh=0.25))


def test_samples_keep_the_most_each_hour_for_four_weeks() -> None:
    old = (NOW - timedelta(days=28), 5.0)
    hour = NOW.replace(minute=0)

    kept = sample((old, (hour, 2.0)), NOW + timedelta(minutes=20), 1.5)
    assert kept == ((hour, 2.0),)
    assert sample(kept, NOW + timedelta(minutes=40), 2.5) == ((hour, 2.5),)
    assert sample(kept, NOW + timedelta(hours=1), 1.0) == ((hour, 2.0), (hour + timedelta(hours=1), 1.0))


def test_follow_round_trips() -> None:
    for remembered in (Follow(), Follow(above_since=NOW, low_since=NOW)):
        assert Follow.from_json(remembered.to_json()) == remembered


def test_charging_starts_once_the_surplus_stays_high_long_enough() -> None:
    first = follow(NOW, 2000, None, max_amps=32, rules=RULES, remembered=Follow())
    assert first == Want(charging=False, amps=None, follow=Follow(above_since=NOW))

    later = NOW + timedelta(minutes=10)
    started = follow(later, 2000, None, max_amps=32, rules=RULES, remembered=first.follow)
    assert started == Want(charging=True, amps=8, follow=Follow(above_since=NOW))

    dipped = follow(later, 1000, None, max_amps=32, rules=RULES, remembered=first.follow)
    assert dipped == Want(charging=False, amps=None, follow=Follow())


def test_the_current_follows_the_surplus_in_whole_amps_within_its_limits() -> None:
    # Charging at 8 A with 500 W still exported: about 10.2 A is spare.
    assert follow(NOW, 500, 8, max_amps=32, rules=RULES, remembered=Follow()).amps == 10
    # Under an amp from the exact current: no change, so a wobbling surplus changes nothing.
    assert follow(NOW, 200, 8, max_amps=32, rules=RULES, remembered=Follow()).amps is None
    assert follow(NOW, 9000, 8, max_amps=16, rules=RULES, remembered=Follow()).amps == 16
    # Short of the lowest current but within the import allowed: it charges on at 6 A.
    assert follow(NOW, -300, 8, max_amps=32, rules=RULES, remembered=Follow()) == Want(
        charging=True, amps=6, follow=Follow()
    )


def test_charging_pauses_once_the_surplus_stays_too_low() -> None:
    low = follow(NOW, -1000, 6, max_amps=32, rules=RULES, remembered=Follow())
    assert low == Want(charging=True, amps=None, follow=Follow(low_since=NOW))

    paused = follow(NOW + LOW_PAUSE, -1000, 6, max_amps=32, rules=RULES, remembered=low.follow)
    assert paused == Want(charging=False, amps=None, follow=Follow(low_since=NOW))


def test_spare_solar_starts_the_charger_at_the_current_it_wants() -> None:
    assert commands(READING, [], None, 80, Budget(), solar=_solar(charging=True, amps=8)) == [
        Command(Role.CHARGER_SWITCH, True),
        Command(Role.CURRENT_CONTROL, 8),
    ]


def test_spare_solar_stops_at_its_level() -> None:
    reading = replace(READING, level=80, charger_on=True)

    assert commands(reading, [], None, 80, Budget(), solar=_solar(charging=True, amps=8)) == [
        Command(Role.CHARGER_SWITCH, False)
    ]


def test_a_grid_charge_runs_at_the_full_current() -> None:
    grid = Charge(
        start=NOW - timedelta(hours=1),
        end=NOW + timedelta(hours=1),
        level_from=50,
        level_to=70,
        need_level=70,
        energy_kwh=10,
        cost=None,
        label="Need",
        need="need",
        short=False,
    )
    reading = replace(READING, charger_on=True, limit=70)

    assert commands(reading, [grid], None, 80, Budget(), solar=_solar(charging=False, amps=None)) == [
        Command(Role.CURRENT_CONTROL, 32)
    ]
    # A solar charge is spare solar's to follow, not a grid charge.
    sunlit = replace(grid, solar=True)
    assert commands(reading, [sunlit], None, 80, Budget(), solar=_solar(charging=True, amps=10, level=70)) == [
        Command(Role.CURRENT_CONTROL, 10)
    ]


def test_the_current_rests_15_minutes_between_changes() -> None:
    reading = replace(READING, charger_on=True)
    budget = Budget(current_at=NOW - CURRENT_GAP + timedelta(minutes=1))

    assert commands(reading, [], None, 80, budget, solar=_solar(charging=True, amps=10)) == []
    rested = replace(budget, current_at=NOW - CURRENT_GAP)
    assert commands(reading, [], None, 80, rested, solar=_solar(charging=True, amps=10)) == [
        Command(Role.CURRENT_CONTROL, 10)
    ]


def test_the_cars_own_current_needs_it_online_and_leaves_the_plan_its_commands() -> None:
    reading = replace(READING, charger_on=True, current_on_car=True)
    want = _solar(charging=True, amps=10)

    assert commands(reading, [], None, 80, Budget(), solar=want) == []
    online = replace(reading, online=True)
    assert commands(online, [], None, 80, Budget(), solar=want) == [Command(Role.CURRENT_CONTROL, 10)]
    assert spent(Budget(), [Command(Role.CURRENT_CONTROL, 10)], online) == Budget(day=TODAY, commands=1, current_at=NOW)
    nearly = Budget(day=TODAY, commands=COMMAND_BUDGET - SOLAR_KEEPS)
    # Without solar, the charger stops at the band; the plan keeps its commands.
    assert commands(online, [], None, 80, nearly, solar=want) == [Command(Role.CHARGER_SWITCH, False)]


def test_an_unknown_current_gets_no_change() -> None:
    reading = replace(READING, charger_on=True, current=None)

    assert commands(reading, [], None, 80, Budget(), solar=_solar(charging=True, amps=10)) == []


def _sun_w(at: datetime) -> float:
    """A summer day: sun from 05:00 to 21:00, peaking at 3.5 kW at 13:00, with a cloud from 14:00 to 14:40."""
    hours = at.hour + at.minute / 60
    if not 5 <= hours <= 21:
        return 0.0
    sun = 3500 * math.sin(math.pi * (hours - 5) / 16)
    return sun * 0.2 if 14 <= hours < 14 + 40 / 60 else sun


def test_a_day_of_export_moves_the_current_no_more_than_every_15_minutes() -> None:
    house_w = 400.0
    reading = replace(READING, now=NOW.replace(hour=4), level=50.0, current=16)
    budget, remembered = Budget(), Follow()
    changes: list[datetime] = []
    switches: list[tuple[datetime, bool]] = []
    while reading.now.hour < 23:
        draw = (reading.current or 0) * VOLTS if reading.charger_on else 0.0
        export = _sun_w(reading.now) - house_w - draw
        want = follow(
            reading.now,
            export,
            reading.current if reading.charger_on else None,
            max_amps=32,
            rules=RULES,
            remembered=remembered,
        )
        remembered = want.follow
        sent = commands(reading, [], None, 80, budget, solar=Solar(level=80, want=want))
        budget = spent(budget, sent, reading)
        for command in sent:
            if command.role is Role.CURRENT_CONTROL:
                changes.append(reading.now)
                reading = replace(reading, current=float(command.value))
            else:
                switches.append((reading.now, bool(command.value)))
                reading = replace(reading, charger_on=bool(command.value))
        reading = replace(reading, now=reading.now + timedelta(minutes=5))

    assert len(changes) >= 4
    assert all(later - earlier >= CURRENT_GAP for earlier, later in pairwise(changes))
    # It starts once the morning sun clears the house and the start rule, pauses under the cloud, and stops at dusk.
    assert [on for _, on in switches] == [True, False, True, False]
    assert switches[0][0].hour in range(6, 9)
    assert switches[-1][0].hour in range(17, 21)
    assert budget.commands == 0
