from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.chargekeeper.const import CONF_SETTINGS, Role
from custom_components.chargekeeper.sessions import POLL_SECONDS, ChargeSession, History

from .conftest import TESSI_ENTITIES
from .test_llm import _call

LONDON = ZoneInfo("Europe/London")
# Tuesday 1 December 2026, 20:00.
NOW = datetime(2026, 12, 1, 20, tzinfo=LONDON)
LEVEL = TESSI_ENTITIES[Role.LEVEL]
LIMIT = TESSI_ENTITIES[Role.CHARGE_LIMIT]


@pytest.fixture
async def london(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)


async def _plan(hass: HomeAssistant, name: str = "get_plan") -> dict[str, Any]:
    error, data = await _call(hass, name, {"car": "Tessi"})
    assert not error, data
    result: dict[str, Any] = data
    return result


def _session(ended: datetime, kwh: float, hours: float, level_after: float, wall_kwh: float | None) -> ChargeSession:
    return ChargeSession(
        started_at=ended - timedelta(hours=hours),
        ended_at=ended,
        level_before=level_after - 20,
        level_after=level_after,
        energy_added_kwh=kwh,
        location="home",
        charger_type=None,
        wall_before_kwh=None if wall_kwh is None else 1000.0,
        wall_after_kwh=None if wall_kwh is None else 1000.0 + wall_kwh,
    )


