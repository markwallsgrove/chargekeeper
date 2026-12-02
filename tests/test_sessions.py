from datetime import datetime
import json
from pathlib import Path
from typing import Any, cast

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chargekeeper import service
from custom_components.chargekeeper.chemistry import Chemistry, ChemistrySource
from custom_components.chargekeeper.const import CONF_ENTITIES, DOMAIN, Role
from custom_components.chargekeeper.recorder import STORES, store_key
from custom_components.chargekeeper.service import car_data

from .conftest import CHARGER_SWITCH, TESSI_ENTITIES, TESSI_VIN, WALL_ENERGY, Tesla
from .replay import poll, replay
from .test_llm import _call

FIXTURES = Path(__file__).parent / "fixtures"
CAPACITY = "sensor.tessi_usable_capacity"
HEALTH = "sensor.tessi_state_of_health"
CHARGING_STATE = TESSI_ENTITIES[Role.CHARGING_STATE]
LEVEL = TESSI_ENTITIES[Role.LEVEL]
ENERGY = TESSI_ENTITIES[Role.ENERGY_ADDED]
SESSION_ROLES_ADDED = frozenset({Role.CHARGING_STATE, Role.ENERGY_ADDED, Role.FAST_CHARGER})


def _data(name: str, entities: dict[Role, str]) -> dict[str, Any]:
    return car_data(
        name=name,
        usable_capacity_kwh=52.5,
        chemistry=Chemistry.LFP,
        chemistry_source=ChemistrySource.VIN,
        entities=entities,
    )


def _recorded(name: str) -> list[tuple[datetime, str, str]]:
    rows: list[list[str]] = json.loads((FIXTURES / name).read_text())
    return [(datetime.fromisoformat(at), entity_id, state) for at, entity_id, state in rows]


