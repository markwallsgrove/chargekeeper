"""What the Owner can see and change, shared by the UI and the LLM tools."""

from collections.abc import Iterable, Mapping, Sequence
import csv
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import io
import logging
import math
from statistics import median
from typing import Any
import uuid

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_HOME, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.json import JsonObjectType, JsonValueType

from . import active, decisions, needs, notify, planner, readiness, solar
from .active import COMMAND_BUDGET, ChargeNow, Command
from .chemistry import Chemistry, ChemistrySource
from .const import (
    CHARGER_ROLES,
    CONF_CALENDARS,
    CONF_CAPACITY,
    CONF_CHEMISTRY,
    CONF_CHEMISTRY_SOURCE,
    CONF_ENTITIES,
    CONF_MODE,
    CONF_NAME,
    CONF_NEEDS,
    CONF_NOTIFY,
    CONF_SETTINGS,
    CONF_SOLAR,
    CONF_TAG,
    CONF_TARIFF,
    DOMAIN,
    ROLE_DOMAINS,
    Mode,
    Role,
)
from .decisions import Kind
from .mapping import ZAPTEC_DOMAIN
from .needs import Ignored, Manual, Need, Place
from .notify import Action, Button, Notice, Sent
from .planner import HORIZON, Charge, Comparison, Plan, PlanError, Reason, Situation
from .recorder import NO_VALUE, Recorder
from .sessions import HEALTH_SESSIONS, MIN_RISE_PERCENT, ChargeSession, History, usable_capacity_kwh
from .tariff import RATES_ATTRIBUTE, Slot, Tariff, TariffError, block_cost, forecast_slots, scheduled_slots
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

_LOGGER = logging.getLogger(__name__)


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
    # The Owner's planner settings. Settings left out follow the chemistry's defaults.
    settings: Mapping[str, Any] = field(default_factory=dict)
    # The calendars whose tagged events are needs, and the needs the Owner added.
    calendars: tuple[str, ...] = ()
    needs: tuple[Manual, ...] = ()
    mode: Mode = Mode.PASSIVE
    # The notify service that tells the Owner, such as notify.mobile_app_pixel. None sends nothing.
    notify: str | None = None
    # Where the solar forecast comes from: production forecast entries, such as one per roof face, or else a
    # weather entity whose cloud cover scales the surplus seen on clear days.
    forecast: tuple[str, ...] = ()
    weather: str | None = None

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
            settings=entry.data.get(CONF_SETTINGS, {}),
            calendars=tuple(entry.data.get(CONF_CALENDARS, ())),
            needs=tuple(Manual.from_json(need) for need in entry.data.get(CONF_NEEDS, ())),
            mode=Mode(entry.data.get(CONF_MODE, Mode.PASSIVE)),
            notify=entry.data.get(CONF_NOTIFY),
            forecast=tuple(entry.data.get(CONF_SOLAR, {}).get("forecast", ())),
            weather=entry.data.get(CONF_SOLAR, {}).get("weather"),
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
        "mode": car.mode.value,
        "notify": car.notify,
        "entities": entities,
        "tariff": None if car.tariff is None else car.tariff.to_json(),
        "settings": planner.settings(car.chemistry, car.settings).to_json(),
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


