"""Needs from the Owner's calendar and the ones they add by hand: a level by a time, before the car leaves.

An event counts when its title has the car tag (#tessi), or the plain #car tag while there is one car. The tag can
carry the level (#tessi 80%) or the trip (#tessi 250km). Otherwise the event's location gives the trip, and an event
with neither needs a full battery.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from enum import StrEnum
import hashlib
from math import asin, cos, radians, sin, sqrt
import re
from typing import Any

from .usage import Season, season

# Calendar events are read this far ahead.
LOOKAHEAD = timedelta(days=14)
# An all-day event needs the car ready by this time on its first day.
ALL_DAY_READY = time(7)
# Until trips in a season show its own use, a trip uses this much, and this much more in winter.
DEFAULT_KWH_PER_KM = 0.15
WINTER_FACTOR = 1.1
# Roads are longer than the straight line from home.
ROAD_FACTOR = 1.3
EARTH_RADIUS_KM = 6371.0
FULL = 100.0
PLAIN_TAG = "car"

TAG = re.compile(r"(?<![\w#])#(?P<tag>[\w-]+)(?:\s+(?P<amount>\d+(?:\.\d+)?)\s*(?P<unit>%|km)(?!\w))?", re.IGNORECASE)


class Source(StrEnum):
    """Where a need comes from."""

    CALENDAR = "calendar"
    MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class Place:
    """A point on the map."""

    latitude: float
    longitude: float


@dataclass(frozen=True, slots=True, kw_only=True)
class CalendarEvent:
    """A calendar event as Chargekeeper reads it."""

    calendar: str
    summary: str
    # Car tags count here too; the label comes from the summary alone.
    description: str
    start: datetime
    all_day: bool
    location: str | None

    @classmethod
    def from_response(cls, calendar: str, data: Mapping[str, Any], tz: tzinfo) -> CalendarEvent:
        """Read one event from calendar.get_events. An all-day event's start is a date."""
        raw = str(data["start"])
        all_day = len(raw) == len("2026-01-01")
        start = (
            datetime.combine(date.fromisoformat(raw), time(), tz) if all_day else datetime.fromisoformat(raw)
        ).astimezone(tz)
        return cls(
            calendar=calendar,
            summary=str(data.get("summary") or ""),
            description=str(data.get("description") or ""),
            start=start,
            all_day=all_day,
            location=data.get("location") or None,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Manual:
    """A need the Owner added: a level, a trip or else a full battery, by a time."""

    id: str
    at: datetime
    label: str
    level: float | None = None
    km: float | None = None

    def to_json(self) -> dict[str, Any]:
        """The need as stored in the car's entry."""
        return {"id": self.id, "at": self.at.isoformat(), "label": self.label, "level": self.level, "km": self.km}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Manual:
        """The need from the car's entry."""
        return cls(
            id=data["id"],
            at=datetime.fromisoformat(data["at"]),
            label=data["label"],
            level=data["level"],
            km=data["km"],
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Need:
    """A level the car must reach before an event or a need the Owner added."""

    id: str
    source: Source
    label: str
    at: datetime
    ready_by: datetime
    level: float
    # Why this level, for the Owner.
    basis: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Ignored:
    """A tagged event that gives no need, and why."""

    label: str
    at: datetime
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Context:
    """What turns events into needs."""

    now: datetime
    tz: tzinfo
    tag: str
    # Whether the plain #car tag means this car: only while there is one car.
    only_car: bool
    ready_before: timedelta
    reserve_floor: float
    capacity_kwh: float
    # Each season's own kWh per km, once trips in it show one.
    learned: Mapping[Season, float]
    home: Place
    # Each location looked up so far, None when the map does not know it.
    places: Mapping[str, Place | None]


def kwh_per_km(learned: Mapping[Season, float], day: date) -> float:
    """The energy a km takes on a day: the season's own, or the default with the winter factor."""
    if (rate := learned.get(season(day))) is not None:
        return rate
    return DEFAULT_KWH_PER_KM * (WINTER_FACTOR if season(day) is Season.WINTER else 1.0)


def winter_factor(learned: Mapping[Season, float]) -> float:
    """How much more a km takes in winter: learned once trips show both seasons."""
    if Season.WINTER in learned and Season.SUMMER in learned:
        return learned[Season.WINTER] / learned[Season.SUMMER]
    return WINTER_FACTOR


def distance_km(start: Place, end: Place) -> float:
    """The straight line between two places."""
    lat1, lat2 = radians(start.latitude), radians(end.latitude)
    half = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin(radians(end.longitude - start.longitude) / 2) ** 2
    return 2 * EARTH_RADIUS_KM * asin(sqrt(half))


def trip_level(context: Context, km: float, day: date) -> float:
    """The level a trip needs: the reserve floor plus the trip, at most full."""
    return min(FULL, context.reserve_floor + km * kwh_per_km(context.learned, day) / context.capacity_kwh * 100)


def needs(
    context: Context, events: Sequence[CalendarEvent], manual: Sequence[Manual]
) -> tuple[tuple[Need, ...], tuple[Ignored, ...]]:
    """The needs from tagged events and the Owner's own, soonest first, and the tagged events that give none."""
    found: list[Need] = []
    ignored: list[Ignored] = []
    for event in events:
        if event.start <= context.now:
            continue
        in_title = _tag(context, event.summary)
        match = in_title or _tag(context, event.description)
        if match is None:
            if _plain(event.summary) or _plain(event.description):
                ignored.append(
                    Ignored(label=_label(event.summary), at=event.start, reason="Plain #car with several cars")
                )
            continue
        found.append(_event_need(context, event, match, label=_label(event.summary, in_title)))
    found.extend(_manual_need(context, need) for need in manual if need.at > context.now)
    found.sort(key=lambda need: (need.ready_by, -need.level))
    return tuple(found), tuple(ignored)


def _tag(context: Context, summary: str) -> re.Match[str] | None:
    """The first tag in the text that means this car."""
    own = context.tag.removeprefix("#").casefold()
    for match in TAG.finditer(summary):
        tag = match.group("tag").casefold()
        if tag == own or (tag == PLAIN_TAG and context.only_car):
            return match
    return None


def mentions_car(tag: str, event: CalendarEvent) -> bool:
    """Whether the title or description carries this car's tag or the plain car tag."""
    own = tag.removeprefix("#").casefold()
    text = f"{event.summary}\n{event.description}"
    return any(match.group("tag").casefold() in {own, PLAIN_TAG} for match in TAG.finditer(text))


def _plain(summary: str) -> bool:
    return any(match.group("tag").casefold() == PLAIN_TAG for match in TAG.finditer(summary))


def _label(summary: str, match: re.Match[str] | None = None) -> str:
    text = TAG.sub("", summary) if match is None else summary[: match.start()] + summary[match.end() :]
    return " ".join(text.split()).strip(" -–") or "Calendar event"  # noqa: RUF001


def _event_need(context: Context, event: CalendarEvent, match: re.Match[str], *, label: str) -> Need:
    day = event.start.date()
    if (amount := match.group("amount")) is not None and match.group("unit") == "%":
        level, basis = min(FULL, float(amount)), f"{float(amount):g}% in tag"
    elif amount is not None:
        level, basis = trip_level(context, float(amount), day), f"{float(amount):g} km in tag"
    elif event.location is None:
        level, basis = FULL, "No trip given: full"
    elif (place := context.places.get(event.location)) is None:
        known = event.location in context.places
        level, basis = FULL, "Location not found: full" if known else "Location not looked up yet: full"
    else:
        one_way = distance_km(context.home, place) * ROAD_FACTOR
        level, basis = trip_level(context, 2 * one_way, day), f"Location: 2 × {one_way:.0f} km"  # noqa: RUF001
    if match.group("tag").casefold() == PLAIN_TAG:
        basis = f"Plain #car, one car. {basis}"
    ready_by = datetime.combine(day, ALL_DAY_READY, context.tz) if event.all_day else event.start - context.ready_before
    digest = hashlib.sha256(f"{event.calendar}|{event.summary}|{event.start.isoformat()}".encode()).hexdigest()
    return Need(
        id=f"cal-{digest[:10]}",
        source=Source.CALENDAR,
        label=label,
        at=event.start,
        ready_by=max(ready_by, context.now),
        level=level,
        basis=basis,
    )


def _manual_need(context: Context, need: Manual) -> Need:
    if need.level is not None:
        level, basis = need.level, f"{need.level:g}% asked"
    elif need.km is not None:
        level, basis = trip_level(context, need.km, need.at.astimezone(context.tz).date()), f"{need.km:g} km asked"
    else:
        level, basis = FULL, "No trip given: full"
    return Need(
        id=need.id,
        source=Source.MANUAL,
        label=need.label,
        at=need.at,
        ready_by=max(need.at - context.ready_before, context.now),
        level=level,
        basis=basis,
    )
