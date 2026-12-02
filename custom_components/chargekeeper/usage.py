"""How the car is used, from its polled level, location and odometer. The recorder feeds each poll to step()."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from statistics import median, quantiles
from typing import Any

from .const import Role
from .sessions import HOME, Poll

# Chargekeeper learns from the last four weeks.
WINDOW_DAYS = 28

# A regular weekday needs three of them, so fewer complete days than this cannot show a commuter.
LEARNING_DAYS = 21

# A weekday is a regular departure day when the car leaves on most of them, at much the same time.
REGULAR_SHARE = 0.75
MIN_WEEKDAY_DAYS = 3
REGULAR_SPREAD_MINUTES = 60

# A commuter leaves at a regular time on at least this many weekdays.
COMMUTER_WEEKDAYS = 3

USAGE_ROLES = (Role.LEVEL, Role.LOCATION, Role.ODOMETER)

# Winter is November to March. A season's own kWh per km counts once trips in it cover this distance.
WINTER_MONTHS = frozenset({11, 12, 1, 2, 3})
SEASON_KM = 500.0

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class Pattern(StrEnum):
    """How regular the car's departures are."""

    LEARNING = "learning"
    COMMUTER = "commuter"
    IRREGULAR = "irregular"


class Season(StrEnum):
    """Part of the year with its own energy use: more in the cold."""

    WINTER = "winter"
    SUMMER = "summer"


def season(day: date) -> Season:
    """The season a day falls in."""
    return Season.WINTER if day.month in WINTER_MONTHS else Season.SUMMER


@dataclass(frozen=True, slots=True)
class Driven:
    """Everything trips used in one season, kept for good: level used and distance."""

    used_percent: float = 0.0
    km: float = 0.0