# A cell starting with one of these runs as a formula in a spreadsheet.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _csv(fields: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> str:
    """The rows as CSV, with text a spreadsheet would run as a formula quoted to stay text."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                key: f"'{value}" if isinstance(value, str) and value.startswith(FORMULA_STARTS) else value
                for key, value in row.items()
            }
        )
    return out.getvalue()


def sessions_csv(hass: HomeAssistant, car: Car) -> str:
    """Every charge session the car has, oldest first, as CSV."""
    return _csv(SESSION_FIELDS, (session_json(session) for session in _history(hass, car).sessions))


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
    return _csv(TRIP_FIELDS, (trip_json(trip, capacity) for trip in _recorder(hass, car).usage.trips))


DEFAULT_DECISIONS = 100
DECISION_FIELDS = ["seq", "at", "last_at", "repeats", "kind", "summary", "detail"]


def _decisions(
    hass: HomeAssistant, car: Car, since: datetime | None, until: datetime | None, kind: Kind | None
) -> list[decisions.Entry]:
    return [
        entry
        for entry in _recorder(hass, car).decisions.entries
        if (since is None or (entry.last_at or entry.at) >= since)
        and (until is None or entry.at < until)
        and (kind is None or entry.kind is kind)
    ]


def _aware(at: datetime | None) -> datetime | None:
    if at is None or at.tzinfo is not None:
        return at
    return at.replace(tzinfo=dt_util.get_default_time_zone())


def list_decisions(
    hass: HomeAssistant,
    car: Car,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    kind: Kind | None = None,
    limit: int = DEFAULT_DECISIONS,
) -> JsonObjectType:
    """The decision log, newest first: plans, actions, commands held back and outcomes. A time with no zone is local."""
    found = _decisions(hass, car, _aware(since), _aware(until), kind)
    return {
        "car": car.name,
        "total": len(found),
        "decisions": [entry.to_json() for entry in reversed(found[-limit:])],
    }


def review_decisions(hass: HomeAssistant, car: Car, days: int) -> JsonObjectType:
    """How the decisions of the last days turned out: needs met and missed, cost, hours outside the band."""
    now = dt_util.now()
    chosen = planner.settings(car.chemistry, car.settings)
    found = decisions.review(_recorder(hass, car).decisions.entries, now - timedelta(days=days), now)
    return {
        "car": car.name,
        "days": days,
        "band_high": chosen.band_high,
        "reserve_floor": chosen.reserve_floor,
        "budget": COMMAND_BUDGET,
        **found.to_json(),
    }


def decisions_csv(hass: HomeAssistant, car: Car) -> str:
    """The decision log, oldest first, as CSV."""
    return _csv(DECISION_FIELDS, (entry.to_json() for entry in _recorder(hass, car).decisions.entries))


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
    rates, price = _entity_prices(hass, tariff)
    return forecast_slots(rates, start, end, price)


def _entity_prices(hass: HomeAssistant, tariff: Tariff) -> tuple[list[Mapping[str, Any]], float]:
    """The rates the price entities list, and the price outside them."""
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
    return rates, price


def _past_slots(hass: HomeAssistant, car: Car, start: datetime, end: datetime) -> list[Slot] | None:
    """The prices from start to end as they were. None when the price entities' rates leave a gap.

    A price sensor states the price now, which says nothing of the price earlier.
    """
    if car.tariff is None or not car.tariff.price_entities:
        return price_slots(hass, car, start, end)
    rates, _ = _entity_prices(hass, car.tariff)
    slots = forecast_slots(rates, start, end, math.nan)
    return None if any(math.isnan(slot.price) for slot in slots) else slots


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


# Until the car's own home sessions show them: 32 A on one phase, and about a tenth lost from the wall to the battery.
DEFAULT_POWER_KW = 7.0
DEFAULT_EFFICIENCY = 0.9
COMPARISON_DAYS = 7


def set_settings(hass: HomeAssistant, car: Car, changes: Mapping[str, Any], *, reset: bool = False) -> JsonObjectType:
    """Change the car's planner settings, or reset them to the chemistry's defaults first."""
    overrides = {**({} if reset else car.settings), **changes}
    try:
        planner.settings(car.chemistry, overrides)
    except PlanError as error:
        raise ChargekeeperError("bad_settings", str(error)) from error
    entry = hass.config_entries.async_get_known_entry(car.entry_id)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_SETTINGS: overrides})
    car = Car.from_entry(entry)
    return {
        "car": car.name,
        "settings": planner.settings(car.chemistry, car.settings).to_json(),
        "defaults": planner.DEFAULTS[car.chemistry].to_json(),
    }


def current_plan(hass: HomeAssistant, car: Car) -> Plan:
    """The car's plan now. Each plan from a reported level joins the shadow log, as Passive mode only plans.

    Until the car reports its level, as after a restart while it sleeps, the plan assumes the last level seen.
    """
    return _plan_from(hass, car)[0]


def _plan_from(hass: HomeAssistant, car: Car) -> tuple[Plan, float]:
    """The car's plan now and the level it starts from."""
    state = hass.states.get(car.entities[Role.LEVEL])
    seen_at = None
    try:
        level = float(state.state)  # type: ignore[union-attr]
    except AttributeError, ValueError:
        if not (levels := _recorder(hass, car).levels):
            raise ChargekeeperError("no_level", f"{car.name}'s charge level is unknown, so there is no plan.") from None
        seen_at, level = levels[-1]
    now = dt_util.now()
    sessions = _history(hass, car).sessions
    home = [session for session in sessions if session.at_home][-HEALTH_SESSIONS:]
    rates = [
        session.energy_added_kwh / hours
        for session in home
        if (hours := (session.ended_at - session.started_at).total_seconds() / 3600) > 0
        and session.energy_added_kwh > 0
    ]
    efficiencies = [efficiency for session in home if (efficiency := session.efficiency) is not None]
    capacity_kwh = _capacity_kwh(hass, car)
    power_kw = median(rates) if rates else DEFAULT_POWER_KW
    situation = Situation(
        now=now,
        tz=dt_util.get_default_time_zone(),
        level=level,
        capacity_kwh=capacity_kwh,
        power_kw=power_kw,
        efficiency=median(efficiencies) if efficiencies else DEFAULT_EFFICIENCY,
        settings=planner.settings(car.chemistry, car.settings),
        profile=usage_profile(hass, car),
        last_full=planner.last_full(sessions),
        slots=None if car.tariff is None else price_slots(hass, car, now, now + HORIZON + timedelta(days=1)),
        events=[
            planner.Need(ready_by=need.ready_by, level=need.level, reason=Reason.EVENT, label=need.label, key=need.id)
            for need in event_needs(hass, car)[0]
        ],
        skipped=frozenset(_skipped(hass, car)),
        sun=_recorder(hass, car).sun if Role.GRID_EXPORT in car.entities else (),
        export_price=None if car.tariff is None else car.tariff.export_price,
        level_seen_at=seen_at,
        calibration_buffer=decisions.calibration_buffer(
            _recorder(hass, car).decisions.entries, power_kw=power_kw, capacity_kwh=capacity_kwh
        ),
        running=planner.running(_recorder(hass, car).shadow, now),
    )
    result = planner.plan(situation)
    if seen_at is None:
        _recorder(hass, car).record_plan(result)
    return result, level


def _logged_plan(hass: HomeAssistant, car: Car) -> Plan:
    """The car's plan now, logged as a decision: the needs it plans for wait to be scored."""
    result, level = _plan_from(hass, car)
    log = _recorder(hass, car).decisions
    now = dt_util.now()
    log.add(decisions.plan_draft(result, level, log.last(Kind.PLAN)), now)
    log.set_watch(decisions.rewatch(log.watch, result, now))
    return result


def record_shadow_plan(hass: HomeAssistant, car: Car) -> None:
    """Plan again and record it, when the car's states or the hour change."""
    try:
        _logged_plan(hass, car)
    except ChargekeeperError:
        return


def _local(at: datetime | None) -> str | None:
    return None if at is None else dt_util.as_local(at).isoformat()


