"""Names shared across Chargekeeper."""

from enum import StrEnum

DOMAIN = "chargekeeper"
API_ID = DOMAIN
API_NAME = "Chargekeeper"
VERSION = "0.11.2"

CONF_NAME = "name"
CONF_TAG = "tag"
CONF_CAPACITY = "usable_capacity_kwh"
CONF_CHEMISTRY = "chemistry"
CONF_CHEMISTRY_SOURCE = "chemistry_source"
CONF_ENTITIES = "entities"
CONF_TARIFF = "tariff"
CONF_SETTINGS = "settings"
CONF_CALENDARS = "calendars"
CONF_NEEDS = "needs"
CONF_DEVICE = "device"
CONF_ENABLE = "enable"
CONF_MODE = "mode"
CONF_NOTIFY = "notify"
CONF_SOLAR = "solar"

MIN_CAPACITY_KWH = 10
MAX_CAPACITY_KWH = 250


class Mode(StrEnum):
    """Whether Chargekeeper only plans, or also charges the car to its plan."""

    PASSIVE = "passive"
    ACTIVE = "active"


class Role(StrEnum):
    """What a mapped entity tells Chargekeeper or lets it change."""

    LEVEL = "level"
    CHARGE_LIMIT = "charge_limit"
    CHARGE_SWITCH = "charge_switch"
    PLUGGED_IN = "plugged_in"
    LOCATION = "location"
    ODOMETER = "odometer"
    WALL_ENERGY = "wall_energy"
    CURRENT_CONTROL = "current_control"
    CHARGING_STATE = "charging_state"
    ENERGY_ADDED = "energy_added"
    FAST_CHARGER = "fast_charger"
    ONLINE = "online"
    CHARGER_SWITCH = "charger_switch"
    # W, positive while the house exports and negative while it imports.
    GRID_EXPORT = "grid_export"


# Chargekeeper cannot learn or plan without these.
REQUIRED_ROLES = frozenset({Role.LEVEL, Role.PLUGGED_IN, Role.LOCATION})

ROLE_DOMAINS: dict[Role, list[str]] = {
    Role.LEVEL: ["sensor"],
    Role.CHARGE_LIMIT: ["number"],
    Role.CHARGE_SWITCH: ["switch"],
    Role.PLUGGED_IN: ["binary_sensor"],
    Role.LOCATION: ["device_tracker"],
    Role.ODOMETER: ["sensor"],
    Role.WALL_ENERGY: ["sensor"],
    Role.CURRENT_CONTROL: ["number"],
    Role.CHARGING_STATE: ["sensor"],
    Role.ENERGY_ADDED: ["sensor"],
    Role.FAST_CHARGER: ["sensor"],
    Role.ONLINE: ["binary_sensor"],
    Role.CHARGER_SWITCH: ["switch"],
    Role.GRID_EXPORT: ["sensor"],
}

# The charger's entities and the home's grid export: picked in their own step, and changeable after setup.
CHARGER_ROLES = (Role.WALL_ENERGY, Role.CURRENT_CONTROL, Role.CHARGER_SWITCH, Role.GRID_EXPORT)
