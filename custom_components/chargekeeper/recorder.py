"""Record one car's charge sessions and use from the states its integrations already poll. It never asks the car.

It also reads every calendar and looks up event locations on OpenStreetMap, as needs come from them.
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
import logging
from typing import Any

import aiohttp
from homeassistant.components.energy.types import GetSolarForecastType
from homeassistant.components.energy.websocket_api import async_get_energy_platforms
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, UnitOfLength
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import DistanceConverter

from . import planner, sessions, solar, usage
from .active import Budget, ChargeNow
from .const import DOMAIN, VERSION, Role
from .decision_log import DecisionLog
from .needs import LOOKAHEAD, CalendarEvent, Place, mentions_car
from .notify import Sent
from .planner import SHADOW_DAYS, Charge, Plan
from .sessions import POLL_SECONDS, SESSION_ROLES, History, Poll
from .solar import Follow, Sun
from .usage import USAGE_ROLES, Usage

STORAGE_VERSION = 1
SAVE_DELAY_SECONDS = 10
STORES = ("sessions", "usage", "shadow", "places", "levels", "active", "notices", "solar")

# Nominatim asks for a User-Agent that names the app and at most one request a second.
GEOCODE_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = f"Chargekeeper/{VERSION} (https://github.com/markwallsgrove/chargekeeper)"
GEOCODE_GAP_SECONDS = 1.0
GEOCODE_TIMEOUT_SECONDS = 10

_LOGGER = logging.getLogger(__name__)

NO_VALUE = frozenset({STATE_UNAVAILABLE, STATE_UNKNOWN})
NUMERIC_ROLES = frozenset({Role.LEVEL, Role.ENERGY_ADDED, Role.WALL_ENERGY, Role.ODOMETER})


def watched_calendars(hass: HomeAssistant) -> tuple[str, ...]:
    """Every calendar in Home Assistant: the car tag picks out the events that are needs."""
    return tuple(sorted(hass.states.async_entity_ids(Platform.CALENDAR)))


def store_key(entry_id: str, name: str) -> str:
    """Where one of a car's records is stored."""
    return f"{DOMAIN}.{entry_id}.{name}"


def reading(role: Role, state: State) -> str | None:
    """The state as the cores read it: a number for the roles they calculate with, the odometer in km."""
    if state.state in NO_VALUE:
        return None
    if role not in NUMERIC_ROLES:
        return state.state
    try:
        value = float(state.state)
    except ValueError:
        return None
    if role is not Role.ODOMETER:
        return state.state
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT, UnitOfLength.KILOMETERS)
    try:
        return str(DistanceConverter.convert(value, unit, UnitOfLength.KILOMETERS))
    except HomeAssistantError:
        return None


