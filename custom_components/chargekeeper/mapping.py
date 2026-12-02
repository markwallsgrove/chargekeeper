"""Find a car's entities from its Tesla Fleet device, and the Zaptec charger's."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .chemistry import Vin, parse_vin
from .const import ROLE_DOMAINS, Role

TESLA_DOMAIN = "tesla_fleet"
ZAPTEC_DOMAIN = "zaptec"

# Tesla Fleet names each vehicle entity "<VIN>-<key>".
TESLA_KEYS: dict[Role, str] = {
    Role.LEVEL: "charge_state_battery_level",
    Role.CHARGE_LIMIT: "charge_state_charge_limit_soc",
    Role.CHARGE_SWITCH: "charge_state_user_charge_enable_request",
    Role.PLUGGED_IN: "charge_state_conn_charge_cable",
    Role.LOCATION: "location",
    Role.ODOMETER: "vehicle_state_odometer",
    Role.CHARGING_STATE: "charge_state_charging_state",
    Role.ENERGY_ADDED: "charge_state_charge_energy_added",
    Role.FAST_CHARGER: "charge_state_fast_charger_type",
    Role.ONLINE: "state",
}

# Zaptec names each entity "<object id>_<key>". Chargekeeper changes the installation's available current,
# not the charger's maximum, reads energy from the charger's meter, and pauses and resumes with the charger's
# switch, which sends Zaptec's stop and resume commands.
ZAPTEC_KEYS: dict[Role, str] = {
    Role.WALL_ENERGY: "signed_meter_value_kwh",
    Role.CURRENT_CONTROL: "available_current",
    Role.CHARGER_SWITCH: "charger_operation_mode",
}


def tesla_vin(device: dr.DeviceEntry) -> Vin | None:
    """The VIN of a Tesla Fleet vehicle, or None when the device is not one, such as an energy site."""
    if device.serial_number is None:
        return None
    return parse_vin(device.serial_number)


def tesla_entities(hass: HomeAssistant, vin: Vin) -> dict[Role, str]:
    """The vehicle's entities Tesla Fleet has registered, enabled or not."""
    registry = er.async_get(hass)
    found: dict[Role, str] = {}
    for role, key in TESLA_KEYS.items():
        entity_id = registry.async_get_entity_id(ROLE_DOMAINS[role][0], TESLA_DOMAIN, f"{vin}-{key}")
        if entity_id is not None:
            found[role] = entity_id
    return found


def zaptec_entities(hass: HomeAssistant) -> dict[Role, str]:
    """The Zaptec entity for each role, when there is exactly one."""
    entries = er.async_get(hass).entities.values()
    found: dict[Role, str] = {}
    for role, key in ZAPTEC_KEYS.items():
        matches = [
            entry.entity_id
            for entry in entries
            if entry.platform == ZAPTEC_DOMAIN
            and entry.domain == ROLE_DOMAINS[role][0]
            and entry.unique_id.endswith(f"_{key}")
        ]
        if len(matches) == 1:
            found[role] = matches[0]
    return found