@pytest.fixture
async def tessi(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tesla: Tesla, config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Tessi, set up before the recorded sessions."""
    freezer.move_to("2026-11-25T10:00:00+00:00")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


def _sessions(hass: HomeAssistant) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], service.list_sessions(hass, service.find_car(hass, "Tessi"))["sessions"])


async def test_tessis_recorded_sessions_give_her_capacity(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    await replay(hass, freezer, _recorded("tessi_sessions.json"))

    sessions = _sessions(hass)
    assert [(s["started_at"], s["level_before"], s["level_after"], s["capacity_kwh"]) for s in sessions] == [
        ("2026-12-02T04:12:59.765588+00:00", 78, 80, None),
        ("2026-12-01T22:12:54.233565+00:00", 64, 80, 50.9),
        ("2026-11-26T00:14:22.356672+00:00", 78, 81, None),
        ("2026-11-25T17:13:36.455674+00:00", 53, 80, 49.3),
    ]
    assert sessions[1] == {
        "started_at": "2026-12-01T22:12:54.233565+00:00",
        "ended_at": "2026-12-01T23:22:57.748851+00:00",
        "location": "home",
        "current": None,
        "level_before": 64,
        "level_after": 80,
        "energy_added_kwh": 8.14,
        "wall_energy_kwh": 9.01,
        "efficiency": 0.9,
        "capacity_kwh": 50.9,
    }


async def test_the_health_sensors_show_the_median_capacity(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    assert hass.states.get(CAPACITY).state == "unknown"  # type: ignore[union-attr]

    await replay(hass, freezer, _recorded("tessi_sessions.json"))

    capacity = hass.states.get(CAPACITY)
    assert capacity is not None
    assert float(capacity.state) == pytest.approx((13.32 / 0.27 + 8.14 / 0.16) / 2)
    assert capacity.attributes["unit_of_measurement"] == "kWh"
    health = hass.states.get(HEALTH)
    assert health is not None
    assert float(health.state) == pytest.approx(float(capacity.state) / 52.5 * 100)


async def test_the_tools_list_sessions_health_and_csv(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    await replay(hass, freezer, _recorded("tessi_sessions.json"))

    error, data = await _call(hass, "list_sessions", {"car": "#tessi", "limit": 1})
    assert not error
    assert data["in_progress"] is None
    assert [s["started_at"] for s in data["sessions"]] == ["2026-12-02T04:12:59.765588+00:00"]

    error, data = await _call(hass, "get_health", {"car": "Tessi"})
    assert not error
    assert data == {
        "car": "Tessi",
        "usable_capacity_kwh": 50.1,
        "new_capacity_kwh": 52.5,
        "state_of_health_percent": 95.4,
        "sessions_used": 2,
        "min_rise_percent": 10,
    }

    error, data = await _call(hass, "export_csv", {"car": "#tessi"})
    assert not error
    assert data["filename"] == "tessi-charge-sessions.csv"
    lines = data["csv"].splitlines()
    assert lines[0] == (
        "started_at,ended_at,location,current,level_before,level_after,"
        "energy_added_kwh,wall_energy_kwh,efficiency,capacity_kwh"
    )
    assert lines[1] == (
        "2026-11-25T17:13:36.455674+00:00,2026-11-25T19:13:36.427316+00:00,home,,53.0,80.0,13.32,15.12,0.88,49.3"
    )
    assert len(lines) == 5


async def test_a_session_in_progress_survives_a_restart(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    await poll(hass, freezer, {LEVEL: "50", ENERGY: "0", CHARGING_STATE: "stopped"})
    hass.states.async_set(CHARGING_STATE, "charging")
    hass.states.async_set(LEVEL, "51")

    assert await hass.config_entries.async_unload(tessi.entry_id)
    await poll(hass, freezer, {LEVEL: "60", ENERGY: "5"})
    assert await hass.config_entries.async_setup(tessi.entry_id)
    await hass.async_block_till_done()

    error, data = await _call(hass, "list_sessions", {"car": "Tessi"})
    assert not error
    assert data["in_progress"]["level_before"] == 50
    await poll(hass, freezer, {CHARGING_STATE: "complete", LEVEL: "80", ENERGY: "15"})
    assert [(s["level_before"], s["level_after"], s["energy_added_kwh"]) for s in _sessions(hass)] == [(50, 80, 15)]


async def test_states_that_are_not_readings_change_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    await poll(hass, freezer, {LEVEL: "50", ENERGY: "0", CHARGING_STATE: "charging"})
    await poll(hass, freezer, {LEVEL: "on"})
    await poll(hass, freezer, {LEVEL: "unavailable", CHARGING_STATE: "unknown"})
    hass.states.async_remove(LEVEL)
    await poll(hass, freezer, {})

    assert tessi.runtime_data.history.values[Role.LEVEL] == "50"
    assert tessi.runtime_data.history.values[Role.CHARGING_STATE] == "charging"


async def test_removing_a_car_forgets_its_sessions(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory, tessi: MockConfigEntry
) -> None:
    assert await hass.config_entries.async_unload(tessi.entry_id)
    assert {store_key(tessi.entry_id, name) for name in STORES} <= hass_storage.keys()

    await hass.config_entries.async_remove(tessi.entry_id)
    await hass.async_block_till_done()

    assert not {store_key(tessi.entry_id, name) for name in STORES} & hass_storage.keys()


async def test_an_older_tesla_entry_gains_the_session_entities(hass: HomeAssistant, tesla: Tesla) -> None:
    old = {role: entity_id for role, entity_id in TESSI_ENTITIES.items() if role not in SESSION_ROLES_ADDED}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Tessi",
        unique_id=TESSI_VIN,
        version=1,
        minor_version=1,
        data=_data("Tessi", old | {Role.WALL_ENERGY: WALL_ENERGY}),
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert entry.minor_version == 3
    assert entry.data[CONF_ENTITIES] == {role.value: entity_id for role, entity_id in TESSI_ENTITIES.items()} | {
        Role.WALL_ENERGY.value: WALL_ENERGY
    }


@pytest.mark.usefixtures("zaptec")
async def test_an_older_entry_on_a_zaptec_charger_gains_its_switch_and_the_online_state(
    hass: HomeAssistant, tesla: Tesla
) -> None:
    old: dict[Role, str] = {role: entity_id for role, entity_id in TESSI_ENTITIES.items() if role is not Role.ONLINE}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Tessi",
        unique_id=TESSI_VIN,
        version=1,
        minor_version=2,
        data=_data("Tessi", old | {Role.WALL_ENERGY: WALL_ENERGY}),
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert entry.minor_version == 3
    assert entry.data[CONF_ENTITIES] == {role.value: entity_id for role, entity_id in TESSI_ENTITIES.items()} | {
        Role.WALL_ENERGY.value: WALL_ENERGY,
        Role.CHARGER_SWITCH.value: CHARGER_SWITCH,
    }


async def test_an_older_entry_set_up_by_hand_keeps_its_entities(hass: HomeAssistant) -> None:
    entities = {Role.LEVEL: "sensor.leaf_level", Role.PLUGGED_IN: "binary_sensor.leaf", Role.LOCATION: "zone.leaf"}
    entry = MockConfigEntry(domain=DOMAIN, title="Leaf", version=1, minor_version=1, data=_data("Leaf", entities))
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert entry.minor_version == 3
    assert entry.data[CONF_ENTITIES] == {role.value: entity_id for role, entity_id in entities.items()}


async def test_a_newer_entry_is_not_loaded(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="Tessi", version=2, data=config_entry.data)
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