def charge_json(charge: Charge) -> JsonObjectType:
    """One planned charge in local time."""
    return {
        "start": _local(charge.start),
        "end": _local(charge.end),
        "level_from": round(charge.level_from, 1),
        "level_to": round(charge.level_to, 1),
        "energy_kwh": round(charge.energy_kwh, 2),
        "cost": _rounded(charge.cost, 2),
        "for": charge.label,
        "need": charge.need,
        "short": charge.short,
        "solar": charge.solar,
    }


def comparison_json(comparison: Comparison) -> JsonObjectType:
    """One day of the shadow plan against what the car did."""
    return {
        "day": comparison.day.isoformat(),
        "planned_kwh": round(comparison.planned_kwh, 2),
        "planned_cost": _rounded(comparison.planned_cost, 2),
        "planned_level": round(comparison.planned_level, 1),
        "actual_kwh": round(comparison.actual_kwh, 2),
        "actual_level": comparison.actual_level,
    }


def _charge_limit(hass: HomeAssistant, car: Car) -> str | None:
    if Role.CHARGE_LIMIT not in car.entities or (state := hass.states.get(car.entities[Role.CHARGE_LIMIT])) is None:
        return None
    return state.state


def _passive(hass: HomeAssistant, car: Car) -> str:
    limit = _charge_limit(hass, car)
    follows = "its own limit" if limit is None else f"its own limit ({limit}%)"
    return f"Passive mode: Chargekeeper only plans and records each plan. The car still follows {follows}."


def _active(hass: HomeAssistant, car: Car) -> str:
    how = "at the charger" if Role.CHARGER_SWITCH in car.entities else "with the car's charging switch"
    used = commands_today(hass, car)["used"]
    return (
        f"Active mode: Chargekeeper sets the charge limit and starts and stops charging {how}. It only sends the "
        f"car a command while the car is online, so it never wakes it. {used} of {COMMAND_BUDGET} Tesla commands "
        "used today."
    )


def plan(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """The car's plan for the next week, and how the shadow plan compared with what the car did."""
    result = current_plan(hass, car)
    now = dt_util.now()
    comparisons = planner.compare(_recorder(hass, car).shadow, _history(hass, car).sessions, now, result.tz)
    recent = [c for c in comparisons if c.day > now.date() - timedelta(days=COMPARISON_DAYS)]
    return {
        "car": car.name,
        "mode": car.mode.value,
        "planned_at": _local(result.planned_at),
        "level": result.forecast[0][1],
        "level_seen_at": _local(result.level_seen_at),
        "charge_limit": _charge_limit(hass, car),
        "pattern": result.pattern.value,
        "ready_level": round(result.ready_level, 1),
        "margin_percent": round(result.margin, 1),
        "settings": result.settings.to_json(),
        "calibration_due": _local(result.calibration_due),
        "calibration_replaced_by": None if (by := result.calibration_replaced_by) is None else by.label,
        "calibration_buffer_minutes": round(result.calibration_buffer.total_seconds() / 60),
        "unit": "per kWh",
        "needs": [planned_need_json(need) for need in result.needs],
        "skipped": [*sorted(_skipped(hass, car))],
        "charges": [charge_json(charge) for charge in result.charges],
        "forecast": [{"at": _local(at), "level": round(level, 1)} for at, level in result.forecast],
        "shadow": [comparison_json(comparison) for comparison in recent],
        "charge_now": charge_now_json(_recorder(hass, car).charge_now),
        "commands_today": commands_today(hass, car),
        "readiness": readiness_json(hass, car),
    }


def explain_plan(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """Why the car's plan is what it is, step by step: the same text the UI shows."""
    result = current_plan(hass, car)
    steps: list[JsonValueType] = [{"title": step.title, "text": step.text} for step in planner.explain(result)]
    if car.mode is Mode.ACTIVE:
        steps.append({"title": "Active mode", "text": _active(hass, car)})
    else:
        steps.append({"title": "Passive mode", "text": _passive(hass, car)})
    return {
        "car": car.name,
        "planned_at": _local(result.planned_at),
        "replans": "when the prices, the charge level, the car's use, the solar forecast or the hour change",
        "steps": steps,
    }


def planned_need_json(need: planner.Need) -> JsonObjectType:
    """One need the plan meets, with the key that skips it."""
    return {
        "key": need.key,
        "reason": need.reason.value,
        "label": need.label,
        "ready_by": _local(need.ready_by),
        "level": round(need.level, 1),
    }


def _context(hass: HomeAssistant, car: Car) -> needs.Context:
    chosen = planner.settings(car.chemistry, car.settings)
    return needs.Context(
        now=dt_util.now(),
        tz=dt_util.get_default_time_zone(),
        tag=car.tag,
        only_car=len(cars(hass)) == 1,
        ready_before=chosen.ready_before,
        reserve_floor=chosen.reserve_floor,
        capacity_kwh=_capacity_kwh(hass, car),
        learned=usage_profile(hass, car).season_kwh_per_km,
        home=Place(hass.config.latitude, hass.config.longitude),
        places=_recorder(hass, car).places,
    )


def event_needs(hass: HomeAssistant, car: Car) -> tuple[tuple[Need, ...], tuple[Ignored, ...]]:
    """The needs from the car's watched calendars and the Owner, and the tagged events that give none."""
    return needs.needs(_context(hass, car), _recorder(hass, car).events, car.needs)


def need_json(need: Need) -> JsonObjectType:
    """One need in local time."""
    return {
        "id": need.id,
        "source": need.source.value,
        "label": need.label,
        "at": _local(need.at),
        "ready_by": _local(need.ready_by),
        "level": round(need.level, 1),
        "basis": need.basis,
    }


def list_needs(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """The car's needs for the next two weeks, where they come from, and how a trip becomes a level."""
    context = _context(hass, car)
    found, ignored = event_needs(hass, car)
    return {
        "car": car.name,
        "tag": car.tag,
        "calendars": list(car.calendars),
        "kwh_per_km": round(needs.kwh_per_km(context.learned, context.now.date()), 3),
        "winter_factor": round(needs.winter_factor(context.learned), 2),
        "needs": [need_json(need) for need in found],
        "ignored": [{"label": event.label, "at": _local(event.at), "reason": event.reason} for event in ignored],
    }


def set_calendars(hass: HomeAssistant, car: Car, calendars: list[str]) -> JsonObjectType:
    """Watch these calendars for events with the car tag, and read them now."""
    unknown = [
        entity_id for entity_id in calendars if not entity_id.startswith("calendar.") or not hass.states.get(entity_id)
    ]
    if unknown:
        raise ChargekeeperError("unknown_calendar", f"No calendar is called {', '.join(unknown)}.")
    entry = hass.config_entries.async_get_known_entry(car.entry_id)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_CALENDARS: calendars})
    hass.async_create_task(_recorder(hass, car).async_refresh_calendars(calendars))
    return {"car": car.name, "tag": car.tag, "calendars": list[JsonValueType](calendars)}


def add_need(
    hass: HomeAssistant, car: Car, at: datetime, *, level: float | None, km: float | None, label: str | None
) -> JsonObjectType:
    """Add a need: a level, a trip or else a full battery, by a time. Says if it replaces the calibration charge."""
    if level is not None and km is not None:
        raise ChargekeeperError("level_or_trip", "Give a level or a trip, not both.")
    if at.tzinfo is None:
        at = at.replace(tzinfo=dt_util.get_default_time_zone())
    if at <= dt_util.now():
        raise ChargekeeperError("past_need", "A need must be in the future.")
    manual = Manual(id=f"need-{uuid.uuid4().hex[:8]}", at=at, label=label or "Added need", level=level, km=km)
    entry = hass.config_entries.async_get_known_entry(car.entry_id)
    stored = [need.to_json() for need in car.needs if need.at > dt_util.now()]
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_NEEDS: [*stored, manual.to_json()]})
    car = Car.from_entry(entry)
    need = next(need for need in event_needs(hass, car)[0] if need.id == manual.id)
    try:
        replaced = current_plan(hass, car).calibration_replaced_by
    except ChargekeeperError:
        replaced = None
    replaces = replaced is not None and (replaced.label, replaced.ready_by) == (need.label, need.ready_by)
    return {"car": car.name, "need": need_json(need), "replaces_calibration": replaces}


