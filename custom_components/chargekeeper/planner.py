"""The charge plan: hard limits first, then each need met by the cheapest late block that finishes in time.

The plan never asks the car. In Passive mode it is a shadow plan: Chargekeeper records it and compares it with what
the car did.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from statistics import fmean, quantiles
from typing import Any

from .chemistry import Chemistry
from .sessions import ChargeSession
from .solar import Sun, chargeable
from .tariff import Slot, block_cost, cheapest_block
from .usage import LEARNING_DAYS, WEEKDAYS, Pattern, Profile

HORIZON = timedelta(days=7)
# With no regular departure, the car is ready by this time each morning in case it leaves.
MORNING = time(7)
# The forecast takes a day's use at its usual departure, or at midday on days without one.
MIDDAY = time(12)
CALIBRATION_EVERY = timedelta(days=7)
FULL = 100.0
# A session that ends this high counts as a full charge.
FULL_ENOUGH = 99.0
# A session that ends this high counts as this week's calibration charge, even a near miss, so it is not retried daily.
CALIBRATED = 95.0
PERCENTILES = (75, 90, 95)
MAX_READY_BEFORE_MINUTES = 240
MAX_SOLAR_START_W = 10000
MAX_SOLAR_START_MINUTES = 60
MAX_SOLAR_IMPORT_W = 2000
MAX_SOLAR_MARGIN = 100
# The shadow plans kept, so a comparison covers the same four weeks as the usage profile.
SHADOW_DAYS = 28


class PlanError(ValueError):
    """The settings cannot be used as given."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Settings:
    """The car's hard limits and how it charges for them."""

    reserve_floor: float
    band_low: float
    band_high: float
    # The day of use the car stays ready for: p90 is a day of use only one day in ten exceeds.
    readiness_percentile: int
    calibration: bool
    ready_before: timedelta
    # Charge from spare solar. On by default: it only acts once a grid export sensor is mapped.
    solar: bool = True
    # Spare solar starts a charge once it stays above this long enough.
    solar_start_w: float = 1400
    solar_start_after: timedelta = timedelta(minutes=10)
    # The grid import allowed at the lowest current before charging pauses.
    solar_import_w: float = 300
    # The car waits for sun only when the forecast surplus beats the need by this much, in %.
    solar_margin: float = 30

    def to_json(self) -> dict[str, Any]:
        """The settings as stored and shown."""
        return {
            "reserve_floor": self.reserve_floor,
            "band_low": self.band_low,
            "band_high": self.band_high,
            "readiness_percentile": self.readiness_percentile,
            "calibration": self.calibration,
            "ready_before_minutes": round(self.ready_before.total_seconds() / 60),
            "solar": self.solar,
            "solar_start_w": self.solar_start_w,
            "solar_start_minutes": round(self.solar_start_after.total_seconds() / 60),
            "solar_import_w": self.solar_import_w,
            "solar_margin": self.solar_margin,
        }


# From docs/research/battery.md.
DEFAULTS: Mapping[Chemistry, Settings] = {
    Chemistry.LFP: Settings(
        reserve_floor=20,
        band_low=30,
        band_high=60,
        readiness_percentile=90,
        calibration=True,
        ready_before=timedelta(hours=1),
    ),
    Chemistry.NMC_NCA: Settings(
        reserve_floor=20,
        band_low=30,
        band_high=55,
        readiness_percentile=90,
        calibration=False,
        ready_before=timedelta(hours=1),
    ),
}