async def test_a_new_lfp_car_plans_a_calibration_charge_in_passive_mode(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    hass.states.async_set(LEVEL, "40")
    hass.states.async_set(LIMIT, "80")

    data = await _plan(hass)

    assert data["mode"] == "passive"
    assert data["charge_limit"] == "80"
    assert data["pattern"] == "learning"
    assert data["level"] == 40
    assert data["ready_level"] == 30
    assert data["calibration_due"] == "2026-12-01T20:00:00+00:00"
    # Never full before, so the first morning's need is a full charge, as late as 7 kW at 90% allows.
    (charge,) = data["charges"]
    assert charge == {
        "start": "2026-12-02T02:30:00+00:00",
        "end": "2026-12-02T07:00:00+00:00",
        "level_from": 40.0,
        "level_to": 100.0,
        "energy_kwh": 31.5,
        "cost": None,
        "for": "Weekly calibration charge",
        "need": "calibration-2026-12-02",
        "short": False,
        "solar": False,
    }
    assert data["forecast"][0] == {"at": "2026-12-01T20:00:00+00:00", "level": 40}
    assert data["shadow"] == []


async def test_the_explanation_is_the_steps_and_passive_mode(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    hass.states.async_set(LEVEL, "40")
    hass.states.async_set(LIMIT, "80")

    data = await _plan(hass, "explain_plan")

    assert [step["title"] for step in data["steps"]] == [
        "Hard limits",
        "Need",
        "Sun first",
        "Rest from grid",
        "Charges",
        "Passive mode",
    ]
    assert data["steps"][0]["text"].startswith("Never below the 30% ready floor")
    assert data["steps"][-1]["text"].endswith("The car still follows its own limit (80%).")
    hass.states.async_remove(LIMIT)
    data = await _plan(hass, "explain_plan")
    assert data["steps"][-1]["text"].endswith("The car still follows its own limit.")


async def test_no_plan_without_the_level(hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry) -> None:
    hass.states.async_set(LEVEL, "unavailable")

    error, data = await _call(hass, "get_plan", {"car": "Tessi"})

    assert error
    assert data["error"] == "no_level"


async def test_an_unknown_level_plans_from_the_last_one_seen(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    loaded_entry.runtime_data.levels = ((NOW - timedelta(hours=3), 72.0),)
    loaded_entry.runtime_data.shadow = ()
    hass.states.async_set(LEVEL, "unknown")

    data = await _plan(hass)
    steps = (await _plan(hass, "explain_plan"))["steps"]

    assert data["level"] == 72
    assert data["level_seen_at"] == (NOW - timedelta(hours=3)).isoformat()
    assert steps[0] == {
        "title": "Assumed level",
        "text": "The car's level is unknown until it next reports, so the plan assumes the 72% last seen Tue 17:00. "
        "Active mode sends no commands until then.",
    }
    assert loaded_entry.runtime_data.shadow == ()


async def test_a_reported_level_is_not_assumed(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    loaded_entry.runtime_data.levels = ((NOW - timedelta(hours=3), 72.0),)
    hass.states.async_set(LEVEL, "40")

    data = await _plan(hass)
    steps = (await _plan(hass, "explain_plan"))["steps"]

    assert data["level"] == 40
    assert data["level_seen_at"] is None
    assert steps[0]["title"] == "Hard limits"


async def test_settings_change_the_plan_and_reset_to_the_defaults(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    hass.states.async_set(LEVEL, "40")

    error, data = await _call(hass, "set_settings", {"car": "Tessi", "calibration": False, "band_low": 45})

    assert not error
    assert data["settings"]["calibration"] is False
    assert data["settings"]["band_low"] == 45
    assert data["defaults"]["calibration"] is True
    assert loaded_entry.data[CONF_SETTINGS] == {"calibration": False, "band_low": 45}
    plan = await _plan(hass)
    assert plan["ready_level"] == 45
    assert [charge["for"] for charge in plan["charges"]] == ["Ready Wednesday morning"]
    _, status = await _call(hass, "get_status", {"car": "Tessi"})
    assert status["cars"][0]["settings"]["band_low"] == 45

    error, data = await _call(hass, "set_settings", {"car": "Tessi", "reset": True, "ready_before_minutes": 30})

    assert not error
    assert loaded_entry.data[CONF_SETTINGS] == {"ready_before_minutes": 30}
    assert data["settings"]["band_low"] == 30


async def test_settings_that_cannot_hold_are_refused(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    error, data = await _call(hass, "set_settings", {"car": "Tessi", "band_low": 70})

    assert error
    assert data["error"] == "bad_settings"
    assert CONF_SETTINGS not in loaded_entry.data


async def test_the_plan_uses_the_tariff_and_the_cars_own_rate(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    hass.states.async_set(LEVEL, "40")
    # 10.5 kWh in 3 h is 3.5 kW into the battery; 10.5 of 12 kWh from the wall.
    full = _session(NOW - timedelta(days=1), 10.5, 3, 100, 12)
    loaded_entry.runtime_data.history = History(values={}, started=None, sessions=(full,))
    await _call(hass, "set_tariff", {"car": "Tessi", "preset": "octopus_go", "price": 0.25, "off_peak_price": 0.07})

    data = await _plan(hass)

    # Full a day ago, so nothing until the calibration on Tuesday morning: 31.5 kWh at 3.5 kW is 9 h, so it runs
    # through the off-peak hours. Of the equal blocks, the latest.
    assert data["calibration_due"] == "2026-12-07T20:00:00+00:00"
    (charge,) = data["charges"]
    assert charge["for"] == "Weekly calibration charge"
    assert (charge["start"], charge["end"]) == ("2026-12-07T22:00:00+00:00", "2026-12-08T07:00:00+00:00")
    assert charge["cost"] is not None


async def test_the_shadow_plan_is_kept_and_compared_with_what_the_car_did(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(LEVEL, "40")
    (planned,) = (await _plan(hass))["charges"]

    freezer.move_to(NOW + timedelta(hours=12))
    session = _session(NOW + timedelta(hours=11), 30, 4, 98, None)
    loaded_entry.runtime_data.history = History(values={}, started=None, sessions=(session,))
    data = await _plan(hass)

    assert data["shadow"] == [
        {
            "day": "2026-12-02",
            "planned_kwh": planned["energy_kwh"],
            "planned_cost": None,
            "planned_level": 100.0,
            "actual_kwh": 30,
            "actual_level": 98,
        }
    ]
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert loaded_entry.runtime_data.shadow[0].label == "Weekly calibration charge"


async def test_the_recorder_records_a_shadow_plan_when_the_level_changes(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(LEVEL, "40")
    freezer.tick(timedelta(seconds=POLL_SECONDS))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert loaded_entry.runtime_data.shadow