def remove_need(hass: HomeAssistant, car: Car, need_id: str) -> JsonObjectType:
    """Remove a need the Owner added. A calendar need goes when its event changes."""
    if need_id.startswith("cal-"):
        raise ChargekeeperError("calendar_need", "That need comes from the calendar: change or delete the event there.")
    if not any(need.id == need_id for need in car.needs):
        raise ChargekeeperError("unknown_need", f"{car.name} has no need {need_id}.")
    entry = hass.config_entries.async_get_known_entry(car.entry_id)
    kept = [need.to_json() for need in car.needs if need.id != need_id]
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_NEEDS: kept})
    return {"car": car.name, "removed": need_id}


def charge_now_json(charge_now: ChargeNow | None) -> JsonObjectType | None:
    """The Owner's override, in local time."""
    if charge_now is None:
        return None
    return {"level": round(charge_now.level, 1), "since": _local(charge_now.since)}


def commands_today(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """The Tesla commands Active mode sent today, against the daily budget."""
    return {"used": _recorder(hass, car).budget.used(dt_util.now().date()), "budget": COMMAND_BUDGET}


def _readiness(hass: HomeAssistant, car: Car) -> tuple[int, readiness.Readiness, float]:
    """The days learned, the readiness report and the top of the health band."""
    recorder = _recorder(hass, car)
    chosen = planner.settings(car.chemistry, car.settings)
    report = readiness.readiness(
        recorder.levels,
        recorder.shadow,
        _history(hass, car).sessions,
        recorder.usage.trips,
        reserve_floor=chosen.reserve_floor,
        band_high=chosen.band_high,
        tz=dt_util.get_default_time_zone(),
    )
    return usage_profile(hass, car).days_learned, report, chosen.band_high


def readiness_json(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """How the car would have done on the shadow plan over the logged days, and whether it is ready for Active."""
    learned, report, band_high = _readiness(hass, car)
    return {
        "days_learned": learned,
        "window_days": WINDOW_DAYS,
        "ready_for_active": learned >= WINDOW_DAYS,
        "days": report.days,
        "ready_days": report.ready_days,
        "hours_above_band": report.hours_above,
        "planned_hours_above_band": report.planned_hours_above,
        "less_time_above_band_percent": _rounded(report.less_time_above, 0),
        "summary": readiness.summary(car.name, learned, WINDOW_DAYS, report, band_high),
    }


def set_mode(hass: HomeAssistant, car: Car, mode: Mode, *, confirm: bool = False) -> JsonObjectType:
    """Switch between Passive and Active. Active asks the Owner to confirm first, as it then charges the car."""
    if mode is Mode.ACTIVE and car.mode is Mode.PASSIVE and not confirm:
        report = readiness_json(hass, car)
        anyway = "" if report["ready_for_active"] else " anyway"
        return {
            "car": car.name,
            "mode": car.mode.value,
            "confirm_needed": True,
            "question": (
                f"{report['summary']} In Active mode Chargekeeper changes the charge limit and starts and stops "
                f"charging. Switch{anyway}?"
            ),
        }
    if mode is not car.mode:
        entry = hass.config_entries.async_get_known_entry(car.entry_id)
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_MODE: mode.value})
        if mode is Mode.PASSIVE:
            _recorder(hass, car).set_charge_now(None)
            _recorder(hass, car).record_limit(None)
            hass.async_create_task(hand_back(hass, car))
        else:
            hass.async_create_task(drive(hass, Car.from_entry(entry)))
    return {"car": car.name, "mode": mode.value, "confirm_needed": False}