def settings(chemistry: Chemistry, overrides: Mapping[str, Any]) -> Settings:
    """The chemistry's defaults with the Owner's overrides. A chemistry change moves every setting not overridden."""
    data = DEFAULTS[chemistry].to_json() | dict(overrides)
    chosen = Settings(
        reserve_floor=float(data["reserve_floor"]),
        band_low=float(data["band_low"]),
        band_high=float(data["band_high"]),
        readiness_percentile=int(data["readiness_percentile"]),
        calibration=bool(data["calibration"]),
        ready_before=timedelta(minutes=data["ready_before_minutes"]),
        solar=bool(data["solar"]),
        solar_start_w=float(data["solar_start_w"]),
        solar_start_after=timedelta(minutes=data["solar_start_minutes"]),
        solar_import_w=float(data["solar_import_w"]),
        solar_margin=float(data["solar_margin"]),
    )
    if not 0 <= chosen.reserve_floor <= chosen.band_low < chosen.band_high <= FULL:
        raise PlanError("Keep 0 ≤ reserve floor ≤ band low < band high ≤ 100.")
    if chosen.readiness_percentile not in PERCENTILES:
        raise PlanError(f"The readiness margin is a p75, p90 or p95 day, not p{chosen.readiness_percentile}.")
    if not timedelta(0) <= chosen.ready_before <= timedelta(minutes=MAX_READY_BEFORE_MINUTES):
        raise PlanError(f"Ready before need is 0 to {MAX_READY_BEFORE_MINUTES} minutes.")
    if not 0 <= chosen.solar_start_w <= MAX_SOLAR_START_W:
        raise PlanError(f"Solar starts above 0 to {MAX_SOLAR_START_W} W.")
    if not timedelta(0) <= chosen.solar_start_after <= timedelta(minutes=MAX_SOLAR_START_MINUTES):
        raise PlanError(f"Solar starts after 0 to {MAX_SOLAR_START_MINUTES} minutes.")
    if not 0 <= chosen.solar_import_w <= MAX_SOLAR_IMPORT_W:
        raise PlanError(f"The import allowed on solar is 0 to {MAX_SOLAR_IMPORT_W} W.")
    if not 0 <= chosen.solar_margin <= MAX_SOLAR_MARGIN:
        raise PlanError(f"The solar margin is 0 to {MAX_SOLAR_MARGIN}%.")
    return chosen


class Reason(StrEnum):
    """Why the car needs a level by a time."""

    MORNING = "morning"
    DEPARTURE = "departure"
    CALIBRATION = "calibration"
    # A tagged calendar event or a need the Owner added.
    EVENT = "event"


@dataclass(frozen=True, slots=True, kw_only=True)
class Need:
    """A level the car must reach by a time."""

    ready_by: datetime
    level: float
    reason: Reason
    label: str
    # Names the need across replans, so the Owner can skip it: the event's id, or the reason and the day.
    key: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Use:
    """Use the forecast expects, as a drop in level at one time. The car is away from then until its next charge."""

    at: datetime
    percent: float


