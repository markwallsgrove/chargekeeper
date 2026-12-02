"""What the Owner can see and change, shared by the UI and the LLM tools."""

from collections.abc import Mapping
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
import io
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.json import JsonObjectType

from .chemistry import Chemistry, ChemistrySource
from .const import (
    CONF_CAPACITY,
    CONF_CHEMISTRY,
    CONF_CHEMISTRY_SOURCE,
    CONF_ENTITIES,
    CONF_NAME,
    CONF_TAG,
    CONF_TARIFF,
    DOMAIN,
    Role,
)
from .recorder import Recorder
from .sessions import HEALTH_SESSIONS, MIN_RISE_PERCENT, ChargeSession, History, usable_capacity_kwh
from .tariff import RATES_ATTRIBUTE, Slot, Tariff, forecast_slots, scheduled_slots
from .usage import WEEKDAYS, WINDOW_DAYS, Profile, Trip, profile

# Clearing disabled_by does not bring back an entity whose device or config entry is disabled.
DISABLED_WITH_PARENT = frozenset({er.RegistryEntryDisabler.DEVICE, er.RegistryEntryDisabler.CONFIG_ENTRY})

# Home Assistant reloads the integration that owns an entity this long after it is enabled.
RELOAD_AFTER_ENABLE_SECONDS = 30

DEFAULT_SESSIONS = 20
SESSION_FIELDS = (
    "started_at",
    "ended_at",
    "location",
    "current",
    "level_before",
    "level_after",
    "energy_added_kwh",
    "wall_energy_kwh",
    "efficiency",
    "capacity_kwh",
)
TRIP_FIELDS = ("left_at", "returned_at", "used_percent", "used_kwh", "km")


class ChargekeeperError(Exception):
    """A request Chargekeeper refuses, with a key and a message for the Owner."""

    def __init__(self, key: str, message: str) -> None:
        """Keep the key for tools and the message for people."""
        super().__init__(message)
        self.key = key
        self.message = message


@dataclass(frozen=True, slots=True, kw_only=True)
class Car:
    """One car, as its config entry stores it."""

    entry_id: str
    name: str
    tag: str
    usable_capacity_kwh: float
    chemistry: Chemistry
    chemistry_source: ChemistrySource
    entities: Mapping[Role, str]
    tariff: Tariff | None = None

    @classmethod
    def from_entry(cls, entry: ConfigEntry) -> Car:
        """Read the car from its entry."""
        return cls(
            entry_id=entry.entry_id,
            name=entry.data[CONF_NAME],
            tag=entry.data[CONF_TAG],
            usable_capacity_kwh=entry.data[CONF_CAPACITY],
            chemistry=Chemistry(entry.data[CONF_CHEMISTRY]),
            chemistry_source=ChemistrySource(entry.data[CONF_CHEMISTRY_SOURCE]),
            entities={Role(role): entity_id for role, entity_id in entry.data[CONF_ENTITIES].items()},
            tariff=None if CONF_TARIFF not in entry.data else Tariff.from_json(entry.data[CONF_TARIFF]),
        )


def car_tag(name: str) -> str:
    """The car tag for a name, such as #tessi for Tessi."""
    return f"#{slugify(name)}"


def gives_tag(name: str) -> bool:
    """Whether the name has letters or digits to make a car tag. Home Assistant slugs the rest to unknown."""
    return slugify(name) != "unknown" or name.strip().casefold() == "unknown"


def car_data(
    *,
    name: str,
    usable_capacity_kwh: float,
    chemistry: Chemistry,
    chemistry_source: ChemistrySource,
    entities: Mapping[Role, str],
) -> dict[str, Any]:
    """A new car's entry data."""
    return {
        CONF_NAME: name,
        CONF_TAG: car_tag(name),
        CONF_CAPACITY: usable_capacity_kwh,
        CONF_CHEMISTRY: chemistry.value,
        CONF_CHEMISTRY_SOURCE: chemistry_source.value,
        CONF_ENTITIES: {role.value: entity_id for role, entity_id in entities.items()},
    }


