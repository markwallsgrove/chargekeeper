from datetime import timedelta
import logging

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.chargekeeper import service
from custom_components.chargekeeper.active import COMMAND_BUDGET, Budget
from custom_components.chargekeeper.const import CONF_ENTITIES, CONF_MODE, Mode, Role
from custom_components.chargekeeper.service import Car

from .conftest import CHARGER_SWITCH, TESSI_ENTITIES, Devices, Tesla
from .test_llm import _call
from .test_plan_tools import NOW, _plan

LEVEL = TESSI_ENTITIES[Role.LEVEL]
LIMIT = TESSI_ENTITIES[Role.CHARGE_LIMIT]
CAR_SWITCH = TESSI_ENTITIES[Role.CHARGE_SWITCH]
ONLINE = TESSI_ENTITIES[Role.ONLINE]
PLUGGED_IN = TESSI_ENTITIES[Role.PLUGGED_IN]
LOCATION = TESSI_ENTITIES[Role.LOCATION]
COMMANDS = "sensor.tessi_tesla_commands_today"
MODE = "select.tessi_mode"
# Tonight's plan for a new LFP car at 40%: a calibration charge to 100% from 02:30. Until then the limit rests at
# the top of the 60% band.
CHARGE_STARTS = NOW + timedelta(hours=6, minutes=30)


@pytest.fixture
async def london(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)


def _home(hass: HomeAssistant, *, charger: bool) -> None:
    """At home, plugged in, online and charging at 40% with the Owner's 80% limit."""
    hass.states.async_set(LEVEL, "40")
    hass.states.async_set(LIMIT, "80")
    hass.states.async_set(LOCATION, "home")
    for entity_id in (PLUGGED_IN, ONLINE, CAR_SWITCH) + ((CHARGER_SWITCH,) if charger else ()):
        hass.states.async_set(entity_id, "on")


async def _entry(hass: HomeAssistant, config_entry: MockConfigEntry, *, charger: bool, mode: str) -> MockConfigEntry:
    entities = {**config_entry.data[CONF_ENTITIES]}
    if charger:
        entities[Role.CHARGER_SWITCH.value] = CHARGER_SWITCH
    entry = MockConfigEntry(
        domain=config_entry.domain,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        minor_version=3,
        data={**config_entry.data, CONF_ENTITIES: entities, CONF_MODE: mode},
    )
    _home(hass, charger=charger)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def passive(
    hass: HomeAssistant, london: None, tesla: Tesla, config_entry: MockConfigEntry, devices: Devices
) -> MockConfigEntry:
    """Tessi in Passive mode, with the Zaptec charger's switch mapped."""
    return await _entry(hass, config_entry, charger=True, mode="passive")


@pytest.fixture
async def active(
    hass: HomeAssistant, london: None, tesla: Tesla, config_entry: MockConfigEntry, devices: Devices
) -> MockConfigEntry:
    """Tessi in Active mode, with the Zaptec charger's switch mapped."""
    return await _entry(hass, config_entry, charger=True, mode="active")


@pytest.fixture
async def plug(
    hass: HomeAssistant, london: None, tesla: Tesla, config_entry: MockConfigEntry, devices: Devices
) -> MockConfigEntry:
    """Tessi in Active mode on a plug charger: the car's own switch starts and stops charging."""
    return await _entry(hass, config_entry, charger=False, mode="active")


async def _at(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: float) -> None:
    now = NOW + timedelta(minutes=minutes)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


@pytest.mark.usefixtures("passive")
async def test_passive_mode_never_writes(hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices) -> None:
    await _at(hass, freezer, 10)
    await _at(hass, freezer, 6.5 * 60)
    hass.states.async_set(ONLINE, "off")
    hass.states.async_set(ONLINE, "on")
    await hass.async_block_till_done()

    assert devices.sent == []
    assert (await _plan(hass))["mode"] == "passive"
    assert _state(hass, MODE) == "passive"