def charge_now(hass: HomeAssistant, car: Car, level: float | None, *, cancel: bool = False) -> JsonObjectType:
    """Charge now to a level, by default the top of the health band, until it is reached or the car is unplugged."""
    if car.mode is not Mode.ACTIVE:
        raise ChargekeeperError(
            "passive_mode",
            f"{car.name} is in Passive mode, so Chargekeeper does not charge it. Switch to Active first.",
        )
    recorder = _recorder(hass, car)
    if cancel:
        recorder.set_charge_now(None)
        message = f"Stopped charging now. {car.name} follows its plan again."
    else:
        chosen = planner.settings(car.chemistry, car.settings).band_high if level is None else level
        recorder.set_charge_now(ChargeNow(level=chosen, since=dt_util.now()))
        message = f"Charging to {chosen:g}% now. The plan takes over when {car.name} reaches it or is unplugged."
    hass.async_create_task(drive(hass, car))
    return {"car": car.name, "charge_now": charge_now_json(recorder.charge_now), "message": message}


def _reading(hass: HomeAssistant, car: Car) -> active.Reading:
    def value(role: Role) -> str | None:
        if role not in car.entities or (state := hass.states.get(car.entities[role])) is None:
            return None
        return None if state.state in NO_VALUE else state.state

    def number(role: Role) -> float | None:
        return None if (found := value(role)) is None else float(found)

    def switch(role: Role) -> bool | None:
        return None if (found := value(role)) is None else found == STATE_ON

    control = car.entities.get(Role.CURRENT_CONTROL)
    state = None if control is None else hass.states.get(control)
    most = None if state is None else state.attributes.get("max")
    now = dt_util.now()
    return active.Reading(
        now=now,
        today=now.date(),
        level=number(Role.LEVEL),
        plugged_in=value(Role.PLUGGED_IN) == STATE_ON,
        home=value(Role.LOCATION) == STATE_HOME,
        online=value(Role.ONLINE) == STATE_ON,
        limit=number(Role.CHARGE_LIMIT),
        with_charger=Role.CHARGER_SWITCH in car.entities,
        charger_on=switch(Role.CHARGER_SWITCH),
        car_switch_on=switch(Role.CHARGE_SWITCH),
        current=number(Role.CURRENT_CONTROL),
        max_current=None if most is None else int(most),
        current_on_car=_current_on_car(hass, car),
    )


def _current_on_car(hass: HomeAssistant, car: Car) -> bool:
    """A charger's current needs no car command. The car's own does, and only while the car is online."""
    if (control := car.entities.get(Role.CURRENT_CONTROL)) is None:
        return False
    entry = er.async_get(hass).async_get(control)
    return entry is None or entry.platform != ZAPTEC_DOMAIN


async def _send(hass: HomeAssistant, car: Car, commands: list[Command]) -> list[tuple[Command, str | None]]:
    """Send each command, and say how each went: None when it worked, otherwise the error."""
    recorder = _recorder(hass, car)
    results: list[tuple[Command, str | None]] = []
    for command in commands:
        entity_id = car.entities[command.role]
        if command.role in {Role.CHARGE_LIMIT, Role.CURRENT_CONTROL}:
            domain, name, data = "number", "set_value", {"value": command.value}
        else:
            domain, name, data = "switch", "turn_on" if command.value else "turn_off", {}
        try:
            await hass.services.async_call(domain, name, {"entity_id": entity_id, **data}, blocking=True)
        except HomeAssistantError as err:
            # Counted all the same: the budget is for commands sent, not commands that worked.
            _LOGGER.warning("%s could not %s %s: %s", car.name, name, entity_id, err)
            results.append((command, str(err)))
        else:
            results.append((command, None))
    recorder.record_commands(recorder.budget)
    return results


async def drive(hass: HomeAssistant, car: Car) -> None:
    """In Active mode, bring the car and the charger to the plan. Passive mode never writes to either."""
    recorder = _recorder(hass, car)
    async with recorder.driving:
        # The mode as it is now: the Owner may have switched to Passive since this run was asked for.
        car = Car.from_entry(hass.config_entries.async_get_known_entry(car.entry_id))
        if car.mode is not Mode.ACTIVE:
            return
        try:
            result = _logged_plan(hass, car)
        except ChargekeeperError:
            return
        # An assumed level may be stale: wait for the car to report before acting on it.
        if result.level_seen_at is not None:
            recorder.decisions.add(decisions.waiting_draft(result.level_seen_at, result.tz), dt_util.now())
            return
        reading = _reading(hass, car)
        # A limit the Owner set on the car charges the car to it, then the plan puts its own limit back.
        if (owner := active.owner_limit(reading, recorder.limit_seen)) is not None:
            recorder.set_charge_now(ChargeNow(level=owner, since=reading.now))
        if reading.limit is not None:
            recorder.record_limit(reading.limit)
        if active.finished(reading, recorder.charge_now):
            recorder.set_charge_now(None)
        following = _solar(hass, car, result, reading)
        if following is not None:
            recorder.record_follow(following.want.follow)
        decision = active.decide(
            reading, result.charges, recorder.charge_now, result.settings.band_high, recorder.budget, solar=following
        )
        sent = list(decision.sent)
        results = []
        if sent:
            # Spent before the commands go out, so a second run cannot send them again.
            recorder.budget = active.spent(recorder.budget, sent, reading)
            results = await _send(hass, car, sent)
        for command, error in results:
            if command.role is Role.CHARGE_LIMIT and error is None:
                recorder.record_limit(command.value)
        if (draft := decisions.act_draft(decision, results, reading.level, result.tz)) is not None:
            recorder.decisions.add(draft, dt_util.now())


