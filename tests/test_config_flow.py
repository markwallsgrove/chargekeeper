from typing import Any

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chargekeeper.const import (
    CONF_CAPACITY,
    CONF_CHEMISTRY,
    CONF_CHEMISTRY_SOURCE,
    CONF_DEVICE,
    CONF_ENABLE,
    CONF_ENTITIES,
    CONF_NAME,
    CONF_TAG,
    DOMAIN,
    Role,
)
from custom_components.chargekeeper.mapping import TESLA_DOMAIN, ZAPTEC_DOMAIN

from .conftest import CHARGER_SWITCH, CURRENT_CONTROL, TESSI_ENTITIES, TESSI_VIN, WALL_ENERGY, Tesla

ODOMETER = TESSI_ENTITIES[Role.ODOMETER]
FAST_CHARGER = TESSI_ENTITIES[Role.FAST_CHARGER]
CAR = {CONF_NAME: "Tessi", CONF_CAPACITY: 52.5, CONF_CHEMISTRY: "lfp"}
# The home's grid export, from the solar inverter.
GRID_EXPORT = "sensor.roof_grid_power"


async def _start(hass: HomeAssistant, path: str) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    return dict(await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": path}))


async def _pick_tesla(hass: HomeAssistant, tesla: Tesla) -> dict[str, Any]:
    """Pick Tessi's device and no charger, up to the car step."""
    result = await _start(hass, "tesla")
    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: tesla.device_id}))
    return dict(await hass.config_entries.flow.async_configure(result["flow_id"], {}))


def _suggested(result: dict[str, Any], key: str) -> object:
    for marker in result["data_schema"].schema:
        if marker == key:
            return (marker.description or {}).get("suggested_value")
    raise AssertionError(key)


def _default(result: dict[str, Any], key: str) -> object:
    for marker in result["data_schema"].schema:
        if marker == key:
            return marker.default() if callable(marker.default) else None
    raise AssertionError(key)


def _disabled(hass: HomeAssistant, entity_id: str) -> bool:
    entry = er.async_get(hass).async_get(entity_id)
    assert entry is not None
    return entry.disabled_by is not None


@pytest.mark.usefixtures("zaptec")
async def test_add_tessi_from_tesla_fleet(hass: HomeAssistant, tesla: Tesla) -> None:
    result = await _start(hass, "tesla")
    # Only the device, so the form fits the dialog: Home Assistant does not always scroll it.
    assert [str(marker) for marker in result["data_schema"].schema] == [CONF_DEVICE]

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: tesla.device_id}))
    assert result["step_id"] == "charger"
    assert _suggested(result, Role.WALL_ENERGY) == WALL_ENERGY
    assert _suggested(result, Role.CURRENT_CONTROL) == CURRENT_CONTROL
    assert _suggested(result, Role.CHARGER_SWITCH) == CHARGER_SWITCH

    result = dict(
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                Role.WALL_ENERGY: WALL_ENERGY,
                Role.CURRENT_CONTROL: CURRENT_CONTROL,
                Role.CHARGER_SWITCH: CHARGER_SWITCH,
                Role.GRID_EXPORT: GRID_EXPORT,
            },
        )
    )
    assert result["step_id"] == "car"
    assert _suggested(result, CONF_NAME) == "Tessi"
    assert _default(result, CONF_CHEMISTRY) == "lfp"

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], CAR))
    assert result["step_id"] == "enable"
    assert result["description_placeholders"]["entities"] == f"- {ODOMETER}\n- {FAST_CHARGER}\n- {CURRENT_CONTROL}"

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ENABLE: True}))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Tessi"
    assert result["result"].unique_id == TESSI_VIN
    data = result["data"]
    assert data[CONF_TAG] == "#tessi"
    assert data[CONF_CAPACITY] == 52.5
    assert data[CONF_CHEMISTRY] == "lfp"
    assert data[CONF_CHEMISTRY_SOURCE] == "vin"
    assert data[CONF_ENTITIES] == {
        **{role.value: entity_id for role, entity_id in TESSI_ENTITIES.items()},
        Role.WALL_ENERGY.value: WALL_ENERGY,
        Role.CURRENT_CONTROL.value: CURRENT_CONTROL,
        Role.CHARGER_SWITCH.value: CHARGER_SWITCH,
        Role.GRID_EXPORT.value: GRID_EXPORT,
    }
    assert not _disabled(hass, ODOMETER)
    assert not _disabled(hass, FAST_CHARGER)
    assert not _disabled(hass, CURRENT_CONTROL)


async def test_owner_can_leave_entities_disabled(hass: HomeAssistant, tesla: Tesla) -> None:
    result = await _pick_tesla(hass, tesla)
    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], CAR))

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ENABLE: False}))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert Role.WALL_ENERGY.value not in result["data"][CONF_ENTITIES]
    assert _disabled(hass, ODOMETER)


async def test_owner_overrides_the_vin(hass: HomeAssistant, tesla: Tesla) -> None:
    result = await _pick_tesla(hass, tesla)
    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], CAR | {CONF_CHEMISTRY: "nmc_nca"}))
    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ENABLE: False}))

    assert result["data"][CONF_CHEMISTRY] == "nmc_nca"
    assert result["data"][CONF_CHEMISTRY_SOURCE] == "owner"


async def test_device_name_set_by_owner_is_suggested(hass: HomeAssistant, tesla: Tesla) -> None:
    dr.async_get(hass).async_update_device(tesla.device_id, name_by_user="Driveway Tessi")

    result = await _pick_tesla(hass, tesla)

    assert _suggested(result, CONF_NAME) == "Driveway Tessi"


