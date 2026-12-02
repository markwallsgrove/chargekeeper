from collections.abc import Iterator
from datetime import date, datetime, time, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, UnitOfLength
from homeassistant.core import HomeAssistant, State
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.chargekeeper.const import Role
from custom_components.chargekeeper.recorder import reading

from .conftest import TESSI_ENTITIES, Tesla
from .replay import poll, replay
from .test_llm import _call

LONDON = ZoneInfo("Europe/London")
LEVEL = TESSI_ENTITIES[Role.LEVEL]
LOCATION = TESSI_ENTITIES[Role.LOCATION]
ODOMETER = TESSI_ENTITIES[Role.ODOMETER]

# Four complete weeks, Wednesday 4 Nov to Tuesday 1 Dec, after a day and a half that is not in the window.
SET_UP = datetime(2026, 11, 2, 0, 30, tzinfo=LONDON)
FIRST_DAY = date(2026, 11, 2)
DAYS = 30
NOW = datetime(2026, 12, 2, 6, 0, tzinfo=LONDON)

Row = tuple[datetime, str, str]


class Car:
    """A made-up car whose level and odometer the rows follow."""

    def __init__(self) -> None:
        self.level = 80
        self.km = 10_000.0

    def at(self, day: date, hour: int, minute: int = 0) -> datetime:
        return datetime.combine(day, time(hour, minute), LONDON)

    def trip(self, day: date, leave: time, used: int, km: float, back: time) -> Iterator[Row]:
        """Leave, use most of the energy on the way, and come back."""
        yield self.at(day, leave.hour, leave.minute), LOCATION, "not_home"
        self.level -= 1
        yield self.at(day, leave.hour, leave.minute), LEVEL, str(self.level)
        self.level -= used - 1 - used // 2
        self.km += km / 2
        out = self.at(day, leave.hour, leave.minute) + timedelta(minutes=30)
        yield out, LEVEL, str(self.level)
        yield out, ODOMETER, str(self.km)
        self.level -= used // 2
        self.km += km / 2
        yield self.at(day, back.hour, back.minute), LOCATION, "home"
        yield self.at(day, back.hour, back.minute), LEVEL, str(self.level)
        yield self.at(day, back.hour, back.minute), ODOMETER, str(self.km)

    def standby(self, day: date) -> Iterator[Row]:
        """A percent lost overnight while parked."""
        self.level -= 1
        yield self.at(day, 3), LEVEL, str(self.level)

    def charge(self, day: date) -> Iterator[Row]:
        """Back to 80% every night. Charging is not use."""
        if self.level != 80:
            self.level = 80
            yield self.at(day, 22), LEVEL, "80"

    def start(self) -> Iterator[Row]:
        yield SET_UP, LOCATION, "home"
        yield SET_UP, LEVEL, "80"
        yield SET_UP, ODOMETER, str(self.km)


def commuter() -> Iterator[Row]:
    """Weekdays: leaves between 07:40 and 07:50, 42 km, 12%. Saturdays: 70 km and 20%, any time. Sundays parked."""
    car = Car()
    yield from car.start()
    saturdays = iter([time(9), time(11, 30), time(14), time(10, 15), time(9, 45)])
    for offset in range(DAYS):
        day = FIRST_DAY + timedelta(days=offset)
        week = offset // 7
        if day.weekday() < 5:
            yield from car.trip(day, time(7, (40, 50, 44, 46)[week % 4]), 12, 42, time(17, 45))
        elif day.weekday() == 5:
            yield from car.trip(day, next(saturdays), 20, 70, time(18))
        else:
            yield from car.standby(day)
        yield from car.charge(day)


def works_from_home() -> Iterator[Row]:
    """Parked most days. Shops on Tuesdays and most Thursdays at any time, 15 km and 4%; one long Saturday trip."""
    car = Car()
    yield from car.start()
    tuesdays = iter([time(12, 30), time(15), time(10), time(17, 30), time(11)])
    thursdays = iter([time(9), time(13), None, time(18), time(14)])
    for offset in range(DAYS):
        day = FIRST_DAY + timedelta(days=offset)
        yield from car.standby(day)
        if day.weekday() == 1:
            yield from car.trip(day, next(tuesdays), 4, 15, time(19))
        elif day.weekday() == 3 and (leave := next(thursdays)) is not None:
            yield from car.trip(day, leave, 4, 15, time(20))
        elif day == date(2026, 11, 14):
            yield from car.trip(day, time(8), 40, 150, time(19))
        yield from car.charge(day)