# Days scored at most, after a restart that missed some.
SCORE_DAYS = 7
CAR_ROLES = frozenset({Role.CHARGE_LIMIT, Role.CHARGE_SWITCH})


def _level_now(hass: HomeAssistant, car: Car) -> float | None:
    """The level the car reports, or the last level logged while it sleeps."""
    state = hass.states.get(car.entities[Role.LEVEL])
    try:
        return float(state.state)  # type: ignore[union-attr]
    except AttributeError, ValueError:
        levels = _recorder(hass, car).levels
        return levels[-1][1] if levels else None


def score_decisions(hass: HomeAssistant, car: Car) -> None:
    """Score each need whose time has come, and each whole day not scored yet. In both modes."""
    log = _recorder(hass, car).decisions
    now = dt_util.now()
    tz = dt_util.get_default_time_zone()
    drafts, watch = decisions.score(log.watch, now, _level_now(hass, car), tz)
    for draft in drafts:
        log.add(draft, now)
    if drafts:
        log.set_watch(watch)
    yesterday = now.date() - timedelta(days=1)
    day = max(
        yesterday - timedelta(days=SCORE_DAYS - 1),
        (log.scored_through or yesterday - timedelta(days=1)) + timedelta(days=1),
    )
    chosen = planner.settings(car.chemistry, car.settings)
    while day <= yesterday:
        log.add(
            decisions.day_draft(_day(hass, car, day), band_high=chosen.band_high, reserve_floor=chosen.reserve_floor),
            now,
        )
        log.set_scored_through(day)
        day += timedelta(days=1)


def _day(hass: HomeAssistant, car: Car, day: date) -> decisions.Day:
    """How one local day's charging turned out."""
    recorder = _recorder(hass, car)
    tz = dt_util.get_default_time_zone()
    start = datetime.combine(day, time(), tz)
    end = start + timedelta(days=1)
    home = [s for s in _history(hass, car).sessions if s.at_home and s.ended_at.astimezone(tz).date() == day]
    planned = next((c for c in planner.compare(recorder.shadow, home, end, tz) if c.day == day), None)
    chosen = planner.settings(car.chemistry, car.settings)
    levels = [level for at, level in recorder.levels if start <= at < end]
    car_roles = CAR_ROLES | ({Role.CURRENT_CONTROL} if _current_on_car(hass, car) else set())
    entries = [entry for entry in recorder.decisions.entries if start <= entry.at < end]
    return decisions.Day(
        day=day,
        home_kwh=sum(session.energy_added_kwh for session in home),
        planned_kwh=None if planned is None else planned.planned_kwh,
        cost=_cost(hass, car, home),
        planned_cost=None if planned is None else planned.planned_cost,
        hours_above=sum(level > chosen.band_high for level in levels),
        hours_below=sum(level < chosen.reserve_floor for level in levels),
        commands=decisions.commands_sent(entries, frozenset(car_roles)),
    )


def _cost(hass: HomeAssistant, car: Car, home: list[ChargeSession]) -> float | None:
    """What the home sessions cost at the tariff's prices, the wall energy spread over each. None when unknown."""
    total = 0.0
    for session in home:
        hours = (session.ended_at - session.started_at).total_seconds() / 3600
        if (wall := session.wall_energy_kwh) is None or hours <= 0:
            return None
        try:
            if (slots := _past_slots(hass, car, session.started_at, session.ended_at)) is None:
                return None
            total += block_cost(slots, session.started_at, session.ended_at, wall / hours)
        except ChargekeeperError, TariffError:
            return None
    return total


def _export_w(hass: HomeAssistant, car: Car) -> float | None:
    if Role.GRID_EXPORT not in car.entities or (state := hass.states.get(car.entities[Role.GRID_EXPORT])) is None:
        return None
    try:
        return float(state.state)
    except ValueError:
        return None


def _charging_amps(reading: active.Reading) -> float | None:
    """The current the car charges at, or None while Chargekeeper has it stopped."""
    on = reading.charger_on if reading.with_charger else reading.car_switch_on
    return reading.current if on else None


def _solar(hass: HomeAssistant, car: Car, result: Plan, reading: active.Reading) -> active.Solar | None:
    """What following export wants now, when solar is on, the grid export is known and the car can take it."""
    export = _export_w(hass, car)
    chosen = result.settings
    if not chosen.solar or export is None or reading.max_current is None or not (reading.plugged_in and reading.home):
        return None
    rules = solar.Rules(
        start_w=chosen.solar_start_w, start_after=chosen.solar_start_after, import_w=chosen.solar_import_w
    )
    want = solar.follow(
        reading.now,
        export,
        _charging_amps(reading),
        max_amps=reading.max_current,
        rules=rules,
        remembered=_recorder(hass, car).follow,
    )
    # Up to the band, or higher while a solar charge for a need runs.
    levels = [charge.level_to for charge in result.charges if charge.solar and charge.start <= reading.now < charge.end]
    return active.Solar(level=max([chosen.band_high, *levels]), want=want)


def sample_surplus(hass: HomeAssistant, car: Car) -> None:
    """Keep the surplus seen now, from which a weather forecast learns the clear sky. In both modes."""
    if (export := _export_w(hass, car)) is None:
        return
    spare = solar.spare_w(export, _charging_amps(_reading(hass, car)))
    _recorder(hass, car).record_surplus(dt_util.now(), max(0.0, spare) / 1000)