@pytest.mark.usefixtures("passive")
async def test_active_mode_asks_first_then_follows_the_plan(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    error, data = await _call(hass, "set_mode", {"car": "Tessi", "mode": "active"})

    assert not error
    assert data == {
        "car": "Tessi",
        "mode": "passive",
        "confirm_needed": True,
        "question": (
            "Only 0 of 28 days are learned, so departures are still guesses. In Active mode Chargekeeper changes the "
            "charge limit and starts and stops charging. Switch anyway?"
        ),
    }
    await hass.async_block_till_done()
    assert devices.sent == []

    error, data = await _call(hass, "set_mode", {"car": "Tessi", "mode": "active", "confirm": True})
    await hass.async_block_till_done()

    assert data == {"car": "Tessi", "mode": "active", "confirm_needed": False}
    # No charge is due at 20:00: the limit rests at the top of the band and the charger stops.
    assert devices.sent == [("set_value", LIMIT, 60), ("turn_off", CHARGER_SWITCH, None)]
    assert _state(hass, COMMANDS) == "1"
    plan = await _plan(hass)
    assert plan["mode"] == "active"
    assert plan["commands_today"] == {"used": 1, "budget": COMMAND_BUDGET}
    assert plan["charge_now"] is None
    assert plan["readiness"]["ready_for_active"] is False
    steps = (await _plan(hass, "explain_plan"))["steps"]
    assert steps[-1] == {
        "title": "Active mode",
        "text": (
            "Active mode: Chargekeeper sets the charge limit and starts and stops charging at the charger. It only "
            "sends the car a command while the car is online, so it never wakes it. 1 of 30 Tesla commands used "
            "today."
        ),
    }

    devices.sent.clear()
    await _at(hass, freezer, 6.5 * 60)

    assert devices.sent == [("set_value", LIMIT, 100), ("turn_on", CHARGER_SWITCH, None)]


@pytest.mark.usefixtures("active")
async def test_a_planned_charge_that_started_runs_on_when_the_car_charges_faster_than_planned(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    await _at(hass, freezer, 6.5 * 60)
    devices.sent.clear()

    # Faster than planned: the rest of the charge now fits later, but it has started, so it runs on.
    hass.states.async_set(LEVEL, "55")
    await _at(hass, freezer, 6.75 * 60)

    assert devices.sent == []


@pytest.mark.usefixtures("active")
async def test_an_offline_car_waits_for_its_limit_but_the_charger_acts(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    # Set up in Active mode at 20:00: the plan has already acted.
    assert devices.sent == [("set_value", LIMIT, 60), ("turn_off", CHARGER_SWITCH, None)]
    devices.sent.clear()
    hass.states.async_set(ONLINE, "off")

    await _at(hass, freezer, 6.5 * 60)

    assert devices.sent == [("turn_on", CHARGER_SWITCH, None)]
    hass.states.async_set(ONLINE, "on")
    await hass.async_block_till_done()
    assert devices.sent == [("turn_on", CHARGER_SWITCH, None), ("set_value", LIMIT, 100)]


@pytest.mark.usefixtures("active")
async def test_charge_now_to_the_band_then_back_to_the_plan(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    devices.sent.clear()

    error, data = await _call(hass, "charge_now", {"car": "Tessi"})
    await hass.async_block_till_done()

    assert not error
    assert data == {
        "car": "Tessi",
        "charge_now": {"level": 60, "since": "2026-12-01T20:00:00+00:00"},
        "message": "Charging to 60% now. The plan takes over when Tessi reaches it or is unplugged.",
    }
    # The charger stopped at 20:00, so it rests for 15 minutes before it starts again.
    assert devices.sent == []
    await _at(hass, freezer, 15)
    assert devices.sent == [("turn_on", CHARGER_SWITCH, None)]
    assert (await _plan(hass))["charge_now"] == {"level": 60, "since": "2026-12-01T20:00:00+00:00"}

    hass.states.async_set(LEVEL, "60")
    await _at(hass, freezer, 30)

    assert devices.sent == [("turn_on", CHARGER_SWITCH, None), ("turn_off", CHARGER_SWITCH, None)]
    assert (await _plan(hass))["charge_now"] is None


@pytest.mark.usefixtures("active")
async def test_charge_now_to_a_level_and_cancel_it(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    await _at(hass, freezer, 15)
    devices.sent.clear()

    error, _ = await _call(hass, "charge_now", {"car": "Tessi", "level": 90})
    await hass.async_block_till_done()

    assert not error
    assert devices.sent == [("set_value", LIMIT, 90), ("turn_on", CHARGER_SWITCH, None)]

    error, data = await _call(hass, "charge_now", {"car": "Tessi", "cancel": True})
    await hass.async_block_till_done()

    assert data == {
        "car": "Tessi",
        "charge_now": None,
        "message": "Stopped charging now. Tessi follows its plan again.",
    }
    # Back to the plan: the limit rests at once; the charger waits out its 15 minutes.
    assert devices.sent[2:] == [("set_value", LIMIT, 60)]
    await _at(hass, freezer, 30)
    assert devices.sent[3:] == [("turn_off", CHARGER_SWITCH, None)]


@pytest.mark.usefixtures("active")
async def test_a_limit_the_owner_sets_on_the_car_charges_to_it_then_rests(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    hass.states.async_set(LEVEL, "73")
    await _at(hass, freezer, 15)
    devices.sent.clear()

    # The Owner raises the limit in the car's app: Active mode leaves it and lets the car charge.
    hass.states.async_set(LIMIT, "80")
    await hass.async_block_till_done()

    assert devices.sent == [("turn_on", CHARGER_SWITCH, None)]
    assert (await _plan(hass))["charge_now"] == {"level": 80, "since": "2026-12-01T20:15:00+00:00"}
    await _at(hass, freezer, 25)
    assert devices.sent == [("turn_on", CHARGER_SWITCH, None)]

    hass.states.async_set(LEVEL, "80")
    await _at(hass, freezer, 30)

    # Charged: the limit goes back to the top of the band and the charger stops.
    assert devices.sent[1:] == [("set_value", LIMIT, 60), ("turn_off", CHARGER_SWITCH, None)]
    assert (await _plan(hass))["charge_now"] is None


@pytest.mark.usefixtures("active")
async def test_a_limit_seen_before_active_mode_is_not_the_owners_override(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    error, _ = await _call(hass, "set_mode", {"car": "Tessi", "mode": "passive"})
    assert not error
    hass.states.async_set(LIMIT, "80")
    await _at(hass, freezer, 15)
    devices.sent.clear()

    error, _ = await _call(hass, "set_mode", {"car": "Tessi", "mode": "active", "confirm": True})
    await hass.async_block_till_done()

    assert not error
    assert devices.sent == [("set_value", LIMIT, 60), ("turn_off", CHARGER_SWITCH, None)]
    assert (await _plan(hass))["charge_now"] is None


@pytest.mark.usefixtures("passive")
async def test_charge_now_needs_active_mode(hass: HomeAssistant) -> None:
    error, data = await _call(hass, "charge_now", {"car": "Tessi"})

    assert error
    assert data["error"] == "passive_mode"


@pytest.mark.usefixtures("plug")
async def test_on_a_plug_charger_the_car_switch_acts_within_the_budget(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices, plug: MockConfigEntry
) -> None:
    assert devices.sent == [("set_value", LIMIT, 60), ("turn_off", CAR_SWITCH, None)]
    assert _state(hass, COMMANDS) == "2"
    assert "at the charger" not in (await _plan(hass, "explain_plan"))["steps"][-1]["text"]
    devices.sent.clear()
    # The count starts again at midnight. Spend all of tomorrow's before the charge starts.
    plug.runtime_data.budget = Budget(day=CHARGE_STARTS.date(), commands=COMMAND_BUDGET)

    await _at(hass, freezer, 6.5 * 60)

    assert devices.sent == []


@pytest.mark.usefixtures("active")
async def test_back_to_passive_lets_the_car_charge_again(hass: HomeAssistant, devices: Devices) -> None:
    devices.sent.clear()

    await hass.services.async_call("select", "select_option", {"entity_id": MODE, "option": "passive"}, blocking=True)
    await hass.async_block_till_done()

    assert devices.sent == [("turn_on", CHARGER_SWITCH, None)]
    assert _state(hass, MODE) == "passive"


@pytest.mark.usefixtures("plug")
async def test_back_to_passive_on_a_plug_charger(hass: HomeAssistant, devices: Devices, plug: MockConfigEntry) -> None:
    devices.sent.clear()

    error, _ = await _call(hass, "set_mode", {"car": "Tessi", "mode": "passive"})
    await hass.async_block_till_done()

    assert not error
    assert devices.sent == [("turn_on", CAR_SWITCH, None)]
    assert plug.runtime_data.budget.used(NOW.date()) == 3


@pytest.mark.usefixtures("plug")
async def test_back_to_passive_with_no_budget_left_sends_nothing(
    hass: HomeAssistant, devices: Devices, plug: MockConfigEntry
) -> None:
    devices.sent.clear()
    plug.runtime_data.budget = Budget(day=NOW.date(), commands=COMMAND_BUDGET)

    await _call(hass, "set_mode", {"car": "Tessi", "mode": "passive"})
    await hass.async_block_till_done()

    assert devices.sent == []


@pytest.mark.usefixtures("active")
async def test_back_to_passive_away_from_home_sends_nothing(hass: HomeAssistant, devices: Devices) -> None:
    devices.sent.clear()
    hass.states.async_set(LOCATION, "not_home")

    await _call(hass, "set_mode", {"car": "Tessi", "mode": "passive"})
    await hass.async_block_till_done()

    assert devices.sent == []


@pytest.mark.usefixtures("active")
async def test_back_to_passive_while_charging_sends_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    await _at(hass, freezer, 6.5 * 60)
    devices.sent.clear()

    await _call(hass, "set_mode", {"car": "Tessi", "mode": "passive"})
    await _call(hass, "set_mode", {"car": "Tessi", "mode": "passive"})
    await hass.async_block_till_done()

    assert devices.sent == []


@pytest.mark.usefixtures("passive")
async def test_a_failed_command_is_logged_and_counted(
    hass: HomeAssistant, devices: Devices, caplog: pytest.LogCaptureFixture
) -> None:
    devices.fail = True

    with caplog.at_level(logging.WARNING):
        await _call(hass, "set_mode", {"car": "Tessi", "mode": "active", "confirm": True})
        await hass.async_block_till_done()

    assert "Tessi could not turn_off switch.zaptec_go_charging: Charger is offline" in caplog.text
    assert _state(hass, COMMANDS) == "1"


@pytest.mark.usefixtures("active")
async def test_no_level_no_commands(hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices) -> None:
    devices.sent.clear()
    hass.states.async_set(LEVEL, "unavailable")

    await _at(hass, freezer, 6.5 * 60)

    assert devices.sent == []


@pytest.mark.usefixtures("active")
async def test_an_assumed_level_sends_no_commands(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    await _at(hass, freezer, 60)
    devices.sent.clear()
    hass.states.async_set(LEVEL, "unknown")

    await _at(hass, freezer, 6.5 * 60)

    assert devices.sent == []


async def test_a_run_asked_for_before_the_switch_to_passive_sends_nothing(
    hass: HomeAssistant, devices: Devices, active: MockConfigEntry
) -> None:
    asked_for = Car.from_entry(active)
    await _call(hass, "set_mode", {"car": "Tessi", "mode": "passive"})
    await hass.async_block_till_done()
    devices.sent.clear()

    await service.drive(hass, asked_for)

    assert asked_for.mode is Mode.ACTIVE
    assert devices.sent == []


@pytest.mark.usefixtures("active")
async def test_an_unknown_limit_is_left_alone(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    devices.sent.clear()
    hass.states.async_set(LIMIT, "unknown")

    await _at(hass, freezer, 6.5 * 60)

    assert devices.sent == [("turn_on", CHARGER_SWITCH, None)]
