"""Record one car's charge sessions from the states its integrations already poll. It never asks the car."""

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, Role
from .sessions import EMPTY, POLL_SECONDS, SESSION_ROLES, History, Poll, is_reading, step

STORAGE_VERSION = 1
SAVE_DELAY_SECONDS = 10

NO_VALUE = frozenset({STATE_UNAVAILABLE, STATE_UNKNOWN})


def store_key(entry_id: str) -> str:
    """Where one car's history is stored."""
    return f"{DOMAIN}.{entry_id}.sessions"


class Recorder:
    """Groups the states that change together into polls and steps the history with each."""

    def __init__(self, hass: HomeAssistant, entry_id: str, entities: Mapping[Role, str]) -> None:
        """Watch the car's session entities."""
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, store_key(entry_id))
        self._roles = {entity_id: role for role, entity_id in entities.items() if role in SESSION_ROLES}
        self._pending: dict[Role, str] = {}
        self._poll_at = dt_util.utcnow()
        self._cancel_flush: CALLBACK_TYPE | None = None
        self._unsubscribe: CALLBACK_TYPE = lambda: None
        self._listeners: list[Callable[[], None]] = []
        self.history = EMPTY

    async def async_start(self) -> None:
        """Load the stored history, catch up with the states now, then follow changes."""
        if (stored := await self._store.async_load()) is not None:
            self.history = History.from_json(stored)
        for entity_id in self._roles:
            if (state := self._hass.states.get(entity_id)) is not None:
                self._add(entity_id, state)
        self._poll_at = dt_util.utcnow()
        self._flush()
        self._unsubscribe = async_track_state_change_event(self._hass, list(self._roles), self._on_change)

    async def async_stop(self) -> None:
        """Stop following changes, finish the poll in hand and save."""
        self._unsubscribe()
        self._flush()
        await self._store.async_save(self.history.to_json())

    @callback
    def add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call the listener after each poll. Returns the unsubscribe."""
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
        if state.state in NO_VALUE or not is_reading(role, state.state):
            return
        if not self._pending:
            self._poll_at = state.last_updated
        self._pending[role] = state.state

    @callback
    def _flush_later(self, _now: datetime) -> None:
        self._cancel_flush = None
        self._flush()

    def _flush(self) -> None:
        if self._cancel_flush is not None:
            self._cancel_flush()
            self._cancel_flush = None
        if not self._pending:
            return
        poll = Poll(at=self._poll_at, values=self._pending)
        self._pending = {}
        self.history = step(self.history, poll)
        self._store.async_delay_save(self.history.to_json, SAVE_DELAY_SECONDS)
        for listener in list(self._listeners):
            listener()