async def hand_back(hass: HomeAssistant, car: Car) -> None:
    """On the switch to Passive, let the car charge again if Active mode had paused it. The limit stays as it is."""
    reading = _reading(hass, car)
    if not (reading.plugged_in and reading.home):
        return
    if reading.with_charger:
        if reading.charger_on is not False:
            return
        sent = [Command(Role.CHARGER_SWITCH, True)]
    elif (
        reading.online
        and reading.car_switch_on is False
        and _recorder(hass, car).budget.used(reading.today) < COMMAND_BUDGET
    ):
        sent = [Command(Role.CHARGE_SWITCH, True)]
    else:
        return
    recorder = _recorder(hass, car)
    async with recorder.driving:
        recorder.budget = active.spent(recorder.budget, sent, reading)
        results = await _send(hass, car, sent)
        recorder.decisions.add(decisions.hand_back_draft(results), dt_util.now())


def set_solar(
    hass: HomeAssistant, car: Car, forecast: list[str], weather: str | None, *, grid_export: str | None = None
) -> JsonObjectType:
    """Take the solar forecast from these production forecast entries, or else from the weather, and read it now.

    A grid export sensor, when given, is mapped too: spare solar is followed from it.
    """
    for entry_id in forecast:
        if hass.config_entries.async_get_entry(entry_id) is None:
            raise ChargekeeperError("unknown_forecast", f"Home Assistant has no integration entry {entry_id}.")
    if weather is not None and (not weather.startswith("weather.") or hass.states.get(weather) is None):
        raise ChargekeeperError("unknown_entity", f"Home Assistant has no weather entity {weather}.")
    if grid_export is not None and (not grid_export.startswith("sensor.") or hass.states.get(grid_export) is None):
        raise ChargekeeperError("unknown_entity", f"Home Assistant has no sensor {grid_export}.")
    entry = hass.config_entries.async_get_known_entry(car.entry_id)
    chosen = {"forecast": forecast, "weather": weather}
    entities = {**entry.data[CONF_ENTITIES]} | ({} if grid_export is None else {Role.GRID_EXPORT.value: grid_export})
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_SOLAR: chosen, CONF_ENTITIES: entities})
    car = Car.from_entry(entry)
    hass.async_create_task(_recorder(hass, car).async_refresh_sun(car.forecast, car.weather))
    return solar_status(hass, car)


def set_charger(hass: HomeAssistant, car: Car, entities: Mapping[Role, str]) -> JsonObjectType:
    """Map the charger's entities and the home's grid export: each charger role takes the entity given, or none.

    The car reloads to watch them. Its own entities and its data stay.
    """
    registry = er.async_get(hass)
    for role, entity_id in entities.items():
        known = hass.states.get(entity_id) is not None or registry.async_get(entity_id) is not None
        if entity_id.split(".")[0] not in ROLE_DOMAINS[role] or not known:
            raise ChargekeeperError("unknown_entity", f"Home Assistant has no {ROLE_DOMAINS[role][0]} {entity_id}.")
    mapped = {role: entity_id for role, entity_id in car.entities.items() if role not in CHARGER_ROLES} | {**entities}
    if len(set(mapped.values())) < len(mapped):
        raise ChargekeeperError("entity_reused", "Each role needs a different entity.")
    entry = hass.config_entries.async_get_known_entry(car.entry_id)
    data = {role.value: entity_id for role, entity_id in mapped.items()}
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_ENTITIES: data})
    hass.config_entries.async_schedule_reload(entry.entry_id)
    return {"car": car.name, **{role.value: mapped.get(role) for role in CHARGER_ROLES}}


def solar_status(hass: HomeAssistant, car: Car) -> JsonObjectType:
    """Where the solar forecast comes from, the surplus it gives each hour and what following export does now."""
    recorder = _recorder(hass, car)
    chosen = planner.settings(car.chemistry, car.settings)
    follow = recorder.follow
    sources: list[JsonValueType] = []
    for entry_id in car.forecast:
        found = hass.config_entries.async_get_entry(entry_id)
        sources.append({"entry_id": entry_id, "title": None if found is None else found.title})
    return {
        "car": car.name,
        "on": chosen.solar,
        "grid_export": car.entities.get(Role.GRID_EXPORT),
        "export_w": _export_w(hass, car),
        "forecast": sources,
        "weather": car.weather,
        "learned_hours": len(recorder.samples),
        "sun": [{"start": _local(sun.start), "kwh": round(sun.kwh, 2)} for sun in recorder.sun],
        "surplus_since": _local(follow.above_since),
        "low_since": _local(follow.low_since),
    }


def _skipped(hass: HomeAssistant, car: Car) -> dict[str, datetime]:
    """The needs the Owner said the car will not drive for, until they pass."""
    now = dt_util.now()
    return {key: until for key, until in _recorder(hass, car).skipped.items() if until > now}


def set_notify(hass: HomeAssistant, car: Car, service: str | None) -> JsonObjectType:
    """Tell the Owner through this notify service, such as notify.mobile_app_pixel. None stops notifications."""
    if service is not None:
        name = service.removeprefix("notify.")
        if not hass.services.has_service("notify", name):
            raise ChargekeeperError("unknown_notify", f"No notify service is called notify.{name}.")
        service = f"notify.{name}"
    entry = hass.config_entries.async_get_known_entry(car.entry_id)
    data = {key: value for key, value in entry.data.items() if key != CONF_NOTIFY}
    hass.config_entries.async_update_entry(entry, data=data if service is None else {**data, CONF_NOTIFY: service})
    return {"car": car.name, "notify": service}


