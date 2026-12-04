"""Keep one car's decision log: a store for each month, a year of them, and an event on the bus for each entry.

The tools read the log as it is in memory, so the whole year is loaded at start.
"""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .decisions import Draft, Entry, Kind, Watched, fold, stream

STORAGE_VERSION = 1
SAVE_DELAY_SECONDS = 10
# The months kept before this one.
KEEP_MONTHS = 12
EVENT = f"{DOMAIN}_decision"


def month(at: datetime | date) -> str:
    """The month an entry is stored in."""
    return f"{at:%Y-%m}"


def _months_before(name: str, count: int) -> str:
    year, number = map(int, name.split("-"))
    total = year * 12 + number - 1 - count
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def decisions_key(entry_id: str, name: str) -> str:
    """Where one of the log's stores lives: its state, or a month of entries."""
    return f"{DOMAIN}.{entry_id}.decisions.{name}"


class DecisionLog:
    """The entries of the months kept, in order, and the needs waiting to be scored."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Nothing is loaded until start."""
        self._hass = hass
        self._entry_id = entry_id
        self._state: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, decisions_key(entry_id, "state"))
        self._stores: dict[str, Store[dict[str, Any]]] = {}
        self._months: list[str] = []
        self.entries: list[Entry] = []
        self.watch: list[Watched] = []
        self.scored_through: date | None = None
        self._seq = 0

    def _store(self, name: str) -> Store[dict[str, Any]]:
        if name not in self._stores:
            self._stores[name] = Store(self._hass, STORAGE_VERSION, decisions_key(self._entry_id, name))
        return self._stores[name]

    async def async_start(self, now: datetime) -> None:
        """Load the months kept and remove the ones older."""
        if (stored := await self._state.async_load()) is not None:
            self._seq = stored["seq"]
            self._months = stored["months"]
            self.watch = [Watched.from_json(need) for need in stored["watch"]]
            self.scored_through = (
                None if stored["scored_through"] is None else date.fromisoformat(stored["scored_through"])
            )
        await self._async_prune(now)
        for name in self._months:
            if (entries := await self._store(name).async_load()) is not None:
                self.entries += [Entry.from_json(entry) for entry in entries["entries"]]

    async def _async_prune(self, now: datetime) -> None:
        oldest = _months_before(month(now), KEEP_MONTHS)
        for name in [name for name in self._months if name < oldest]:
            await self._store(name).async_remove()
            self._stores.pop(name)
            self._months.remove(name)
        self.entries = [entry for entry in self.entries if month(entry.at) >= oldest]
        self._save_state()

    async def async_save(self) -> None:
        """Save now, when the car is unloaded."""
        for name in self._months:
            await self._store(name).async_save(self._month_json(name))
        await self._state.async_save(self._state_json())

    async def async_remove(self) -> None:
        """Remove every store, when the car is removed."""
        for name in self._months:
            await self._store(name).async_remove()
        await self._state.async_remove()

    def add(self, draft: Draft, at: datetime) -> Entry:
        """Log the draft, folded into the last entry of its stream when it decides the same that day, and announce it.

        A run never folds into the day before: each day is scored once, just after it ends, on its own entries.
        """
        kinds = stream(draft.kind)
        last = next((entry for entry in reversed(self.entries) if entry.kind in kinds), None)
        if last is not None and dt_util.as_local(last.at).date() != dt_util.as_local(at).date():
            last = None
        entry = fold(last, draft, at, self._seq + 1)
        if last is not None and entry.seq == last.seq:
            self.entries[self.entries.index(last)] = entry
        else:
            self._seq = entry.seq
            self.entries.append(entry)
        name = month(entry.at)
        if name not in self._months:
            self._months.append(name)
            self._hass.async_create_task(self._async_prune(at))
        self._store(name).async_delay_save(lambda: self._month_json(name), SAVE_DELAY_SECONDS)
        self._save_state()
        self._hass.bus.async_fire(EVENT, {"entry_id": self._entry_id, **entry.to_json()})
        return entry

    def last(self, kind: Kind) -> Entry | None:
        """The latest entry of a kind."""
        return next((entry for entry in reversed(self.entries) if entry.kind is kind), None)

    def set_watch(self, watch: Sequence[Watched]) -> None:
        """The needs waiting to be scored."""
        self.watch = list(watch)
        self._save_state()

    def set_scored_through(self, day: date) -> None:
        """The last day scored."""
        self.scored_through = day
        self._save_state()

    def _month_json(self, name: str) -> dict[str, Any]:
        return {"entries": [entry.to_json() for entry in self.entries if month(entry.at) == name]}

    def _state_json(self) -> dict[str, Any]:
        return {
            "seq": self._seq,
            "months": self._months,
            "watch": [need.to_json() for need in self.watch],
            "scored_through": None if self.scored_through is None else self.scored_through.isoformat(),
        }

    def _save_state(self) -> None:
        self._state.async_delay_save(self._state_json, SAVE_DELAY_SECONDS)