def cars(hass: HomeAssistant) -> list[Car]:
    """Every loaded car."""
    return [
        Car.from_entry(entry)
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
    ]


def find_car(hass: HomeAssistant, name_or_tag: str) -> Car:
    """The loaded car with this name or car tag, ignoring case and the #."""
    wanted = slugify(name_or_tag.removeprefix("#"))
    for car in cars(hass):
        if wanted == car.tag.removeprefix("#"):
            return car
    raise ChargekeeperError("unknown_car", f"No car is called {name_or_tag}.")


def tag_taken(hass: HomeAssistant, name: str) -> bool:
    """Whether another car already has the car tag this name gives."""
    tag = car_tag(name)
    return any(entry.data.get(CONF_TAG) == tag for entry in hass.config_entries.async_entries(DOMAIN))


def mapped_level_taken(hass: HomeAssistant, entities: Mapping[Role, str]) -> bool:
    """Whether another car already reads its charge level from this entity, so it is the same car."""
    level = entities.get(Role.LEVEL)
    return any(
        entry.data.get(CONF_ENTITIES, {}).get(Role.LEVEL.value) == level
        for entry in hass.config_entries.async_entries(DOMAIN)
    )


def disabled_entities(hass: HomeAssistant, entity_ids: list[str]) -> list[str]:
    """The entities Home Assistant has disabled, so they have no state."""
    registry = er.async_get(hass)
    return [
        entity_id
        for entity_id in entity_ids
        if (entry := registry.async_get(entity_id)) is not None and entry.disabled_by is not None
    ]


def enableable_entities(hass: HomeAssistant, entity_ids: list[str]) -> list[str]:
    """The disabled entities that enabling brings back: not those disabled with their device or config entry."""
    registry = er.async_get(hass)
    return [
        entity_id
        for entity_id in disabled_entities(hass, entity_ids)
        if (entry := registry.async_get(entity_id)) is not None and entry.disabled_by not in DISABLED_WITH_PARENT
    ]


def enable(hass: HomeAssistant, entity_id: str) -> bool:
    """Enable an entity. False when it was already enabled."""
    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if entry is None:
        raise ChargekeeperError("unknown_entity", f"{entity_id} is not in the entity registry.")
    if entry.disabled_by is None:
        return False
    if entry.disabled_by in DISABLED_WITH_PARENT:
        raise ChargekeeperError(
            "disabled_by_parent", f"{entity_id} is disabled with its {entry.disabled_by.value}. Enable that first."
        )
    registry.async_update_entity(entity_id, disabled_by=None)
    return True