def notices(hass: HomeAssistant, car: Car) -> list[Notice]:
    """What the Owner should hear about now, sent or not."""
    now, tz = dt_util.now(), dt_util.get_default_time_zone()
    found: list[Notice] = []
    if (result := _reported_plan(hass, car)) is not None:
        reading = _reading(hass, car)
        reminder = notify.plug_in(
            car.name,
            result.charges,
            level=result.forecast[0][1],
            plugged_in=reading.plugged_in,
            home=reading.home,
            now=now,
            tz=tz,
        )
        found.extend([] if reminder is None else [reminder])
        found.extend(_conflicts(hass, car, result, now))
        short = notify.sun_short(car.name, _recorder(hass, car).shadow, result.charges, now=now, tz=tz)
        found.extend([] if short is None else [short])
    if not any(_told_by(other, car) for other in cars(hass)):
        found.extend(notify.ambiguous(event_needs(hass, car)[1], [other.tag for other in cars(hass)], tz))
    learned, report, band_high = _readiness(hass, car)
    if car.mode is Mode.PASSIVE and learned >= WINDOW_DAYS:
        found.append(notify.ready(car.name, readiness.outcome(learned, report, band_high)))
    return found


def _reported_plan(hass: HomeAssistant, car: Car) -> Plan | None:
    """The car's plan, unless it rests on an assumed level: notices wait for the car to report."""
    try:
        result = current_plan(hass, car)
    except ChargekeeperError:
        return None
    return None if result.level_seen_at is not None else result


def _conflicts(hass: HomeAssistant, car: Car, result: Plan, now: datetime) -> list[Notice]:
    """Each car on the same charger whose plan charges at the same time."""
    chargers = {car.entities[role] for role in (Role.CHARGER_SWITCH, Role.WALL_ENERGY) if role in car.entities}
    found = []
    for other in cars(hass):
        shares = chargers & {other.entities.get(Role.CHARGER_SWITCH), other.entities.get(Role.WALL_ENERGY)}
        if other.entry_id == car.entry_id or not shares or _told_by(other, car):
            continue
        if (theirs := _reported_plan(hass, other)) is None:
            continue
        if (
            notice := notify.conflict(car.name, other.name, result.charges, theirs.charges, now=now, tz=result.tz)
        ) is not None:
            found.append(notice)
    return found


def _told_by(other: Car, car: Car) -> bool:
    """Two cars that tell the Owner the same way send a notice about both once, from the car that sorts first."""
    return other.notify == car.notify and other.entry_id < car.entry_id


async def send_notices(hass: HomeAssistant, car: Car) -> None:
    """Send the Owner each notice that is due, through the car's notify service."""
    if car.notify is None:
        return
    recorder, now = _recorder(hass, car), dt_util.now()
    due = [notice for notice in notices(hass, car) if notify.due(notice, recorder.sent, now)]
    if not due:
        return
    # Kept before they go out, so a second run cannot send them again.
    sent = notify.remembered(recorder.sent, now) | {notice.key: Sent(at=now) for notice in due}
    recorder.record_notices(sent, _skipped(hass, car))
    for notice in due:
        data: dict[str, Any] = {"title": notice.title, "message": notice.message}
        if notice.need is not None:
            data["data"] = {
                "tag": f"{car.entry_id}-{notice.key}",
                "actions": [
                    {"action": notify.action_id(car.entry_id, button, key), "title": notify.BUTTON_TITLES[button]}
                    for button, key in ((Button.SNOOZE, notice.key), (Button.NOT_DRIVING, notice.need))
                ],
            }
        try:
            await hass.services.async_call("notify", car.notify.removeprefix("notify."), data, blocking=True)
        except HomeAssistantError as err:
            _LOGGER.warning("%s could not send %s: %s", car.name, notice.key, err)


def snooze(hass: HomeAssistant, car: Car, notice: str) -> JsonObjectType:
    """Send a notice again in an hour, if it still holds then."""
    recorder = _recorder(hass, car)
    if (sent := recorder.sent.get(notice)) is None:
        raise ChargekeeperError("unknown_notice", f"No notice {notice} was sent for {car.name}.")
    again = dt_util.now() + notify.SNOOZE
    recorder.record_notices({**recorder.sent, notice: Sent(at=sent.at, again=again)}, recorder.skipped)
    return {"car": car.name, "notice": notice, "again_at": _local(again)}


def skip_need(hass: HomeAssistant, car: Car, need: str, *, undo: bool = False) -> JsonObjectType:
    """The car will not drive for this need, so the plan leaves it out. undo puts it back."""
    skipped = _skipped(hass, car)
    if undo:
        if skipped.pop(need, None) is None:
            raise ChargekeeperError("not_skipped", f"{car.name} has not skipped {need}.")
        label = None
    else:
        found = next((planned for planned in current_plan(hass, car).needs if planned.key == need), None)
        if found is None:
            raise ChargekeeperError("unknown_need", f"{car.name}'s plan has no need {need}.")
        # Kept a day past the need, so a replan just after it does not bring it back.
        skipped[need] = found.ready_by + timedelta(days=1)
        label = found.label
    recorder = _recorder(hass, car)
    recorder.record_notices(recorder.sent, skipped)
    _replan(hass, car)
    return {"car": car.name, "need": need, "label": label, "skipped": not undo}


def _replan(hass: HomeAssistant, car: Car) -> None:
    if car.mode is Mode.ACTIVE:
        hass.async_create_task(drive(hass, car))
    else:
        record_shadow_plan(hass, car)


def press(hass: HomeAssistant, action: Action) -> None:
    """Do what a button on a notification asks."""
    car = next((car for car in cars(hass) if car.entry_id == action.entry_id), None)
    if car is None:
        return
    try:
        if action.button is Button.SNOOZE:
            snooze(hass, car, action.key)
        else:
            skip_need(hass, car, action.key)
    except ChargekeeperError as err:
        _LOGGER.info("%s: %s", car.name, err.message)