@pytest.fixture
async def tessi(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tesla: Tesla, config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Tessi, set up in London before the made-up weeks begin."""
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(SET_UP - timedelta(minutes=5))
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _usage_at(hass: HomeAssistant, freezer: FrozenDateTimeFactory, now: datetime) -> dict[str, Any]:
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done()
    error, data = await _call(hass, "get_usage", {"car": "Tessi"})
    assert not error
    return cast(dict[str, Any], data)


def _state(hass: HomeAssistant, entity_id: str) -> State:
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def test_a_commuters_four_weeks(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    await replay(hass, freezer, commuter())

    usage = await _usage_at(hass, freezer, NOW)

    weekday = {"usual": "07:45", "days": 4, "departed_on": 4, "spread_minutes": 4.0, "regular": True}
    assert usage == {
        "car": "Tessi",
        "days_learned": 28,
        "window_days": 28,
        "pattern": "commuter",
        "daily_use_p90_percent": 20.0,
        "daily_use_p90_kwh": 10.5,
        "kwh_per_km": 0.15,
        "next_departure": "2026-12-02T07:45:00+00:00",
        "away_since": None,
        "departures": {
            "monday": weekday,
            "tuesday": weekday,
            "wednesday": weekday,
            "thursday": weekday,
            "friday": weekday,
            "saturday": {"usual": "10:52", "departed_on": 4, "days": 4, "spread_minutes": 131.0, "regular": False},
            "sunday": {"usual": None, "departed_on": 0, "days": 4, "spread_minutes": None, "regular": False},
        },
    }
    assert _state(hass, "sensor.tessi_usage_pattern").state == "commuter"
    assert _state(hass, "sensor.tessi_usage_pattern").attributes["monday"] == "07:45"
    assert _state(hass, "sensor.tessi_usage_pattern").attributes["saturday"] is None
    assert _state(hass, "sensor.tessi_next_departure").state == "2026-12-02T07:45:00+00:00"
    assert _state(hass, "sensor.tessi_days_learned").state == "28"
    assert float(_state(hass, "sensor.tessi_daily_use_p90").state) == 20
    assert _state(hass, "sensor.tessi_daily_use_p90").attributes["energy_kwh"] == 10.5
    assert float(_state(hass, "sensor.tessi_energy_per_distance").state) == pytest.approx(15)


async def test_an_owner_who_works_from_home(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    await replay(hass, freezer, works_from_home())

    usage = await _usage_at(hass, freezer, NOW)

    assert usage["pattern"] == "irregular"
    assert usage["days_learned"] == 28
    # The long trip is one day in 28, so it does not move the p90 day: long trips come from the calendar.
    assert usage["daily_use_p90_percent"] == 5
    assert usage["kwh_per_km"] == 0.14
    assert usage["next_departure"] is None
    assert usage["departures"]["tuesday"]["regular"] is False
    assert usage["departures"]["thursday"] | {"usual": None} == {
        "usual": None,
        "departed_on": 3,
        "days": 4,
        "spread_minutes": 270.0,
        "regular": False,
    }
    assert _state(hass, "sensor.tessi_usage_pattern").state == "irregular"
    assert _state(hass, "sensor.tessi_next_departure").state == "unknown"


async def test_learning_until_three_weeks_are_complete(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    assert _state(hass, "sensor.tessi_days_learned").state == "0"
    assert _state(hass, "sensor.tessi_daily_use_p90").state == "unknown"
    assert _state(hass, "sensor.tessi_energy_per_distance").state == "unknown"

    await replay(hass, freezer, commuter())

    three_weeks = SET_UP.replace(hour=12) + timedelta(days=22)
    assert (await _usage_at(hass, freezer, three_weeks - timedelta(days=1)))["pattern"] == "learning"
    assert (await _usage_at(hass, freezer, three_weeks))["days_learned"] == 21
    assert (await _usage_at(hass, freezer, three_weeks))["pattern"] == "commuter"


async def test_the_sensors_move_on_with_the_clock(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    await replay(hass, freezer, commuter())
    await _usage_at(hass, freezer, NOW)

    await _usage_at(hass, freezer, NOW.replace(hour=9))

    assert _state(hass, "sensor.tessi_next_departure").state == "2026-12-03T07:45:00+00:00"


async def test_a_trip_in_progress_and_its_csv(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    await replay(hass, freezer, commuter())
    await poll(hass, freezer, {LOCATION: "not_home"})

    usage = await _usage_at(hass, freezer, datetime(2026, 12, 2, 8, tzinfo=LONDON))
    assert usage["away_since"] is not None

    error, data = await _call(hass, "export_csv", {"car": "#tessi", "records": "trips"})
    assert not error
    assert data["filename"] == "tessi-trips.csv"
    lines = data["csv"].splitlines()
    assert lines[0] == "left_at,returned_at,used_percent,used_kwh,km"
    assert lines[-1] == "2026-12-01T07:40:00+00:00,2026-12-01T17:45:00+00:00,12.0,6.3,42.0"


@pytest.mark.parametrize(
    ("role", "state", "unit", "expected"),
    [
        (Role.ODOMETER, "100", UnitOfLength.MILES, "160.9344"),
        (Role.ODOMETER, "100", None, "100.0"),
        (Role.ODOMETER, "100", "furlongs", None),
        (Role.ODOMETER, "on", UnitOfLength.KILOMETERS, None),
        (Role.LEVEL, "53", "%", "53"),
        (Role.LOCATION, "home", None, "home"),
        (Role.LOCATION, "unavailable", None, None),
    ],
)
def test_readings(role: Role, state: str, unit: str | None, expected: str | None) -> None:
    attributes = {} if unit is None else {ATTR_UNIT_OF_MEASUREMENT: unit}

    assert reading(role, State("sensor.any", state, attributes)) == expected


async def test_an_odometer_poll_leaves_the_sessions_alone(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    sessions = tessi.runtime_data.history

    await poll(hass, freezer, {ODOMETER: "10042"})

    assert tessi.runtime_data.history is sessions
    assert tessi.runtime_data.usage.values[Role.ODOMETER] == "10042.0"
