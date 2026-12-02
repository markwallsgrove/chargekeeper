"""Record one car's charge sessions and use from the states its integrations already poll. It never asks the car."""

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfLength
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import DistanceConverter

from . import planner, sessions, usage
from .const import DOMAIN, Role
from .planner import Charge, Plan
from .sessions import POLL_SECONDS, SESSION_ROLES, History, Poll
from .usage import USAGE_ROLES, Usage

STORAGE_VERSION = 1
SAVE_DELAY_SECONDS = 10
STORES = ("sessions", "usage", "shadow")

NO_VALUE = frozenset({STATE_UNAVAILABLE, STATE_UNKNOWN})
NUMERIC_ROLES = frozenset({Role.LEVEL, Role.ENERGY_ADDED, Role.WALL_ENERGY, Role.ODOMETER})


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
        tracked = {*SESSION_ROLES, *USAGE_ROLES}
        self._roles = {entity_id: role for role, entity_id in entities.items() if role in tracked}
        self._pending: dict[Role, str] = {}
        self._poll_at = dt_util.utcnow()
        self._cancel_flush: CALLBACK_TYPE | None = None
        self._unsubscribe: list[CALLBACK_TYPE] = []
        self._listeners: list[Callable[[], None]] = []
        self.history = sessions.EMPTY
        self.usage = usage.EMPTY
        self.shadow: tuple[Charge, ...] = ()

    async def async_start(self) -> None:
        """Load what is stored, catch up with the states now, then follow changes and the clock."""
        if (stored := await self._sessions_store.async_load()) is not None:
            self.history = History.from_json(stored)
        if (stored := await self._usage_store.async_load()) is not None:
            self.usage = Usage.from_json(stored)
        if (stored := await self._shadow_store.async_load()) is not None:
            self.shadow = tuple(Charge.from_json(charge) for charge in stored["charges"])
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
    def _tick(self, _now: datetime) -> None:
        self._notify()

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