@dataclass(frozen=True, slots=True, kw_only=True)
class Charge:
    """One planned charge: a contiguous block at the car's charging power."""

    start: datetime
    end: datetime
    level_from: float
    level_to: float
    # The level of the need it meets: the charge limit while it runs. Replans move level_to, not this.
    need_level: float
    energy_kwh: float
    # None without a tariff.
    cost: float | None
    label: str
    # The key of the need it meets. Empty in charges logged before needs had keys.
    need: str
    # The block could not fit before the need, so it runs from the earliest start and falls short.
    short: bool
    # From spare solar: the car follows export through the block. Its cost is the export it gives up.
    solar: bool = False
    # A solar charge: the energy the forecast surplus puts into the battery over the block.
    surplus_kwh: float | None = None

    def to_json(self) -> dict[str, Any]:
        """The charge as stored in the shadow log."""
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "level_from": self.level_from,
            "level_to": self.level_to,
            "need_level": self.need_level,
            "energy_kwh": self.energy_kwh,
            "cost": self.cost,
            "label": self.label,
            "need": self.need,
            "short": self.short,
            "solar": self.solar,
            "surplus_kwh": self.surplus_kwh,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Charge:
        """A stored charge."""
        return cls(
            start=datetime.fromisoformat(data["start"]),
            end=datetime.fromisoformat(data["end"]),
            level_from=data["level_from"],
            level_to=data["level_to"],
            # Charges logged before they kept their need's level aimed for where they end.
            need_level=data.get("need_level", data["level_to"]),
            energy_kwh=data["energy_kwh"],
            cost=data["cost"],
            label=data["label"],
            need=data.get("need", ""),
            short=data["short"],
            solar=data.get("solar", False),
            surplus_kwh=data.get("surplus_kwh"),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Situation:
    """Everything the plan reads."""

    now: datetime
    tz: tzinfo
    level: float
    capacity_kwh: float
    # Into the battery.
    power_kw: float
    # Energy into the battery as a share of energy from the wall.
    efficiency: float
    settings: Settings
    profile: Profile
    last_full: datetime | None
    # None without a tariff.
    slots: Sequence[Slot] | None
    # Needs from the calendar and the Owner, as Reason.EVENT.
    events: Sequence[Need] = ()
    # The keys of needs the Owner said the car will not drive for.
    skipped: frozenset[str] = frozenset()
    # The forecast surplus each hour. Empty without a grid export sensor or a forecast.
    sun: Sequence[Sun] = ()
    # What a kWh exported earns. None without a tariff.
    export_price: float | None = None
    # When the level was last seen, if the car has not reported it since: the plan assumes it. None when reported.
    level_seen_at: datetime | None = None
    # How much earlier a calibration charge starts than its energy needs, learned from past calibration charges.
    calibration_buffer: timedelta = timedelta()
    # The keys of needs whose grid charge has started: it runs on from now rather than move later.
    running: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    """The charges for the next week and what they rest on."""

    planned_at: datetime
    tz: tzinfo
    settings: Settings
    pattern: Pattern
    days_learned: int
    margin: float
    ready_level: float
    calibration_due: datetime | None
    # The event need at full that does the calibration's work, if any.
    calibration_replaced_by: Need | None
    needs: tuple[Need, ...]
    charges: tuple[Charge, ...]
    forecast: tuple[tuple[datetime, float], ...]
    # None without a tariff; True when every slot costs the same.
    flat: bool | None
    # The forecast surplus the plan rests on.
    sun: tuple[Sun, ...] = ()
    # The grid charge booked behind each solar charge, should the sun fall short. The forecast leaves them out.
    fallbacks: tuple[Charge, ...] = ()
    # When the assumed level was last seen. None when the car reported it.
    level_seen_at: datetime | None = None
    calibration_buffer: timedelta = timedelta()


def margin(daily_use: Mapping[date, float], percentile: int) -> float:
    """The day of use the car stays ready for, in percent. Zero before any day is learned."""
    values = list(daily_use.values())
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    return quantiles(values, n=100, method="inclusive")[percentile - 1]


def last_full(sessions: Sequence[ChargeSession]) -> datetime | None:
    """When the car last finished a calibration charge, anywhere: a full charge or a near miss."""
    return max((session.ended_at for session in sessions if session.level_after >= CALIBRATED), default=None)


def plan(situation: Situation) -> Plan:
    """The plan for the next week."""
    now, chosen = situation.now, situation.settings
    margin_percent = margin(situation.profile.daily_use, chosen.readiness_percentile)
    ready_level = min(FULL, max(chosen.band_low, chosen.reserve_floor + margin_percent))
    departures = _departures(situation, ready_level)
    # A skipped event cannot stand in for the calibration charge either.
    events = [
        need for need in situation.events if now <= need.ready_by <= now + HORIZON and need.key not in situation.skipped
    ]
    needs = [
        need
        for need in [*departures, *_mornings(situation, ready_level, departures)]
        if need.key not in situation.skipped
    ] + events
    due = replaced = None
    if chosen.calibration:
        due = now if situation.last_full is None else max(now, situation.last_full + CALIBRATION_EVERY)
        # A full charge for an event after calibration is due is the calibration charge.
        replaced = next((need for need in events if need.level >= FULL_ENOUGH and need.ready_by >= due), None)
        calibration = None if replaced is not None else _calibration(due, needs)
        if calibration is not None and calibration.key not in situation.skipped:
            needs.append(calibration)
    # Of needs at one time, the highest first: it meets the others too.
    needs.sort(key=lambda need: (need.ready_by, -need.level))
    uses = _uses(situation)
    slots = situation.slots or [Slot(start=now, end=now + HORIZON + timedelta(days=1), price=0.0)]
    charges: list[Charge] = []
    fallbacks: list[Charge] = []
    for need in needs:
        charge, fallback = _charge(situation, need, uses, charges, slots)
        charges.extend([] if charge is None else [charge])
        fallbacks.extend([] if fallback is None else [fallback])
    return Plan(
        planned_at=now,
        tz=situation.tz,
        settings=chosen,
        pattern=situation.profile.pattern,
        days_learned=situation.profile.days_learned,
        margin=margin_percent,
        ready_level=ready_level,
        calibration_due=due,
        calibration_replaced_by=replaced,
        needs=tuple(needs),
        charges=tuple(charges),
        forecast=_forecast(situation, uses, charges),
        flat=None if situation.slots is None else len({slot.price for slot in situation.slots}) == 1,
        sun=tuple(situation.sun),
        fallbacks=tuple(fallbacks),
        level_seen_at=situation.level_seen_at,
        calibration_buffer=situation.calibration_buffer if chosen.calibration else timedelta(),
    )


def _days(situation: Situation) -> list[date]:
    today = situation.now.astimezone(situation.tz).date()
    return [today + timedelta(days=offset) for offset in range(HORIZON.days + 1)]


def _in_horizon(situation: Situation, at: datetime) -> bool:
    return situation.now < at <= situation.now + HORIZON


def _departures(situation: Situation, ready_level: float) -> list[Need]:
    """A commuter is at the ready level a set time before each regular departure."""
    if situation.profile.pattern is not Pattern.COMMUTER:
        return []
    needs = []
    for day in _days(situation):
        weekday = situation.profile.weekdays[day.weekday()]
        if not weekday.regular or weekday.usual is None:
            continue
        leaves = datetime.combine(day, weekday.usual, situation.tz)
        if _in_horizon(situation, leaves):
            label = f"Leaves {WEEKDAYS[day.weekday()].title()} {weekday.usual:%H:%M}"
            ready_by = max(leaves - situation.settings.ready_before, situation.now)
            needs.append(
                Need(ready_by=ready_by, level=ready_level, reason=Reason.DEPARTURE, label=label, key=f"departure-{day}")
            )
    return needs


def _mornings(situation: Situation, ready_level: float, departures: Sequence[Need]) -> list[Need]:
    """On days without a regular departure the car may leave at any time, so it is ready each morning."""
    leaving = {need.ready_by.astimezone(situation.tz).date() for need in departures}
    needs = []
    for day in _days(situation):
        at = datetime.combine(day, MORNING, situation.tz)
        if day not in leaving and _in_horizon(situation, at):
            label = f"Ready {WEEKDAYS[day.weekday()].title()} morning"
            needs.append(Need(ready_by=at, level=ready_level, reason=Reason.MORNING, label=label, key=f"morning-{day}"))
    return needs


def _calibration(due: datetime, needs: Sequence[Need]) -> Need | None:
    """The weekly full charge finishes at the first need once it is due, so the car sits full only briefly."""
    ready_by = min((need.ready_by for need in needs if need.ready_by >= due), default=None)
    if ready_by is None:
        return None
    key = f"{Reason.CALIBRATION}-{ready_by.date()}"
    return Need(ready_by=ready_by, level=FULL, reason=Reason.CALIBRATION, label="Weekly calibration charge", key=key)


def _uses(situation: Situation) -> list[Use]:
    """The use the forecast expects: each weekday's mean use, at its usual departure."""
    daily = situation.profile.daily_use
    overall = fmean(daily.values()) if daily else 0.0
    uses = []
    for day in _days(situation):
        on = [used for learned, used in daily.items() if learned.weekday() == day.weekday()]
        percent = fmean(on) if on else overall
        usual = situation.profile.weekdays[day.weekday()].usual
        at = datetime.combine(day, usual or MIDDAY, situation.tz)
        if percent > 0 and _in_horizon(situation, at):
            uses.append(Use(at=at, percent=percent))
    return uses


def _level_at(
    situation: Situation, uses: Sequence[Use], charges: Sequence[Charge], at: datetime, *, after_use: bool = True
) -> float:
    """The level the forecast expects at a time, with the charges planned so far."""
    level = situation.level
    for use in uses:
        if use.at < at or (after_use and use.at == at):
            level -= use.percent
    for charge in charges:
        if charge.start < at:
            done = (min(at, charge.end) - charge.start) / (charge.end - charge.start)
            level += done * (charge.level_to - charge.level_from)
    return level


def _charge(
    situation: Situation, need: Need, uses: Sequence[Use], charges: Sequence[Charge], slots: Sequence[Slot]
) -> tuple[Charge | None, Charge | None]:
    """The charge that meets the need, and the grid fallback behind a solar charge.

    No charge when the car already meets the need or no time is left.
    """
    expected = _level_at(situation, uses, charges, need.ready_by)
    if expected >= need.level:
        return None, None
    # A charge starts after the one before it, and after the last use before the need: the car is away during a use.
    earliest = max(
        [situation.now, *(charge.end for charge in charges), *(use.at for use in uses if use.at < need.ready_by)]
    )
    if need.ready_by <= earliest:
        return None, None
    energy = (need.level - expected) / 100 * situation.capacity_kwh
    # Float noise can leave a need short by less than a microsecond of charging: the need is met.
    if timedelta(hours=energy / situation.power_kw) == timedelta():
        return None, None
    # A charge that has started runs on from now: moved later or to the sun, it would stop the car only to start again.
    started = need.key in situation.running
    sunlit = None if started else _sun_first(situation, need, uses, charges, slots, earliest=earliest, energy=energy)
    if sunlit is not None:
        return sunlit
    wall_kw = situation.power_kw / situation.efficiency
    # A calibration charge starts early, for the slow start and the slower charging near full.
    buffer = situation.calibration_buffer if need.reason is Reason.CALIBRATION else timedelta()
    duration = timedelta(hours=energy / situation.power_kw) + buffer
    latest = min(need.ready_by, earliest + duration) if started else need.ready_by
    block = cheapest_block(slots, earliest, latest, duration, wall_kw)
    # In UTC: Python subtracts two times in one zone by the wall clock, which is wrong across a clock change.
    start, end = (earliest, need.ready_by) if block is None else (block.start, block.end)
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    # Short only when the energy does not fit: a calibration buffer that does not fit just starts the charge at once.
    reachable = situation.power_kw * (end - start).total_seconds() / 3600
    short = block is None and energy > reachable
    energy = min(energy, reachable)
    charging = timedelta(hours=energy / situation.power_kw)
    level_from = _level_at(situation, uses, charges, start)
    charge = Charge(
        start=start,
        end=end,
        level_from=level_from,
        level_to=level_from + energy / situation.capacity_kwh * 100,
        need_level=need.level,
        energy_kwh=energy,
        cost=None if situation.slots is None else block_cost(slots, start, start + charging, wall_kw),
        label=need.label,
        need=need.key,
        short=short,
    )
    return charge, None


def _sun_hours(situation: Situation, uses: Sequence[Use], start: datetime, end: datetime) -> list[Sun]:
    """The hours from start to end with enough surplus to charge on, on days the car is not out."""
    away = {use.at.astimezone(situation.tz).date() for use in uses}
    import_w = situation.settings.solar_import_w
    return [
        sun
        for sun in situation.sun
        if start <= sun.start
        and sun.end <= end
        and chargeable(sun, import_w)
        and sun.start.astimezone(situation.tz).date() not in away
    ]


def _sun_kwh(situation: Situation, hours: Sequence[Sun]) -> float:
    """The energy the hours put into the battery: the surplus, at most the car's charging power."""
    wall_kw = situation.power_kw / situation.efficiency
    return sum(min(sun.kwh, wall_kw) for sun in hours) * situation.efficiency


def _sun_first(
    situation: Situation,
    need: Need,
    uses: Sequence[Use],
    charges: Sequence[Charge],
    slots: Sequence[Slot],
    *,
    earliest: datetime,
    energy: float,
) -> tuple[Charge, Charge] | None:
    """A solar charge for the need and its grid fallback.

    Only when the surplus beats the need by the margin, the floor holds and the fallback fits after the sun.
    """
    chosen = situation.settings
    if not chosen.solar:
        return None
    wanted = energy * (1 + chosen.solar_margin / 100)
    # The first sun hours that beat the need by the margin, so the charge and its fallback end soonest.
    hours: list[Sun] = []
    for sun in _sun_hours(situation, uses, earliest, need.ready_by):
        hours.append(sun)
        if _sun_kwh(situation, hours) >= wanted:
            break
    else:
        return None
    surplus = _sun_kwh(situation, hours)
    start, end = hours[0].start.astimezone(UTC), hours[-1].end.astimezone(UTC)
    level_from = _level_at(situation, uses, charges, start)
    if level_from < chosen.reserve_floor:
        return None
    wall_kw = situation.power_kw / situation.efficiency
    block = cheapest_block(slots, end, need.ready_by, timedelta(hours=energy / situation.power_kw), wall_kw)
    if block is None:
        return None
    price = situation.export_price
    sunlit = Charge(
        start=start,
        end=end,
        level_from=level_from,
        level_to=level_from + energy / situation.capacity_kwh * 100,
        need_level=need.level,
        energy_kwh=energy,
        cost=None if price is None else energy / situation.efficiency * price,
        label=need.label,
        need=need.key,
        short=False,
        solar=True,
        surplus_kwh=surplus,
    )
    # As if the sun gave nothing: the level the car would have when the fallback starts.
    fallback_start, fallback_end = block.start.astimezone(UTC), block.end.astimezone(UTC)
    fallback_from = _level_at(situation, uses, charges, fallback_start)
    fallback = Charge(
        start=fallback_start,
        end=fallback_end,
        level_from=fallback_from,
        level_to=fallback_from + energy / situation.capacity_kwh * 100,
        need_level=need.level,
        energy_kwh=energy,
        cost=None if situation.slots is None else block_cost(slots, fallback_start, fallback_end, wall_kw),
        label=need.label,
        need=need.key,
        short=False,
    )
    return sunlit, fallback


def _forecast(
    situation: Situation, uses: Sequence[Use], charges: Sequence[Charge]
) -> tuple[tuple[datetime, float], ...]:
    """The level at now, at each charge's start and end, and either side of each use."""
    points = [(situation.now, situation.level)]
    for charge in charges:
        points += [(charge.start, charge.level_from), (charge.end, charge.level_to)]
    for use in uses:
        points += [
            (use.at, _level_at(situation, uses, charges, use.at, after_use=False)),
            (use.at, _level_at(situation, uses, charges, use.at)),
        ]
    points.sort(key=lambda point: point[0])
    return tuple((at, min(FULL, max(0.0, level))) for at, level in points)


@dataclass(frozen=True, slots=True, kw_only=True)
class Step:
    """One step of the explanation."""

    title: str
    text: str


def explain(plan: Plan) -> tuple[Step, ...]:
    """Why the plan is what it is. The UI and explain_plan show the same steps."""
    chosen = plan.settings
    limits = (
        f"Never below the {plan.ready_level:.0f}% ready floor ({chosen.reserve_floor:.0f}% reserve + "
        f"{plan.margin:.0f}% for a p{chosen.readiness_percentile} day). Stay in the {chosen.band_low:.0f} to "
        f"{chosen.band_high:.0f}% health band, except for calibration and event needs."
    )
    if plan.ready_level > chosen.band_high:
        limits += " The ready floor is above the band, so readiness wins."
    if plan.pattern is Pattern.LEARNING:
        limits += f" Still learning: {plan.days_learned} of {LEARNING_DAYS} days, so the margin may move."
    if plan.flat is None:
        grid = "No tariff, so every hour counts the same: charge as late as possible. Set one with set_tariff."
    elif plan.flat:
        grid = "Flat tariff, so every slot costs the same: charge as late as possible."
    else:
        grid = "Each charge takes the cheapest block that ends in time; of equal prices, the latest."
    seen_at = plan.level_seen_at
    assumed = () if seen_at is None else (Step(title="Assumed level", text=_assumed_text(plan, seen_at)),)
    return (
        *assumed,
        Step(title="Hard limits", text=limits),
        Step(title="Need", text=_need_text(plan)),
        Step(title="Sun first", text=_sun_text(plan)),
        Step(title="Rest from grid", text=grid),
        Step(title="Charges", text=_charges_text(plan)),
    )


def _assumed_text(plan: Plan, seen_at: datetime) -> str:
    seen = f"{plan.forecast[0][1]:.0f}% last seen {_when(plan, seen_at)}"
    return (
        f"The car's level is unknown until it next reports, so the plan assumes the {seen}. "
        "Active mode sends no commands until then."
    )


def _sun_text(plan: Plan) -> str:
    chosen = plan.settings
    if not chosen.solar:
        return "Solar charging is off."
    if not plan.sun:
        return "No solar forecast, so the grid charges. Map a grid export sensor and a forecast with set_solar."
    follows = (
        f"Spare solar above {chosen.solar_start_w:.0f} W for {_minutes(chosen.solar_start_after)} min also charges "
        f"the car up to the band, allowing {chosen.solar_import_w:.0f} W of import at the lowest current."
    )
    lines = []
    for charge in plan.charges:
        if charge.surplus_kwh is None:
            continue
        lines.append(
            f"{_when(plan, charge.start)} to {charge.end.astimezone(plan.tz):%H:%M}: forecast surplus gives "
            f"{charge.surplus_kwh:.1f} kWh against {charge.energy_kwh:.1f} kWh needed, a "
            f"{(charge.surplus_kwh / charge.energy_kwh - 1) * 100:.0f}% margin (the rule is "
            f"{chosen.solar_margin:.0f}%) ({charge.label})"
        )
        # Sun first only books a sunlit charge together with its grid fallback.
        fallback = next(later for later in plan.fallbacks if later.need == charge.need)
        lines[-1] += (
            f". Grid fallback {_when(plan, fallback.start)} to {fallback.end.astimezone(plan.tz):%H:%M} stays booked"
        )
    if not lines:
        return (
            f"No sun window beats a need by the {chosen.solar_margin:.0f}% margin with the floor held and a grid "
            f"fallback after it, so the grid charges. {follows}"
        )
    return "; ".join(lines) + f". {follows}"


def _minutes(span: timedelta) -> int:
    return round(span.total_seconds() / 60)


def _need_text(plan: Plan) -> str:
    chosen = plan.settings
    if plan.pattern is Pattern.COMMUTER:
        minutes = round(chosen.ready_before.total_seconds() / 60)
        text = (
            f"A commuter: at the ready floor {minutes} min before each regular departure, "
            f"and by {MORNING:%H:%M} on other days."
        )
    else:
        text = f"No regular departure, so the car is at the ready floor by {MORNING:%H:%M} each morning."
    events = [need for need in plan.needs if need.reason is Reason.EVENT]
    if events:
        listed = ", ".join(f"{need.label} {need.level:.0f}% by {_when(plan, need.ready_by)}" for need in events)
        text += f" Event needs: {listed}."
    if plan.calibration_due is None:
        return text + " No calibration charge."
    if (replaced := plan.calibration_replaced_by) is not None:
        return text + f" {replaced.label} needs a full battery, so it replaces this week's calibration charge."
    calibration = next((need for need in plan.needs if need.reason is Reason.CALIBRATION), None)
    if calibration is None:
        return text + f" Weekly calibration to 100% is due {_when(plan, plan.calibration_due)}."
    text += f" Weekly calibration to 100% finishes {_when(plan, calibration.ready_by)}, just before it is needed."
    if not plan.calibration_buffer:
        return text
    return text + f" It starts {_minutes(plan.calibration_buffer)} min early, learned from past calibration charges."


def _charges_text(plan: Plan) -> str:
    if not plan.charges:
        return "No charge this week: the car stays above every need."
    lines = []
    for charge in plan.charges:
        line = (
            f"{_when(plan, charge.start)} to {charge.end.astimezone(plan.tz):%H:%M}: {charge.level_from:.0f}% → "
            f"{charge.level_to:.0f}%, {charge.energy_kwh:.1f} kWh"
        )
        if charge.cost is not None:
            line += f", costs {charge.cost:.2f}"
        line += f" ({charge.label})"
        if charge.solar:
            line += ", from spare solar"
        if charge.short:
            line += ", falls short: not enough time"
        lines.append(line)
    return "; ".join(lines) + "."


def _when(plan: Plan, at: datetime) -> str:
    return f"{at.astimezone(plan.tz):%a %H:%M}"


@dataclass(frozen=True, slots=True, kw_only=True)
class Comparison:
    """One day's shadow charges against the home sessions that ended that day."""

    day: date
    planned_kwh: float
    planned_cost: float | None
    planned_level: float
    actual_kwh: float
    actual_level: float | None


def shadow(log: Sequence[Charge], latest: Plan) -> tuple[Charge, ...]:
    """The shadow log after a new plan: charges that started stay as planned, the rest follow the new plan.

    A need has one charge in the log: a replan never logs a second for a need whose charge started.
    """
    now = latest.planned_at
    kept = [charge for charge in log if charge.start <= now and charge.end > now - timedelta(days=SHADOW_DAYS)]
    started = {charge.need for charge in kept if charge.need}
    return (*kept, *(charge for charge in latest.charges if charge.start >= now and charge.need not in started))


def running(log: Sequence[Charge], now: datetime) -> frozenset[str]:
    """The keys of needs whose grid charge in the shadow log has started and not yet ended."""
    return frozenset(
        charge.need for charge in log if charge.need and not charge.solar and charge.start <= now < charge.end
    )


def compare(log: Sequence[Charge], sessions: Sequence[ChargeSession], now: datetime, tz: tzinfo) -> list[Comparison]:
    """Each day the shadow plan finished a charge, against what the car did at home that day."""
    days: dict[date, list[Charge]] = {}
    for charge in log:
        if charge.end <= now:
            days.setdefault(charge.end.astimezone(tz).date(), []).append(charge)
    comparisons = []
    for day, planned in sorted(days.items()):
        actual = [session for session in sessions if session.at_home and session.ended_at.astimezone(tz).date() == day]
        costs = [charge.cost for charge in planned]
        comparisons.append(
            Comparison(
                day=day,
                planned_kwh=sum(charge.energy_kwh for charge in planned),
                planned_cost=None if None in costs else sum(cost or 0.0 for cost in costs),
                planned_level=planned[-1].level_to,
                actual_kwh=sum(session.energy_added_kwh for session in actual),
                actual_level=actual[-1].level_after if actual else None,
            )
        )
    return comparisons