async def test_an_energy_site_is_not_a_car(hass: HomeAssistant, tesla: Tesla) -> None:
    site = dr.async_get(hass).async_get_or_create(
        config_entry_id=tesla.entry.entry_id, identifiers={(TESLA_DOMAIN, "12345")}, serial_number="12345"
    )
    result = await _start(hass, "tesla")

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: site.id}))

    assert result["errors"] == {CONF_DEVICE: "not_a_car"}


@pytest.mark.parametrize("serial", [None, "not a vin"])
async def test_a_device_without_a_vin_is_not_a_car(hass: HomeAssistant, tesla: Tesla, serial: str | None) -> None:
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=tesla.entry.entry_id, identifiers={(TESLA_DOMAIN, "x")}, serial_number=serial
    )
    result = await _start(hass, "tesla")

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: device.id}))

    assert result["errors"] == {CONF_DEVICE: "not_a_car"}


async def test_a_removed_device_is_not_a_car(hass: HomeAssistant, tesla: Tesla) -> None:
    result = await _start(hass, "tesla")

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: "gone"}))

    assert result["errors"] == {CONF_DEVICE: "not_a_car"}


async def test_a_car_without_its_level_is_refused(hass: HomeAssistant, tesla: Tesla) -> None:
    er.async_get(hass).async_remove(TESSI_ENTITIES[Role.LEVEL])
    result = await _start(hass, "tesla")

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: tesla.device_id}))

    assert result["errors"] == {CONF_DEVICE: "missing_entities"}


async def test_the_same_car_twice_aborts(hass: HomeAssistant, tesla: Tesla, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    result = await _start(hass, "tesla")

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: tesla.device_id}))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_add_a_car_by_hand(hass: HomeAssistant) -> None:
    picked = {
        Role.LEVEL: "sensor.leaf_level",
        Role.PLUGGED_IN: "binary_sensor.leaf_plug",
        Role.LOCATION: "device_tracker.leaf",
    }
    result = await _start(hass, "manual")
    result = dict(
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {role.value: entity_id for role, entity_id in picked.items()}
        )
    )
    assert result["step_id"] == "charger"
    assert _suggested(result, Role.CURRENT_CONTROL) is None

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {}))
    assert result["step_id"] == "car"
    assert _default(result, CONF_CHEMISTRY) is None

    result = dict(
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_NAME: " Leaf ", CONF_CAPACITY: 39, CONF_CHEMISTRY: "nmc_nca"}
        )
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None
    assert result["data"][CONF_TAG] == "#leaf"
    assert result["data"][CONF_CHEMISTRY_SOURCE] == "owner"
    assert result["data"][CONF_ENTITIES] == {role.value: entity_id for role, entity_id in picked.items()}


async def test_two_zaptec_chargers_suggest_nothing(hass: HomeAssistant, tesla: Tesla) -> None:
    registry = er.async_get(hass)
    for charger in ("c1", "c2"):
        registry.async_get_or_create("sensor", ZAPTEC_DOMAIN, f"{charger}_signed_meter_value_kwh")

    result = await _start(hass, "tesla")
    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: tesla.device_id}))

    assert _suggested(result, Role.WALL_ENERGY) is None


@pytest.mark.parametrize(("name", "error"), [("  ", "name_empty"), ("!!!", "name_empty"), ("TESSI", "tag_taken")])
async def test_name_must_give_a_free_car_tag(
    hass: HomeAssistant, tesla: Tesla, config_entry: MockConfigEntry, name: str, error: str
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        unique_id="another car",
        data={**config_entry.data, CONF_ENTITIES: {Role.LEVEL.value: "sensor.another_car_level"}},
    )
    result = await _pick_tesla(hass, tesla)

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], CAR | {CONF_NAME: name}))

    assert result["errors"] == {CONF_NAME: error}


async def test_a_car_set_up_by_hand_twice_aborts(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    result = await _start(hass, "manual")

    result = dict(
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {role.value: TESSI_ENTITIES[role] for role in (Role.LEVEL, Role.PLUGGED_IN, Role.LOCATION)},
        )
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_a_tesla_set_up_by_hand_aborts_from_tesla_fleet(
    hass: HomeAssistant, tesla: Tesla, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, unique_id=None)
    result = await _start(hass, "tesla")

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: tesla.device_id}))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_one_entity_cannot_fill_two_roles(hass: HomeAssistant) -> None:
    result = await _start(hass, "manual")

    result = dict(
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                Role.LEVEL: "sensor.leaf_level",
                Role.ODOMETER: "sensor.leaf_level",
                Role.PLUGGED_IN: "binary_sensor.leaf_plug",
                Role.LOCATION: "device_tracker.leaf",
            },
        )
    )

    assert result["step_id"] == "manual"
    assert result["errors"] == {"base": "entity_reused"}


async def test_entities_disabled_with_their_device_are_not_offered(hass: HomeAssistant, tesla: Tesla) -> None:
    for entity_id in (ODOMETER, FAST_CHARGER):
        er.async_get(hass).async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.DEVICE)
    result = await _pick_tesla(hass, tesla)

    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], CAR))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _disabled(hass, ODOMETER)


async def test_a_charger_entity_cannot_fill_a_car_role(hass: HomeAssistant, tesla: Tesla) -> None:
    result = await _start(hass, "tesla")
    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: tesla.device_id}))

    result = dict(
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {Role.GRID_EXPORT: TESSI_ENTITIES[Role.LEVEL]}
        )
    )

    assert result["step_id"] == "charger"
    assert result["errors"] == {"base": "entity_reused"}
