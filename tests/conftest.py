"""Shared fixtures: a Tesla Fleet car and a Zaptec charger in the registries, and a loaded car."""

from dataclasses import dataclass, field

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chargekeeper.chemistry import Chemistry, ChemistrySource
from custom_components.chargekeeper.const import DOMAIN, Role
from custom_components.chargekeeper.mapping import TESLA_DOMAIN, TESLA_KEYS, ZAPTEC_DOMAIN
from custom_components.chargekeeper.service import car_data

pytest_plugins = ["pytest_homeassistant_custom_component"]

# Tessi's VIN to position 8 (maker, model and battery), then made-up characters.
TESSI_VIN = "LRW3F7FA0MC000001"

TESSI_ENTITIES: dict[Role, str] = {
    Role.LEVEL: "sensor.driveway_tessi_battery_level",
    Role.CHARGE_LIMIT: "number.driveway_tessi_charge_limit",
    Role.CHARGE_SWITCH: "switch.driveway_tessi_charge",
    Role.PLUGGED_IN: "binary_sensor.driveway_tessi_charge_cable",
    Role.LOCATION: "device_tracker.driveway_tessi_location",
    Role.ODOMETER: "sensor.driveway_tessi_odometer",
    Role.CHARGING_STATE: "sensor.driveway_tessi_charging",
    Role.ENERGY_ADDED: "sensor.driveway_tessi_charge_energy_added",
    Role.FAST_CHARGER: "sensor.driveway_tessi_fast_charger_type",
    Role.ONLINE: "binary_sensor.driveway_tessi_status",
}
# Tesla Fleet ships these disabled.
DISABLED_ROLES = frozenset({Role.ODOMETER, Role.FAST_CHARGER})
WALL_ENERGY = "sensor.zaptec_go_energy_meter"
CURRENT_CONTROL = "number.home_available_current"
CHARGER_SWITCH = "switch.zaptec_go_charging"


@dataclass(frozen=True, slots=True)
class Tesla:
    """The Tesla Fleet car in the registries."""

    device_id: str
    entry: MockConfigEntry


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None, hass: HomeAssistant) -> None:
    """Let Home Assistant load Chargekeeper from custom_components.

    The frontend's built files are not installed for tests, so it counts as loaded: the panel only adds itself to
    the frontend's list of panels.
    """
    hass.config.components.add("frontend")


@pytest.fixture
def tesla(hass: HomeAssistant) -> Tesla:
    """Tessi as Tesla Fleet registers it, with the entities Tesla Fleet ships disabled."""
    entry = MockConfigEntry(domain=TESLA_DOMAIN)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(TESLA_DOMAIN, TESSI_VIN)},
        manufacturer="Tesla",
        name="Tessi",
        serial_number=TESSI_VIN,
    )
    registry = er.async_get(hass)
    for role, entity_id in TESSI_ENTITIES.items():
        domain, object_id = entity_id.split(".")
        registry.async_get_or_create(
            domain,
            TESLA_DOMAIN,
            f"{TESSI_VIN}-{TESLA_KEYS[role]}",
            suggested_object_id=object_id,
            config_entry=entry,
            device_id=device.id,
            disabled_by=er.RegistryEntryDisabler.INTEGRATION if role in DISABLED_ROLES else None,
        )
        if role not in DISABLED_ROLES:
            hass.states.async_set(entity_id, "on")
    return Tesla(device_id=device.id, entry=entry)


@pytest.fixture
def zaptec(hass: HomeAssistant) -> None:
    """A Zaptec charger and installation, with its charging switch. The Owner disabled the available current."""
    entry = MockConfigEntry(domain=ZAPTEC_DOMAIN)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor", ZAPTEC_DOMAIN, "c1_signed_meter_value_kwh", suggested_object_id="zaptec_go_energy_meter"
    )
    registry.async_get_or_create(
        "number",
        ZAPTEC_DOMAIN,
        "i1_available_current",
        suggested_object_id="home_available_current",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    registry.async_get_or_create(
        "switch", ZAPTEC_DOMAIN, "c1_charger_operation_mode", suggested_object_id="zaptec_go_charging"
    )


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Tessi, not set up yet."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Tessi",
        unique_id=TESSI_VIN,
        data=car_data(
            name="Tessi",
            usable_capacity_kwh=52.5,
            chemistry=Chemistry.LFP,
            chemistry_source=ChemistrySource.VIN,
            entities=TESSI_ENTITIES | {Role.WALL_ENERGY: WALL_ENERGY},
        ),
    )


@pytest.fixture
async def loaded_entry(hass: HomeAssistant, tesla: Tesla, config_entry: MockConfigEntry) -> MockConfigEntry:
    """Tessi, set up."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


Sent = tuple[str, str, object]


@dataclass
class Devices:
    """Tessi and the Zaptec charger: each command changes the entity's state, as the real ones do."""

    sent: list[Sent] = field(default_factory=list)
    fail: bool = False


@pytest.fixture
def devices(hass: HomeAssistant) -> Devices:
    found = Devices()

    async def switch(call: ServiceCall) -> None:
        entity_id = call.data["entity_id"]
        found.sent.append((call.service, entity_id, None))
        if found.fail:
            raise HomeAssistantError("Charger is offline")
        hass.states.async_set(entity_id, "on" if call.service == "turn_on" else "off")

    async def number(call: ServiceCall) -> None:
        entity_id = call.data["entity_id"]
        found.sent.append((call.service, entity_id, call.data["value"]))
        state = hass.states.get(entity_id)
        hass.states.async_set(entity_id, str(call.data["value"]), None if state is None else state.attributes)

    hass.services.async_register("switch", "turn_on", switch)
    hass.services.async_register("switch", "turn_off", switch)
    hass.services.async_register("number", "set_value", number)
    return found