def status(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """The car's settings and the state of each mapped entity."""
    disabled = set(disabled_entities(hass, list(car.entities.values())))
    entities: JsonObjectType = {}
    for role, entity_id in car.entities.items():
        state = hass.states.get(entity_id)
        entities[role.value] = {
            "entity_id": entity_id,
            "state": None if state is None else state.state,
            "enabled": entity_id not in disabled,
        }
    return {
        "name": car.name,
        "tag": car.tag,
        "usable_capacity_kwh": car.usable_capacity_kwh,
        "chemistry": car.chemistry.value,
        "chemistry_source": car.chemistry_source.value,
        "entities": entities,
        "tariff": None if car.tariff is None else car.tariff.to_json(),
    }


def enable_mapped_entity(hass: HomeAssistant, entity_id: str) -> JsonObjectType:
    """Enable an entity a car uses. Chargekeeper enables no other entity."""
    if not any(entity_id in car.entities.values() for car in cars(hass)):
        raise ChargekeeperError("not_mapped", f"No car uses {entity_id}, so Chargekeeper will not enable it.")
    changed = enable(hass, entity_id)
    return {
        "entity_id": entity_id,
        "enabled": True,
        "changed": changed,
        "message": (
            f"Home Assistant reloads the integration that owns it in about {RELOAD_AFTER_ENABLE_SECONDS} seconds."
            if changed
            else "It was already enabled."
        ),
    }


def set_chemistry(hass: HomeAssistant, car: Car, chemistry: Chemistry) -> JsonObjectType:
    """Set the car's chemistry, overriding what the VIN showed."""
    entry = hass.config_entries.async_get_known_entry(car.entry_id)
    if chemistry is car.chemistry:
        return status(hass, car)
    hass.config_entries.async_update_entry(
        entry,
        data={**entry.data, CONF_CHEMISTRY: chemistry.value, CONF_CHEMISTRY_SOURCE: ChemistrySource.OWNER.value},
    )
    return status(hass, Car.from_entry(entry))


def _recorder(hass: HomeAssistant, car: Car) -> Recorder:
    recorder: Recorder = hass.config_entries.async_get_known_entry(car.entry_id).runtime_data
    return recorder


def _history(hass: HomeAssistant, car: Car) -> History:
    return _recorder(hass, car).history


def _capacity_kwh(hass: HomeAssistant, car: Car) -> float:
    """The usable capacity the car's sessions show, or the capacity when new until they show one."""
    return usable_capacity_kwh(_history(hass, car).sessions) or car.usable_capacity_kwh


def _rounded(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def session_json(session: ChargeSession) -> JsonObjectType:
    """One charge session for the Owner. Wall energy and efficiency are only known at home."""
    current = session.current
    return {
        "started_at": session.started_at.isoformat(),
        "ended_at": session.ended_at.isoformat(),
        "location": session.location,
        "current": None if current is None else current.value,
        "level_before": session.level_before,
        "level_after": session.level_after,
        "energy_added_kwh": round(session.energy_added_kwh, 2),
        "wall_energy_kwh": _rounded(session.wall_energy_kwh, 2),
        "efficiency": _rounded(session.efficiency, 2),
        "capacity_kwh": _rounded(session.capacity_kwh, 1),
    }


def list_sessions(hass: HomeAssistant, car: Car, limit: int = DEFAULT_SESSIONS) -> JsonObjectType:
    """The car's most recent charge sessions, newest first, and the one in progress."""
    history = _history(hass, car)
    started = history.started
    return {
        "car": car.name,
        "in_progress": None
        if started is None
        else {
            "started_at": started.started_at.isoformat(),
            "level_before": started.level_before,
            "location": started.location,
        },
        "sessions": [session_json(session) for session in reversed(history.sessions[-limit:])],
    }


def health(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """The usable capacity recent sessions show, and the state of health it gives."""
    sessions = _history(hass, car).sessions
    capacity = usable_capacity_kwh(sessions)
    return {
        "car": car.name,
        "usable_capacity_kwh": _rounded(capacity, 1),
        "new_capacity_kwh": car.usable_capacity_kwh,
        "state_of_health_percent": None if capacity is None else round(capacity / car.usable_capacity_kwh * 100, 1),
        "sessions_used": min(HEALTH_SESSIONS, sum(session.capacity_kwh is not None for session in sessions)),
        "min_rise_percent": MIN_RISE_PERCENT,
    }


def sessions_csv(hass: HomeAssistant, car: Car) -> str:
    """Every charge session the car has, oldest first, as CSV."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=SESSION_FIELDS, lineterminator="\n")
    writer.writeheader()
    for session in _history(hass, car).sessions:
        writer.writerow(session_json(session))
    return out.getvalue()


def usage_profile(hass: HomeAssistant, car: Car) -> Profile:
    """What the last four complete weeks show about the car's use."""
    return profile(_recorder(hass, car).usage, dt_util.now(), _capacity_kwh(hass, car))


def usage(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """How the car is used: daily use, energy per km, departures by weekday and whether they are regular."""
    learned = usage_profile(hass, car)
    away = _recorder(hass, car).usage.away
    return {
        "car": car.name,
        "days_learned": learned.days_learned,
        "window_days": WINDOW_DAYS,
        "pattern": learned.pattern.value,
        "daily_use_p90_percent": _rounded(learned.daily_use_p90_percent, 1),
        "daily_use_p90_kwh": _rounded(learned.daily_use_p90_kwh, 1),
        "kwh_per_km": _rounded(learned.kwh_per_km, 3),
        "next_departure": None if learned.next_departure is None else learned.next_departure.isoformat(),
        "away_since": None if away is None else dt_util.as_local(away.left_at).isoformat(),
        "departures": {
            name: {
                "usual": None if weekday.usual is None else weekday.usual.strftime("%H:%M"),
                "departed_on": weekday.departures,
                "days": weekday.days,
                "spread_minutes": _rounded(weekday.spread_minutes, 0),
                "regular": weekday.regular,
            }
            for name, weekday in zip(WEEKDAYS, learned.weekdays, strict=True)
        },
    }


def trip_json(trip: Trip, capacity_kwh: float) -> JsonObjectType:
    """One trip as the Owner sees it, in local time."""
    return {
        "left_at": dt_util.as_local(trip.left_at).isoformat(),
        "returned_at": dt_util.as_local(trip.returned_at).isoformat(),
        "used_percent": _rounded(trip.used_percent, 1),
        "used_kwh": _rounded(trip.used_percent / 100 * capacity_kwh, 2),
        "km": _rounded(trip.km, 1),
    }


def trips_csv(hass: HomeAssistant, car: Car) -> str:
    """The car's trips in the last four weeks, oldest first, as CSV."""
    capacity = _capacity_kwh(hass, car)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=TRIP_FIELDS, lineterminator="\n")
    writer.writeheader()
    for trip in _recorder(hass, car).usage.trips:
        writer.writerow(trip_json(trip, capacity))
    return out.getvalue()


PRICE_HOURS = 24


def set_tariff(hass: HomeAssistant, car: Car, tariff: Tariff) -> JsonObjectType:
    """Set the tariff the car charges on."""
    for entity_id in tariff.price_entities:
        if hass.states.get(entity_id) is None:
            raise ChargekeeperError("unknown_entity", f"Home Assistant has no entity {entity_id}.")
    entry = hass.config_entries.async_get_known_entry(car.entry_id)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TARIFF: tariff.to_json()})
    return prices(hass, Car.from_entry(entry))


def price_slots(hass: HomeAssistant, car: Car, start: datetime, end: datetime) -> list[Slot]:
    """The car's prices from start to end, with no gaps."""
    if car.tariff is None:
        raise ChargekeeperError("no_tariff", f"{car.name} has no tariff yet. Set one with set_tariff.")
    tariff = car.tariff
    if not tariff.price_entities:
        return scheduled_slots(tariff, start, end, dt_util.get_default_time_zone())
    # A plain price sensor states the price now; Chargekeeper assumes it holds until a forecast says otherwise.
    price = tariff.price
    rates: list[Mapping[str, Any]] = []
    for entity_id in tariff.price_entities:
        if (state := hass.states.get(entity_id)) is None:
            continue
        if isinstance(listed := state.attributes.get(RATES_ATTRIBUTE), list):
            rates += [rate for rate in listed if isinstance(rate, Mapping)]
            continue
        try:
            price = float(state.state)
        except ValueError:
            continue
    return forecast_slots(rates, start, end, price)


def slot_json(slot: Slot) -> JsonObjectType:
    """One price slot in local time."""
    return {
        "start": dt_util.as_local(slot.start).isoformat(),
        "end": dt_util.as_local(slot.end).isoformat(),
        "price": slot.price,
    }


def prices(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """The car's tariff and its prices for the next day."""
    now = dt_util.now()
    slots = price_slots(hass, car, now, now + timedelta(hours=PRICE_HOURS))
    return {
        "car": car.name,
        "tariff": None if car.tariff is None else car.tariff.to_json(),
        "unit": "per kWh",
        "next_hours": PRICE_HOURS,
        "prices": [slot_json(slot) for slot in slots],
    }
