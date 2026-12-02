"""Charge sessions from the car's polled state. The recorder feeds each poll to step()."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from statistics import median
from typing import Any

from .const import Role

# Tesla Fleet writes every entity of one poll within milliseconds, and polls minutes apart.
POLL_SECONDS = 5

# A smaller rise gives too coarse a capacity: one percent of level is a tenth of it.
MIN_RISE_PERCENT = 10

# State of health is the median capacity of this many recent sessions.
HEALTH_SESSIONS = 10

CHARGING = "charging"
HOME = "home"

# The roles a session reads. The wall energy meter belongs to the charger, so it polls on its own.
SESSION_ROLES = (
    Role.LEVEL,
    Role.ENERGY_ADDED,
    Role.CHARGING_STATE,
    Role.LOCATION,
    Role.FAST_CHARGER,
    Role.WALL_ENERGY,
)

NUMERIC_ROLES = frozenset({Role.LEVEL, Role.ENERGY_ADDED, Role.WALL_ENERGY})

# Tesla's fast charger type for each kind of current. <invalid> means no fast charger.
AC_CHARGER_TYPES = frozenset({"<invalid>", "ACSingleWireCAN", "MCSingleWireCAN"})
DC_CHARGER_TYPES = frozenset({"Supercharger", "CHAdeMO", "Combo"})


class Current(StrEnum):
    """The current the car charged with."""

    AC = "ac"
    DC = "dc"


@dataclass(frozen=True, slots=True)
class Poll:
    """The states that changed in one poll."""

    at: datetime
    values: Mapping[Role, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class ChargeSession:
    """One charging run, as the car reported it. Derived values are worked out when read."""

    started_at: datetime
    ended_at: datetime
    level_before: float
    level_after: float
    energy_added_kwh: float
    location: str | None
    charger_type: str | None
    wall_before_kwh: float | None
    wall_after_kwh: float | None = None

    @property
    def at_home(self) -> bool:
        """Whether the car charged at home, from the charger whose meter Chargekeeper reads."""
        return self.location == HOME

    @property
    def awaiting_wall(self) -> bool:
        """Whether the meter has not reported since the session ended. It reports about hourly."""
        return self.at_home and self.wall_before_kwh is not None and self.wall_after_kwh is None

    @property
    def current(self) -> Current | None:
        """AC or DC, or None when the fast charger type is unknown."""
        if self.charger_type in AC_CHARGER_TYPES:
            return Current.AC
        if self.charger_type in DC_CHARGER_TYPES:
            return Current.DC
        return None

    @property
    def wall_energy_kwh(self) -> float | None:
        """Energy from the wall during the session, at home."""
        if not self.at_home or self.wall_before_kwh is None or self.wall_after_kwh is None:
            return None
        return self.wall_after_kwh - self.wall_before_kwh

    @property
    def efficiency(self) -> float | None:
        """Energy into the car as a share of energy from the wall."""
        wall = self.wall_energy_kwh
        if wall is None or wall <= 0:
            return None
        return self.energy_added_kwh / wall

    @property
    def capacity_kwh(self) -> float | None:
        """The usable capacity this session shows, or None when the level rose too little to tell."""
        rise = self.level_after - self.level_before
        if rise < MIN_RISE_PERCENT:
            return None
        return self.energy_added_kwh / (rise / 100)

    def to_json(self) -> dict[str, Any]:
        """The session as stored."""
        return {
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat(),
            "level_before": self.level_before,
            "level_after": self.level_after,
            "energy_added_kwh": self.energy_added_kwh,
            "location": self.location,
            "charger_type": self.charger_type,
            "wall_before_kwh": self.wall_before_kwh,
            "wall_after_kwh": self.wall_after_kwh,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ChargeSession:
        """A stored session."""
        return cls(
            started_at=datetime.fromisoformat(data["started_at"]),
            ended_at=datetime.fromisoformat(data["ended_at"]),
            level_before=data["level_before"],
            level_after=data["level_after"],
            energy_added_kwh=data["energy_added_kwh"],
            location=data["location"],
            charger_type=data["charger_type"],
            wall_before_kwh=data["wall_before_kwh"],
            wall_after_kwh=data["wall_after_kwh"],
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Started:
    """A session in progress: what was known when charging began."""

    started_at: datetime
    level_before: float
    energy_baseline_kwh: float
    location: str | None
    charger_type: str | None
    wall_before_kwh: float | None

    def to_json(self) -> dict[str, Any]:
        """The session in progress as stored."""
        return {
            "started_at": self.started_at.isoformat(),
            "level_before": self.level_before,
            "energy_baseline_kwh": self.energy_baseline_kwh,
            "location": self.location,
            "charger_type": self.charger_type,
            "wall_before_kwh": self.wall_before_kwh,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Started:
        """A stored session in progress."""
        return cls(
            started_at=datetime.fromisoformat(data["started_at"]),
            level_before=data["level_before"],
            energy_baseline_kwh=data["energy_baseline_kwh"],
            location=data["location"],
            charger_type=data["charger_type"],
            wall_before_kwh=data["wall_before_kwh"],
        )


@dataclass(frozen=True, slots=True)
class History:
    """The last value of each role, the session in progress and the finished sessions, oldest first."""

    values: Mapping[Role, str]
    started: Started | None
    sessions: tuple[ChargeSession, ...]

    def to_json(self) -> dict[str, Any]:
        """The history as stored."""
        return {
            "values": {role.value: value for role, value in self.values.items()},
            "started": None if self.started is None else self.started.to_json(),
            "sessions": [session.to_json() for session in self.sessions],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> History:
        """A stored history."""
        return cls(
            values={Role(role): value for role, value in data["values"].items()},
            started=None if data["started"] is None else Started.from_json(data["started"]),
            sessions=tuple(ChargeSession.from_json(session) for session in data["sessions"]),
        )


EMPTY = History(values={}, started=None, sessions=())


def is_reading(role: Role, value: str) -> bool:
    """Whether the value is one step() can use: a number for the roles it calculates with."""
    if role not in NUMERIC_ROLES:
        return True
    try:
        float(value)
    except ValueError:
        return False
    return True


def step(history: History, poll: Poll) -> History:
    """The history after one poll."""
    before = history.values
    after = {**before, **poll.values}
    started = history.started
    sessions = history.sessions
    charging = after.get(Role.CHARGING_STATE) == CHARGING
    if started is None and charging and before.get(Role.CHARGING_STATE) != CHARGING:
        started = _start(poll.at, before, after)
    elif started is not None and not charging:
        sessions = (*sessions, _end(started, poll.at, after))
        started = None
    if Role.WALL_ENERGY in poll.values and sessions and sessions[-1].awaiting_wall:
        sessions = (*sessions[:-1], replace(sessions[-1], wall_after_kwh=float(poll.values[Role.WALL_ENERGY])))
    return History(values=after, started=started, sessions=sessions)


def _start(at: datetime, before: Mapping[Role, str], after: Mapping[Role, str]) -> Started | None:
    """The session that begins with this poll, or None when the level or energy is unknown.

    The car reports the level it rose to in the same poll, so the level before is the one from the poll before.
    """
    if Role.LEVEL not in before or Role.ENERGY_ADDED not in after:
        return None
    energy_after = float(after[Role.ENERGY_ADDED])
    energy_before = float(before.get(Role.ENERGY_ADDED, 0.0))
    wall = before.get(Role.WALL_ENERGY)
    return Started(
        started_at=at,
        level_before=float(before[Role.LEVEL]),
        # The car counts energy added from zero again when it is plugged in, sometimes in this same poll.
        energy_baseline_kwh=energy_before if energy_before <= energy_after else 0.0,
        location=after.get(Role.LOCATION),
        charger_type=after.get(Role.FAST_CHARGER),
        wall_before_kwh=None if wall is None else float(wall),
    )


def _end(started: Started, at: datetime, after: Mapping[Role, str]) -> ChargeSession:
    """The session that ends with this poll."""
    energy = float(after[Role.ENERGY_ADDED])
    # A count that fell started again from zero, so all of it is this session's.
    added = energy - started.energy_baseline_kwh if energy >= started.energy_baseline_kwh else energy
    return ChargeSession(
        started_at=started.started_at,
        ended_at=at,
        level_before=started.level_before,
        level_after=float(after[Role.LEVEL]),
        energy_added_kwh=added,
        location=started.location,
        charger_type=started.charger_type,
        wall_before_kwh=started.wall_before_kwh,
    )


def usable_capacity_kwh(sessions: Sequence[ChargeSession]) -> float | None:
    """The median capacity of recent sessions, or None before any session shows one."""
    capacities = [capacity for session in sessions if (capacity := session.capacity_kwh) is not None]
    if not capacities:
        return None
    return median(capacities[-HEALTH_SESSIONS:])