class Recorder:
    """Groups the states that change together into polls and steps the history and the usage with each."""

    def __init__(self, hass: HomeAssistant, entry_id: str, entities: Mapping[Role, str]) -> None:
        """Watch the car's session and usage entities."""
        self._hass = hass
        self._sessions_store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, store_key(entry_id, "sessions"))
        self._usage_store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, store_key(entry_id, "usage"))
        self._shadow_store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, store_key(entry_id, "shadow"))
        self._places_store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, store_key(entry_id, "places"))
        self._levels_store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, store_key(entry_id, "levels"))
        self._active_store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, store_key(entry_id, "active"))
        self._notices_store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, store_key(entry_id, "notices"))
        self._solar_store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, store_key(entry_id, "solar"))
        self._level = entities.get(Role.LEVEL)
        tracked = {*SESSION_ROLES, *USAGE_ROLES}
        self._roles = {entity_id: role for role, entity_id in entities.items() if role in tracked}
        self._pending: dict[Role, str] = {}
        self._poll_at = dt_util.utcnow()
        self._cancel_flush: CALLBACK_TYPE | None = None
        self._unsubscribe: list[CALLBACK_TYPE] = []
        self._listeners: list[Callable[[], None]] = []
        self._command_listeners: list[Callable[[], None]] = []
        self.history = sessions.EMPTY
        self.usage = usage.EMPTY
        self.shadow: tuple[Charge, ...] = ()
        self.events: tuple[CalendarEvent, ...] = ()
        self.places: dict[str, Place | None] = {}
        # The level each hour, for the readiness report, and what Active mode keeps between restarts.
        self.levels: tuple[tuple[datetime, float], ...] = ()
        self.budget = Budget()
        self.charge_now: ChargeNow | None = None
        # The charge limit Active mode last saw or set, so a change the Owner makes on the car stands out.
        self.limit_seen: float | None = None
        # What following export remembers between checks.
        self.follow = Follow()
        # The forecast surplus each hour, and the surplus seen each hour, from which a weather forecast learns.
        self.sun: tuple[Sun, ...] = ()
        self.samples: tuple[tuple[datetime, float], ...] = ()
        # Read once: each read adds a listener, and Home Assistant adds integrations loaded later to it.
        self._forecasters: dict[str, GetSolarForecastType] | None = None
        # The notices sent to the Owner, and the needs they said the car will not drive for, until when.
        self.sent: dict[str, Sent] = {}
        self.skipped: dict[str, datetime] = {}
        # One lookup at a time, even when refreshes overlap.
        self._geocoding = asyncio.Lock()
        # Active mode decides and sends one round of commands at a time.
        self.driving = asyncio.Lock()
        self.decisions = DecisionLog(hass, entry_id)

    async def async_start(self) -> None:
        """Load what is stored, catch up with the states now, then follow changes and the clock."""
        await self.decisions.async_start(dt_util.now())
        if (stored := await self._sessions_store.async_load()) is not None:
            self.history = History.from_json(stored)
        if (stored := await self._usage_store.async_load()) is not None:
            self.usage = Usage.from_json(stored)
        if (stored := await self._shadow_store.async_load()) is not None:
            self.shadow = tuple(Charge.from_json(charge) for charge in stored["charges"])
        if (stored := await self._places_store.async_load()) is not None:
            self.places = {name: None if place is None else Place(*place) for name, place in stored.items()}
        if (stored := await self._levels_store.async_load()) is not None:
            self.levels = tuple((datetime.fromisoformat(at), level) for at, level in stored["levels"])
        if (stored := await self._active_store.async_load()) is not None:
            self.budget = Budget.from_json(stored["budget"])
            self.charge_now = None if stored["charge_now"] is None else ChargeNow.from_json(stored["charge_now"])
            self.follow = Follow.from_json(stored.get("follow", Follow().to_json()))
            self.limit_seen = stored.get("limit_seen")
        if (stored := await self._notices_store.async_load()) is not None:
            self.sent = {key: Sent.from_json(sent) for key, sent in stored["sent"].items()}
            self.skipped = {key: datetime.fromisoformat(until) for key, until in stored["skipped"].items()}
        if (stored := await self._solar_store.async_load()) is not None:
            self.sun = tuple(Sun.from_json(sun) for sun in stored["sun"])
            self.samples = tuple((datetime.fromisoformat(at), kw) for at, kw in stored["samples"])
        for entity_id in self._roles:
            if (state := self._hass.states.get(entity_id)) is not None:
                self._add(entity_id, state)
        self._poll_at = dt_util.utcnow()
        self._flush()
        self._unsubscribe = [
            async_track_state_change_event(self._hass, list(self._roles), self._on_change),
            # Days end and departures pass while the car sleeps, so the derived values move on with the clock.
            async_track_time_change(self._hass, self._tick, minute=0, second=0),
        ]

    async def async_stop(self) -> None:
        """Stop following changes, finish the poll in hand and save."""
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._flush()
        await self._sessions_store.async_save(self.history.to_json())
        await self._usage_store.async_save(self.usage.to_json())
        await self._shadow_store.async_save(self._shadow_json())
        await self._places_store.async_save(self._places_json())
        await self._levels_store.async_save(self._levels_json())
        await self._active_store.async_save(self._active_json())
        await self._notices_store.async_save(self._notices_json())
        await self._solar_store.async_save(self._solar_json())
        await self.decisions.async_save()

    @callback
    def record_plan(self, latest: Plan) -> None:
        """Add the latest plan to the shadow log, which Passive mode compares with what the car did."""
        recorded = planner.shadow(self.shadow, latest)
        if recorded != self.shadow:
            self.shadow = recorded
            self._shadow_store.async_delay_save(self._shadow_json, SAVE_DELAY_SECONDS)

    def _shadow_json(self) -> dict[str, Any]:
        return {"charges": [charge.to_json() for charge in self.shadow]}

    @callback
    def record_commands(self, budget: Budget) -> None:
        """Keep the commands Active mode sent, and tell whoever shows them."""
        self.budget = budget
        self._active_store.async_delay_save(self._active_json, SAVE_DELAY_SECONDS)
        for listener in list(self._command_listeners):
            listener()

    @callback
    def set_charge_now(self, charge_now: ChargeNow | None) -> None:
        """Start or end the Owner's override."""
        self.charge_now = charge_now
        self._active_store.async_delay_save(self._active_json, SAVE_DELAY_SECONDS)

    @callback
    def record_limit(self, limit: float | None) -> None:
        """Keep the charge limit Active mode last saw or set. None forgets it, as Passive mode does."""
        if limit != self.limit_seen:
            self.limit_seen = limit
            self._active_store.async_delay_save(self._active_json, SAVE_DELAY_SECONDS)

    @callback
    def record_follow(self, follow: Follow) -> None:
        """Keep what following export remembers."""
        if follow != self.follow:
            self.follow = follow
            self._active_store.async_delay_save(self._active_json, SAVE_DELAY_SECONDS)

    @callback
    def record_surplus(self, at: datetime, kw: float) -> None:
        """Keep the surplus seen, the most in each hour."""
        self.samples = solar.sample(self.samples, at, kw)
        self._solar_store.async_delay_save(self._solar_json, SAVE_DELAY_SECONDS)

    def _solar_json(self) -> dict[str, Any]:
        return {
            "sun": [sun.to_json() for sun in self.sun],
            "samples": [[at.isoformat(), kw] for at, kw in self.samples],
        }

    @callback
    def record_notices(self, sent: Mapping[str, Sent], skipped: Mapping[str, datetime]) -> None:
        """Keep the notices sent and the needs skipped."""
        self.sent, self.skipped = dict(sent), dict(skipped)
        self._notices_store.async_delay_save(self._notices_json, SAVE_DELAY_SECONDS)

    def _notices_json(self) -> dict[str, Any]:
        return {
            "sent": {key: sent.to_json() for key, sent in self.sent.items()},
            "skipped": {key: until.isoformat() for key, until in self.skipped.items()},
        }

    @callback
    def add_command_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call the listener after Active mode sends commands. Returns the unsubscribe."""
        self._command_listeners.append(listener)
        return lambda: self._command_listeners.remove(listener)

    def _levels_json(self) -> dict[str, Any]:
        return {"levels": [[at.isoformat(), level] for at, level in self.levels]}

    def _active_json(self) -> dict[str, Any]:
        return {
            "budget": self.budget.to_json(),
            "charge_now": None if self.charge_now is None else self.charge_now.to_json(),
            "follow": self.follow.to_json(),
            "limit_seen": self.limit_seen,
        }

    def _places_json(self) -> dict[str, Any]:
        return {
            name: None if place is None else [place.latitude, place.longitude] for name, place in self.places.items()
        }

    async def async_refresh_calendars(self, tag: str) -> None:
        """Read every calendar ahead, keep the events tagged for this car, look up their new locations, then plan again.

        Untagged events are dropped at once, so their details stay private and their locations go to no lookup.
        """
        calendars = watched_calendars(self._hass)
        if not calendars:
            self.events = ()
        else:
            now = dt_util.now()
            try:
                response = await self._hass.services.async_call(
                    "calendar",
                    "get_events",
                    {"entity_id": list(calendars), "start_date_time": now, "end_date_time": now + LOOKAHEAD},
                    blocking=True,
                    return_response=True,
                )
            except HomeAssistantError as err:
                # Keep the events read before: the calendar may be back next time.
                _LOGGER.warning("Could not read the calendars %s: %s", ", ".join(calendars), err)
            else:
                tz = dt_util.get_default_time_zone()
                calendars_found: dict[str, Any] = dict(response or {})
                read = (
                    CalendarEvent.from_response(calendar, event, tz)
                    for calendar, found in calendars_found.items()
                    for event in found["events"]
                )
                self.events = tuple(event for event in read if mentions_car(tag, event.summary))
        await self._geocode({event.location for event in self.events if event.location is not None})
        self._notify()

    async def async_refresh_sun(self, forecast: Sequence[str], weather: str | None) -> None:
        """Read the solar forecast ahead, from production forecasts or else the weather, then plan again."""
        try:
            if forecast:
                self.sun = await self._production(forecast)
            elif weather is not None:
                self.sun = await self._weather(weather)
            else:
                self.sun = ()
        except HomeAssistantError as err:
            # Keep the forecast read before: the source may be back next time.
            _LOGGER.warning("Could not read the solar forecast: %s", err)
        self._solar_store.async_delay_save(self._solar_json, SAVE_DELAY_SECONDS)
        self._notify()

    async def _production(self, forecast: Sequence[str]) -> tuple[Sun, ...]:
        # The Energy dashboard's own source of solar forecasts: Forecast.Solar, Solcast and others give one.
        if self._forecasters is None:
            self._forecasters = await async_get_energy_platforms(self._hass)
        platforms = self._forecasters
        periods = []
        for entry_id in forecast:
            entry = self._hass.config_entries.async_get_entry(entry_id)
            if entry is None or (get := platforms.get(entry.domain)) is None:
                raise HomeAssistantError(f"no solar forecast from {entry_id}")
            if (found := await get(self._hass, entry_id)) is None:
                raise HomeAssistantError(f"no solar forecast yet from {entry.title}")
            periods.append(found["wh_hours"])
        return solar.from_production(periods)

    async def _weather(self, weather: str) -> tuple[Sun, ...]:
        response = await self._hass.services.async_call(
            "weather", "get_forecasts", {"entity_id": weather, "type": "hourly"}, blocking=True, return_response=True
        )
        found: dict[str, Any] = dict(response or {})
        hours: list[dict[str, Any]] = found.get(weather, {}).get("forecast", [])
        tz = dt_util.get_default_time_zone()
        cloud = [
            (datetime.fromisoformat(hour["datetime"]).astimezone(tz), float(hour["cloud_coverage"]))
            for hour in hours
            if hour.get("cloud_coverage") is not None
        ]
        local = [(at.astimezone(tz), kw) for at, kw in self.samples]
        return solar.from_weather(solar.clear_sky(local), cloud)

    async def _geocode(self, locations: set[str]) -> None:
        async with self._geocoding:
            await self._geocode_new(locations)

    async def _geocode_new(self, locations: set[str]) -> None:
        new = sorted(locations - self.places.keys())
        session = async_get_clientsession(self._hass)
        for index, location in enumerate(new):
            if index:
                await asyncio.sleep(GEOCODE_GAP_SECONDS)
            try:
                async with session.get(
                    GEOCODE_URL,
                    params={"q": location, "format": "jsonv2", "limit": "1"},
                    headers={"User-Agent": USER_AGENT},
                    timeout=aiohttp.ClientTimeout(total=GEOCODE_TIMEOUT_SECONDS),
                    raise_for_status=True,
                ) as reply:
                    found = await reply.json()
            except (aiohttp.ClientError, TimeoutError) as err:
                # Not cached, so the next refresh tries again.
                _LOGGER.warning("Could not look up %s: %s", location, err)
                continue
            self.places[location] = Place(float(found[0]["lat"]), float(found[0]["lon"])) if found else None
        if new:
            self._places_store.async_delay_save(self._places_json, SAVE_DELAY_SECONDS)

    @callback
    def add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call the listener after each poll and each hour. Returns the unsubscribe."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _on_change(self, event: Event[EventStateChangedData]) -> None:
        if (state := event.data["new_state"]) is None:
            return
        self._add(event.data["entity_id"], state)
        if self._cancel_flush is None and self._pending:
            self._cancel_flush = async_call_later(self._hass, POLL_SECONDS, self._flush_later)

    def _add(self, entity_id: str, state: State) -> None:
        role = self._roles[entity_id]
        if (value := reading(role, state)) is None:
            return
        if not self._pending:
            self._poll_at = state.last_updated
        self._pending[role] = value

    @callback
    def _flush_later(self, _now: datetime) -> None:
        self._cancel_flush = None
        self._flush()

    @callback
    def _tick(self, now: datetime) -> None:
        self._log_level(now)
        self._notify()

    def _log_level(self, now: datetime) -> None:
        state = None if self._level is None else self._hass.states.get(self._level)
        if state is None or (value := reading(Role.LEVEL, state)) is None:
            return
        since = now - timedelta(days=SHADOW_DAYS)
        self.levels = (*(logged for logged in self.levels if logged[0] > since), (now, float(value)))
        self._levels_store.async_delay_save(self._levels_json, SAVE_DELAY_SECONDS)

    def _flush(self) -> None:
        if self._cancel_flush is not None:
            self._cancel_flush()
            self._cancel_flush = None
        if not self._pending:
            return
        at = self._poll_at
        values = self._pending
        self._pending = {}
        if session_values := {role: value for role, value in values.items() if role in SESSION_ROLES}:
            self.history = sessions.step(self.history, Poll(at=at, values=session_values))
            self._sessions_store.async_delay_save(self.history.to_json, SAVE_DELAY_SECONDS)
        if usage_values := {role: value for role, value in values.items() if role in USAGE_ROLES}:
            tz = dt_util.get_default_time_zone()
            self.usage = usage.step(self.usage, Poll(at=at, values=usage_values), tz)
            self._usage_store.async_delay_save(self.usage.to_json, SAVE_DELAY_SECONDS)
        self._notify()

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()
