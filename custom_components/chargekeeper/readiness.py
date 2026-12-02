"""The readiness report: how the car would have done had it charged to the shadow plan, from the levels it logged.

The plan's level is the logged level, plus what the shadow plan charged, less what the car charged at home.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, tzinfo

from .planner import FULL, Charge
from .sessions import ChargeSession
from .usage import Trip

type Level = tuple[datetime, float]


@dataclass(frozen=True, slots=True, kw_only=True)
class Readiness:
    """Over the logged days: the days the plan kept the car ready, and the hours each spent above the band."""

    days: int
    ready_days: int
    hours_above: int
    planned_hours_above: int

    @property
    def less_time_above(self) -> float | None:
        """How much less time the plan spent above the band, in percent. None with no time above."""
        if self.hours_above == 0:
            return None
        return (self.hours_above - self.planned_hours_above) / self.hours_above * 100


def _share(start: datetime, end: datetime, at: datetime) -> float:
    """How much of a charge from start to end is done at a time."""
    if at <= start:
        return 0.0
    if at >= end:
        return 1.0
    return (at - start) / (end - start)


def _added(shadow: Sequence[Charge], sessions: Sequence[ChargeSession], at: datetime) -> float:
    """What the shadow plan charged by a time, less what the car charged at home."""
    planned = sum((c.level_to - c.level_from) * _share(c.start, c.end, at) for c in shadow)
    actual = sum((s.level_after - s.level_before) * _share(s.started_at, s.ended_at, at) for s in sessions if s.at_home)
    return planned - actual


def planned_levels(levels: Sequence[Level], shadow: Sequence[Charge], sessions: Sequence[ChargeSession]) -> list[Level]:
    """Each logged level as the shadow plan would have had it."""
    if not levels:
        return []
    start = _added(shadow, sessions, levels[0][0])
    return [(at, min(FULL, max(0.0, level + _added(shadow, sessions, at) - start))) for at, level in levels]


def _level_at(levels: Sequence[Level], at: datetime) -> float:
    """The last level logged by a time, or the first one."""
    found = levels[0][1]
    for logged, level in levels:
        if logged > at:
            break
        found = level
    return found


def readiness(
    levels: Sequence[Level],
    shadow: Sequence[Charge],
    sessions: Sequence[ChargeSession],
    trips: Sequence[Trip],
    *,
    reserve_floor: float,
    band_high: float,
    tz: tzinfo,
) -> Readiness:
    """A day is ready when each trip that left on it would have kept the reserve floor."""
    planned = planned_levels(levels, shadow, sessions)
    days: set[date] = {at.astimezone(tz).date() for at, _ in levels}
    short: set[date] = set()
    for trip in trips:
        day = trip.left_at.astimezone(tz).date()
        if day in days and _level_at(planned, trip.left_at) - trip.used_percent < reserve_floor:
            short.add(day)
    return Readiness(
        days=len(days),
        ready_days=len(days - short),
        hours_above=sum(level > band_high for _, level in levels),
        planned_hours_above=sum(level > band_high for _, level in planned),
    )


def summary(name: str, learned: int, window: int, report: Readiness, band_high: float) -> str:
    """The report in a sentence. Until the window is learned, departures are guesses, so it says so instead."""
    if learned < window:
        return f"Only {learned} of {window} days are learned, so departures are still guesses."
    return f"{name} is ready for Active mode: {outcome(learned, report, band_high)}"


def outcome(learned: int, report: Readiness, band_high: float) -> str:
    """How the shadow plans did, once the window is learned."""
    text = f"{learned} days learned. Its plans would have kept you ready on {report.ready_days} of {report.days} days"
    if (less := report.less_time_above) is None:
        return f"{text}."
    more_or_less = "less" if less >= 0 else "more"
    return f"{text} and spent {abs(less):.0f}% {more_or_less} time above {band_high:g}%."
