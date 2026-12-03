"""Solar: the surplus forecast, and following export with the charging current within the rate limits.

Spare power is what the house would export with the car's charging taken away: export plus the car's draw.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import floor
from typing import Any

# Single phase in the UK: each amp of charging current draws this many watts.
VOLTS = 230
# The lowest current a car charges at on AC.
MIN_AMPS = 6
# Zaptec asks for at most one change every 15 minutes, and frequent changes may end the car's session.
CURRENT_GAP = timedelta(minutes=15)
# Changes smaller than this are not worth a change.
MIN_CHANGE_AMPS = 1.0
# Below the lowest current, a low surplus this long pauses charging.
LOW_PAUSE = timedelta(minutes=10)
# What the house uses while the sun shines, taken from a production forecast to give the surplus.
HOUSE_W = 400.0
# Kasten and Czeplak: cloud cover N in eighths cuts clear-sky sun to 1 - 0.75 (N/8)^3.4.
CLOUD_CUT = 0.75
CLOUD_POWER = 3.4
# The surplus samples kept, so the learned clear sky covers the same four weeks as the usage profile.
SAMPLE_DAYS = 28
HOUR = timedelta(hours=1)


@dataclass(frozen=True, slots=True, kw_only=True)
class Sun:
    """The forecast surplus in one hour."""

    start: datetime
    kwh: float

    @property
    def end(self) -> datetime:
        """When the hour ends."""
        return self.start + HOUR

    def to_json(self) -> dict[str, Any]:
        """As stored and shown."""
        return {"start": self.start.isoformat(), "kwh": self.kwh}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Sun:
        """From the store."""
        return cls(start=datetime.fromisoformat(data["start"]), kwh=data["kwh"])


def chargeable(sun: Sun, import_w: float) -> bool:
    """Whether the car can charge from the hour's surplus: the lowest current, less the import allowed."""
    return sun.kwh * 1000 + import_w >= MIN_AMPS * VOLTS


def from_production(periods: Iterable[Mapping[str, float]], house_w: float = HOUSE_W) -> tuple[Sun, ...]:
    """The surplus each hour from production forecasts in Wh per hour, such as one per roof face, added up."""
    hours: dict[datetime, float] = {}
    for wh_hours in periods:
        for at, wh in wh_hours.items():
            start = datetime.fromisoformat(at).replace(minute=0, second=0, microsecond=0)
            hours[start] = hours.get(start, 0.0) + wh
    return tuple(Sun(start=start, kwh=max(0.0, (wh - house_w) / 1000)) for start, wh in sorted(hours.items()) if wh > 0)


def clear_sky(samples: Sequence[tuple[datetime, float]]) -> dict[int, float]:
    """The surplus on a clear day for each local hour: the most seen in that hour, in kW."""
    found: dict[int, float] = {}
    for at, kw in samples:
        found[at.hour] = max(found.get(at.hour, 0.0), kw)
    return found


def from_weather(clear: Mapping[int, float], cloud: Iterable[tuple[datetime, float]]) -> tuple[Sun, ...]:
    """The surplus each hour learned from the clear sky seen and the forecast cloud cover in %."""
    found = []
    for start, percent in cloud:
        sun = clear.get(start.hour, 0.0) * (1 - CLOUD_CUT * (percent / 100) ** CLOUD_POWER)
        if sun > 0:
            found.append(Sun(start=start, kwh=sun))
    return tuple(found)


def sample(samples: Sequence[tuple[datetime, float]], at: datetime, kw: float) -> tuple[tuple[datetime, float], ...]:
    """The surplus samples with one more, the most in each hour, dropping those older than the window."""
    hour = at.replace(minute=0, second=0, microsecond=0)
    since = hour - timedelta(days=SAMPLE_DAYS)
    most = max([kw, *(seen for start, seen in samples if start == hour)])
    return (*((start, seen) for start, seen in samples if since < start != hour), (hour, most))


@dataclass(frozen=True, slots=True)
class Follow:
    """What following export remembers between checks: since when the surplus was high enough to start, or too low."""

    above_since: datetime | None = None
    low_since: datetime | None = None

    def to_json(self) -> dict[str, Any]:
        """As stored."""
        return {
            "above_since": None if self.above_since is None else self.above_since.isoformat(),
            "low_since": None if self.low_since is None else self.low_since.isoformat(),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Follow:
        """From the store."""
        return cls(
            above_since=None if data["above_since"] is None else datetime.fromisoformat(data["above_since"]),
            low_since=None if data["low_since"] is None else datetime.fromisoformat(data["low_since"]),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Rules:
    """When following export starts and pauses: the Owner's solar settings."""

    start_w: float
    start_after: timedelta
    import_w: float


@dataclass(frozen=True, slots=True, kw_only=True)
class Want:
    """What following export wants now: to charge or not, and the current to charge at."""

    charging: bool
    # None keeps the current as it is.
    amps: int | None
    follow: Follow


def spare_w(export_w: float, amps: float | None) -> float:
    """The surplus: export plus the car's draw while it charges."""
    return export_w + (0.0 if amps is None else amps * VOLTS)


def follow(
    now: datetime,
    export_w: float,
    amps: float | None,
    *,
    max_amps: int,
    rules: Rules,
    remembered: Follow,
) -> Want:
    """Follow export: start once the surplus stays high, track it in whole amps, pause once it stays low.

    amps is the current the car charges at, or None when it is not charging.
    """
    spare = spare_w(export_w, amps)
    exact = min(float(max_amps), max(float(MIN_AMPS), spare / VOLTS))
    wanted = floor(exact)
    if amps is None:
        above_since = (remembered.above_since or now) if spare >= rules.start_w else None
        start = above_since is not None and now - above_since >= rules.start_after
        return Want(charging=start, amps=wanted if start else None, follow=Follow(above_since=above_since))
    low = spare + rules.import_w < MIN_AMPS * VOLTS
    low_since = (remembered.low_since or now) if low else None
    if low_since is not None and now - low_since >= LOW_PAUSE:
        # Kept, so a pause the rest held back goes at the next check.
        return Want(charging=False, amps=None, follow=Follow(low_since=low_since))
    # Measured against the exact current, so a surplus that wobbles across a whole amp changes nothing.
    change = abs(exact - amps) >= MIN_CHANGE_AMPS
    return Want(charging=True, amps=wanted if change else None, follow=Follow(low_since=low_since))