@dataclass(frozen=True, slots=True, kw_only=True)
class Trip:
    """A usage period: the car away from home, from departure to return."""

    left_at: datetime
    returned_at: datetime
    used_percent: float
    km: float | None

    def to_json(self) -> dict[str, Any]:
        """The trip as stored."""
        return {
            "left_at": self.left_at.isoformat(),
            "returned_at": self.returned_at.isoformat(),
            "used_percent": self.used_percent,
            "km": self.km,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Trip:
        """A stored trip."""
        return cls(
            left_at=datetime.fromisoformat(data["left_at"]),
            returned_at=datetime.fromisoformat(data["returned_at"]),
            used_percent=data["used_percent"],
            km=data["km"],
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Away:
    """A trip in progress."""

    left_at: datetime
    used_percent: float
    odometer_km: float | None

    def to_json(self) -> dict[str, Any]:
        """The trip in progress as stored."""
        return {"left_at": self.left_at.isoformat(), "used_percent": self.used_percent, "odometer_km": self.odometer_km}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Away:
        """A stored trip in progress."""
        return cls(
            left_at=datetime.fromisoformat(data["left_at"]),
            used_percent=data["used_percent"],
            odometer_km=data["odometer_km"],
        )


@dataclass(frozen=True, slots=True)
class Usage:
    """The last value of each role and the last four weeks of use: level used each day, departures and trips."""

    values: Mapping[Role, str]
    first_day: date | None
    days: Mapping[date, float]
    departures: tuple[datetime, ...]
    away: Away | None
    trips: tuple[Trip, ...]
    seasons: Mapping[Season, Driven] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        """The usage as stored."""
        return {
            "values": {role.value: value for role, value in self.values.items()},
            "first_day": None if self.first_day is None else self.first_day.isoformat(),
            "days": {day.isoformat(): used for day, used in self.days.items()},
            "departures": [departure.isoformat() for departure in self.departures],
            "away": None if self.away is None else self.away.to_json(),
            "trips": [trip.to_json() for trip in self.trips],
            "seasons": {name.value: [driven.used_percent, driven.km] for name, driven in self.seasons.items()},
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Usage:
        """Stored usage."""
        return cls(
            values={Role(role): value for role, value in data["values"].items()},
            first_day=None if data["first_day"] is None else date.fromisoformat(data["first_day"]),
            days={date.fromisoformat(day): used for day, used in data["days"].items()},
            departures=tuple(datetime.fromisoformat(departure) for departure in data["departures"]),
            away=None if data["away"] is None else Away.from_json(data["away"]),
            trips=tuple(Trip.from_json(trip) for trip in data["trips"]),
            # Before 0.6.0 nothing was kept per season.
            seasons={Season(name): Driven(*driven) for name, driven in data.get("seasons", {}).items()},
        )


EMPTY = Usage(values={}, first_day=None, days={}, departures=(), away=None, trips=())


def step(usage: Usage, poll: Poll, tz: tzinfo) -> Usage:
    """The usage after one poll. Days are the Owner's local days."""
    before = usage.values
    after = {**before, **poll.values}
    day = poll.at.astimezone(tz).date()
    days = dict(usage.days)
    departures = usage.departures
    away = usage.away
    trips = usage.trips
    seasons = usage.seasons
    used = _drop(before, after)
    if used:
        days[day] = days.get(day, 0.0) + used
    if before.get(Role.LOCATION) == HOME and after[Role.LOCATION] != HOME:
        departures = (*departures, poll.at)
        away = Away(left_at=poll.at, used_percent=used, odometer_km=_odometer(before))
    elif away is not None and after.get(Role.LOCATION) == HOME:
        odometer = _odometer(after)
        km = None if odometer is None or away.odometer_km is None else odometer - away.odometer_km
        trip = Trip(left_at=away.left_at, returned_at=poll.at, used_percent=away.used_percent + used, km=km)
        trips = (*trips, trip)
        if trip.km:
            driven = seasons.get(season(day), Driven())
            seasons = {**seasons, season(day): Driven(driven.used_percent + trip.used_percent, driven.km + trip.km)}
        away = None
    elif away is not None:
        away = replace(away, used_percent=away.used_percent + used)
    # Keep the window and the day before it, so a profile always has four complete weeks to read.
    oldest = day - timedelta(days=WINDOW_DAYS + 1)
    return Usage(
        values=after,
        first_day=usage.first_day or day,
        days={kept: used for kept, used in days.items() if kept >= oldest},
        departures=tuple(departure for departure in departures if departure.astimezone(tz).date() >= oldest),
        away=away,
        trips=tuple(trip for trip in trips if trip.left_at.astimezone(tz).date() >= oldest),
        seasons=seasons,
    )


def _drop(before: Mapping[Role, str], after: Mapping[Role, str]) -> float:
    """How far the level fell in this poll. A rise is charging, not use."""
    if Role.LEVEL not in before or Role.LEVEL not in after:
        return 0.0
    return max(float(before[Role.LEVEL]) - float(after[Role.LEVEL]), 0.0)


def _odometer(values: Mapping[Role, str]) -> float | None:
    return None if Role.ODOMETER not in values else float(values[Role.ODOMETER])


@dataclass(frozen=True, slots=True, kw_only=True)
class Weekday:
    """When the car leaves on one weekday, from the first departure of each of those days."""

    days: int
    departures: int
    usual: time | None
    spread_minutes: float | None

    @property
    def regular(self) -> bool:
        """Whether the car leaves on most of these days, at much the same time."""
        return (
            self.days >= MIN_WEEKDAY_DAYS
            and self.departures >= REGULAR_SHARE * self.days
            and self.spread_minutes is not None
            and self.spread_minutes <= REGULAR_SPREAD_MINUTES
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Profile:
    """What the last four complete weeks show about the car's use."""

    days_learned: int
    # The use on each complete day in the window, in percent. A day without use is 0.
    daily_use: Mapping[date, float]
    daily_use_p90_percent: float | None
    daily_use_p90_kwh: float | None
    kwh_per_km: float | None
    # Each season whose trips cover SEASON_KM, with its own kWh per km.
    season_kwh_per_km: Mapping[Season, float]
    weekdays: tuple[Weekday, ...]
    pattern: Pattern
    next_departure: datetime | None


def profile(usage: Usage, now: datetime, capacity_kwh: float) -> Profile:
    """The profile at this moment. now is in the Owner's time zone; today is not complete, so it is left out."""
    days = _complete_days(usage, now.date())
    daily_use = {day: usage.days.get(day, 0.0) for day in days}
    p90 = _p90(list(daily_use.values()))
    weekdays = _weekdays(usage, days, now.tzinfo)
    pattern = _pattern(len(days), weekdays)
    window = set(days)
    trips = [trip for trip in usage.trips if trip.km and trip.left_at.astimezone(now.tzinfo).date() in window]
    km = sum(trip.km or 0.0 for trip in trips)
    return Profile(
        days_learned=len(days),
        daily_use=daily_use,
        daily_use_p90_percent=p90,
        daily_use_p90_kwh=None if p90 is None else p90 / 100 * capacity_kwh,
        kwh_per_km=None if not trips else sum(trip.used_percent for trip in trips) / 100 * capacity_kwh / km,
        season_kwh_per_km={
            name: driven.used_percent / 100 * capacity_kwh / driven.km
            for name, driven in usage.seasons.items()
            if driven.km >= SEASON_KM
        },
        weekdays=weekdays,
        pattern=pattern,
        next_departure=_next_departure(weekdays, now) if pattern is Pattern.COMMUTER else None,
    )


def _complete_days(usage: Usage, today: date) -> list[date]:
    """The complete days in the window. The first day was only seen in part."""
    if usage.first_day is None:
        return []
    first = max(usage.first_day + timedelta(days=1), today - timedelta(days=WINDOW_DAYS))
    return [first + timedelta(days=offset) for offset in range((today - first).days)]


def _p90(values: Sequence[float]) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return quantiles(values, n=10, method="inclusive")[8]


def _weekdays(usage: Usage, days: Sequence[date], tz: tzinfo | None) -> tuple[Weekday, ...]:
    first: dict[date, time] = {}
    for departure in usage.departures:
        local = departure.astimezone(tz)
        first.setdefault(local.date(), local.time())
    result = []
    for weekday in range(7):
        on = [day for day in days if day.weekday() == weekday]
        minutes = [_minutes(first[day]) for day in on if day in first]
        result.append(
            Weekday(
                days=len(on),
                departures=len(minutes),
                usual=None if not minutes else _time(median(minutes)),
                spread_minutes=_spread(minutes),
            )
        )
    return tuple(result)


def _spread(minutes: Sequence[float]) -> float | None:
    """The middle half of the departure times, so one early start does not hide a routine."""
    if len(minutes) < 2:
        return None
    lower, _, upper = quantiles(minutes, n=4, method="inclusive")
    return upper - lower


def _minutes(at: time) -> float:
    return at.hour * 60 + at.minute + at.second / 60


def _time(minutes: float) -> time:
    whole = round(minutes)
    return time(whole // 60, whole % 60)


def _pattern(days_learned: int, weekdays: Sequence[Weekday]) -> Pattern:
    if days_learned < LEARNING_DAYS:
        return Pattern.LEARNING
    if sum(weekday.regular for weekday in weekdays) >= COMMUTER_WEEKDAYS:
        return Pattern.COMMUTER
    return Pattern.IRREGULAR


def _next_departure(weekdays: Sequence[Weekday], now: datetime) -> datetime:
    """The next regular departure after now. A commuter has one within a week."""
    departures = []
    for offset in range(8):
        day = now.date() + timedelta(days=offset)
        weekday = weekdays[day.weekday()]
        if weekday.regular and weekday.usual is not None:
            departures.append(datetime.combine(day, weekday.usual, now.tzinfo))
    return min(at for at in departures if at > now)
