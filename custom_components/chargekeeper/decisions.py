"""The decision log: each plan, each change Active mode makes or holds back, and how it turned out, in order.

Entries are numbered in the order they happen. A run that decides the same as the entry before it folds into that
entry, which counts the runs and keeps the time of the last one. Plans fold with plans, and actions with actions, so a
replan between two runs that held the same command back does not split them.

An outcome scores a decision: each need when its time comes, met or missed, and each day's charging.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, tzinfo
from enum import StrEnum
from typing import Any

from .active import Aim, Command, Decision, Hold
from .const import Role
from .planner import Charge, Plan, Reason

# A need is met within this many percent of its level: the level is reported in whole percent.
MET_SLACK = 1.0
# A calibration charge that met its need starts this much less early next time.
BUFFER_STEP = timedelta(minutes=5)
MAX_BUFFER = timedelta(hours=2)
# The entries before a missed need that may have led to it.
LEAD = timedelta(hours=12)


class Kind(StrEnum):
    """What an entry records."""

    PLAN = "plan"
    ACT = "act"
    HELD = "held"
    OUTCOME = "outcome"


class Outcome(StrEnum):
    """What an outcome entry scores."""

    MET = "met"
    MISSED = "missed"
    # The level was unknown when the need came, so it has no score.
    UNKNOWN = "unknown"
    DAY = "day"


@dataclass(frozen=True, slots=True, kw_only=True)
class Draft:
    """An entry before it has a number and a time."""

    kind: Kind
    summary: str
    detail: str
    data: Mapping[str, Any]


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    """One decision or outcome. Runs folded into it count in repeats, and last_at is the time of the last."""

    seq: int
    at: datetime
    kind: Kind
    summary: str
    detail: str
    data: Mapping[str, Any]
    repeats: int = 1
    last_at: datetime | None = None

    def to_json(self) -> dict[str, Any]:
        """The entry as stored and as the tools return it."""
        return {
            "seq": self.seq,
            "at": self.at.isoformat(),
            "kind": self.kind.value,
            "summary": self.summary,
            "detail": self.detail,
            "data": dict(self.data),
            "repeats": self.repeats,
            "last_at": None if self.last_at is None else self.last_at.isoformat(),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Entry:
        """A stored entry."""
        return cls(
            seq=data["seq"],
            at=datetime.fromisoformat(data["at"]),
            kind=Kind(data["kind"]),
            summary=data["summary"],
            detail=data["detail"],
            data=data["data"],
            repeats=data["repeats"],
            last_at=None if data["last_at"] is None else datetime.fromisoformat(data["last_at"]),
        )


def stream(kind: Kind) -> frozenset[Kind]:
    """The kinds an entry of this kind folds with."""
    if kind is Kind.PLAN:
        return frozenset({Kind.PLAN})
    if kind is Kind.OUTCOME:
        return frozenset()
    return frozenset({Kind.ACT, Kind.HELD})


def fold(last: Entry | None, draft: Draft, at: datetime, seq: int) -> Entry:
    """The draft as a new entry numbered seq, or folded into the last entry of its stream when it decides the same."""
    if (
        last is not None
        and last.kind is draft.kind
        and last.kind in stream(draft.kind)
        and (last.summary, last.detail) == (draft.summary, draft.detail)
    ):
        return replace(last, repeats=last.repeats + 1, last_at=at)
    return Entry(seq=seq, at=at, kind=draft.kind, summary=draft.summary, detail=draft.detail, data=draft.data)


def _time(at: datetime, tz: tzinfo) -> str:
    return f"{at.astimezone(tz):%a %H:%M}"


def _charge(charge: Charge, tz: tzinfo) -> str:
    source = "solar" if charge.solar else "grid"
    return f"{_time(charge.start, tz)}-{charge.end.astimezone(tz):%H:%M} to {charge.level_to:.0f}% ({source})"


def _charge_json(charge: Charge) -> dict[str, Any]:
    return {
        "start": charge.start.isoformat(),
        "end": charge.end.isoformat(),
        "level_to": round(charge.level_to, 1),
        "energy_kwh": round(charge.energy_kwh, 2),
        "cost": None if charge.cost is None else round(charge.cost, 2),
        "need": charge.need,
        "solar": charge.solar,
    }


def plan_draft(plan: Plan, level: float, last: Entry | None) -> Draft:
    """A plan: new when its charges differ from the last plan logged, otherwise unchanged."""
    charges = [_charge_json(charge) for charge in plan.charges]
    data = {
        "level": round(level, 1),
        "level_seen_at": None if plan.level_seen_at is None else plan.level_seen_at.isoformat(),
        "ready_level": round(plan.ready_level, 1),
        "charges": charges,
        "needs": [
            {"key": need.key, "label": need.label, "ready_by": need.ready_by.isoformat(), "level": round(need.level, 1)}
            for need in plan.needs
        ],
    }
    if last is not None and last.data["charges"] == charges:
        # Point at the plan that set these charges, so replans in a row fold into one entry.
        same_as = last.data.get("same_as", last.seq)
        return Draft(
            kind=Kind.PLAN,
            summary="Replanned: unchanged",
            detail=f"Same as #{same_as}",
            data=data | {"same_as": same_as},
        )
    if not plan.charges:
        summary = "New plan: no charge"
    else:
        summary = f"New plan: {len(plan.charges)} charge{'s' if len(plan.charges) > 1 else ''}"
    detail = "; ".join(f"{_charge(c, plan.tz)} for {c.label}" for c in plan.charges) or "No need is short"
    return Draft(kind=Kind.PLAN, summary=summary, detail=detail, data=data)


_HOLDS = {
    Hold.OFFLINE: "car offline",
    Hold.BUDGET: "command budget spent",
    Hold.RESTING: "less than 15 minutes since the last change",
}


def command_text(command: Command) -> str:
    """A command in a few words."""
    if command.role is Role.CHARGE_LIMIT:
        return f"limit {command.value}%"
    if command.role is Role.CURRENT_CONTROL:
        return f"current {command.value} A"
    name = "charger" if command.role is Role.CHARGER_SWITCH else "car charging"
    return f"{name} {'on' if command.value else 'off'}"


def _aim(decision: Decision, tz: tzinfo) -> str:
    if decision.aim is Aim.PLAN and decision.charge is not None:
        return f"plan charge {_charge(decision.charge, tz)} for {decision.charge.label}"
    if decision.aim is Aim.CHARGE_NOW:
        return f"charge now to {decision.level:g}%"
    if decision.aim is Aim.SOLAR:
        return "spare solar"
    return "no charge due"


def _command_json(command: Command, **extra: Any) -> dict[str, Any]:
    return {"role": command.role.value, "value": command.value, **extra}


def act_draft(
    decision: Decision, results: Sequence[tuple[Command, str | None]], level: float | None, tz: tzinfo
) -> Draft | None:
    """What Active mode sent and held back, with each command's result. None when it changed nothing."""
    data = {
        "aim": decision.aim.value,
        "level": level,
        "target": decision.level,
        "charging": decision.charging,
        "amps": decision.amps,
        "sent": [_command_json(command, error=error) for command, error in results],
        "held": [_command_json(command, hold=hold.value) for command, hold in decision.held],
    }
    held = ", ".join(f"{command_text(command)} ({_HOLDS[hold]})" for command, hold in decision.held)
    if not results:
        if not decision.held:
            return None
        reasons = sorted({_HOLDS[hold] for _, hold in decision.held})
        return Draft(
            kind=Kind.HELD,
            summary=f"Held back: {', '.join(reasons)}",
            detail=f"Wanted {held} for {_aim(decision, tz)}",
            data=data,
        )
    sent = ", ".join(f"{command_text(c)} {'✓' if error is None else f'✗ ({error})'}" for c, error in results)
    detail = f"For {_aim(decision, tz)} · Sent: {sent}" + (f" · Held: {held}" if held else "")
    return Draft(kind=Kind.ACT, summary=_act_summary(decision, results, level), detail=detail, data=data)


def _act_summary(decision: Decision, results: Sequence[tuple[Command, str | None]], level: float | None) -> str:
    at = "" if level is None else f" at {level:g}%"
    switch = next((c for c, _ in results if c.role in {Role.CHARGER_SWITCH, Role.CHARGE_SWITCH}), None)
    if switch is not None and switch.value:
        aiming = "" if decision.level is None else f", aiming for {decision.level:.0f}%"
        return f"Started charging{at}{aiming}"
    if switch is not None:
        return f"Stopped charging{at}"
    return "Changed " + ", ".join(command_text(command) for command, _ in results)


def hand_back_draft(results: Sequence[tuple[Command, str | None]]) -> Draft:
    """On the switch to Passive: what Chargekeeper sent so the car charges as it did before."""
    sent = ", ".join(f"{command_text(c)} {'✓' if error is None else f'✗ ({error})'}" for c, error in results)
    return Draft(
        kind=Kind.ACT,
        summary="Handed back to the car",
        detail=f"Passive mode · Sent: {sent}",
        data={"sent": [_command_json(command, error=error) for command, error in results]},
    )


def waiting_draft(seen_at: datetime, tz: tzinfo) -> Draft:
    """Active mode waits while the level is assumed, so it never acts on a stale one."""
    return Draft(
        kind=Kind.HELD,
        summary="Held back: level assumed",
        detail=f"Waiting for the car to report its level, last seen {_time(seen_at, tz)}",
        data={"level_seen_at": seen_at.isoformat()},
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Watched:
    """A planned need, waiting for its time to come so it can be scored."""

    key: str
    label: str
    ready_by: datetime
    level: float
    # How early a calibration charge started, so its outcome can teach the next one. None for other needs.
    buffer_minutes: float | None = None

    def to_json(self) -> dict[str, Any]:
        """The need as stored."""
        return {
            "key": self.key,
            "label": self.label,
            "ready_by": self.ready_by.isoformat(),
            "level": self.level,
            "buffer_minutes": self.buffer_minutes,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Watched:
        """A stored need."""
        return cls(
            key=data["key"],
            label=data["label"],
            ready_by=datetime.fromisoformat(data["ready_by"]),
            level=data["level"],
            buffer_minutes=data.get("buffer_minutes"),
        )


def rewatch(watch: Sequence[Watched], plan: Plan, now: datetime) -> list[Watched]:
    """The needs to score after a new plan: its needs, and the ones whose time came before it was scored.

    A need the new plan drops before its time was skipped or moved, so it has no score.
    """
    buffer_minutes = plan.calibration_buffer.total_seconds() / 60
    planned = [
        Watched(
            key=need.key,
            label=need.label,
            ready_by=need.ready_by,
            level=need.level,
            buffer_minutes=buffer_minutes if need.reason is Reason.CALIBRATION else None,
        )
        for need in plan.needs
        if need.ready_by > now
    ]
    keys = {need.key for need in planned}
    return sorted(
        [need for need in watch if need.ready_by <= now and need.key not in keys] + planned,
        key=lambda need: need.ready_by,
    )


def score(
    watch: Sequence[Watched], now: datetime, level: float | None, tz: tzinfo
) -> tuple[list[Draft], list[Watched]]:
    """An outcome for each need whose time has come, from the car's level now, and the needs still to come."""
    drafts = []
    for need in watch:
        if need.ready_by > now:
            continue
        data: dict[str, Any] = {
            "need": need.key,
            "label": need.label,
            "ready_by": need.ready_by.isoformat(),
            "needed": round(need.level, 1),
            "had": level,
        }
        if need.buffer_minutes is not None:
            data["buffer_minutes"] = need.buffer_minutes
        title = f"{need.label} {_time(need.ready_by, tz)}"
        if level is None:
            drafts.append(
                Draft(
                    kind=Kind.OUTCOME,
                    summary=f"{title}: level unknown",
                    detail=f"Needed {need.level:.0f}%",
                    data=data | {"outcome": Outcome.UNKNOWN.value},
                )
            )
            continue
        short = need.level - level
        met = short <= MET_SLACK
        drafts.append(
            Draft(
                kind=Kind.OUTCOME,
                summary=f"{title}: {'met' if met else 'missed'}",
                detail=f"Needed {need.level:.0f}%, had {level:.0f}%" + ("" if met else f". Short by {short:.0f}%"),
                data=data | {"outcome": (Outcome.MET if met else Outcome.MISSED).value, "short": round(short, 1)},
            )
        )
    return drafts, [need for need in watch if need.ready_by > now]


def calibration_buffer(entries: Sequence[Entry], *, power_kw: float, capacity_kwh: float) -> timedelta:
    """How early the next calibration charge starts, learned from the last one's outcome.

    A miss adds the time the shortfall would have taken; a hit takes a little off, to find the least that works.
    """
    last = next(
        (
            entry
            for entry in reversed(entries)
            if entry.kind is Kind.OUTCOME and entry.data.get("need", "").startswith(f"{Reason.CALIBRATION}-")
        ),
        None,
    )
    if last is None:
        return timedelta()
    # Outcomes from before the buffer used none.
    used = timedelta(minutes=last.data.get("buffer_minutes", 0.0))
    match last.data["outcome"]:
        case Outcome.MISSED:
            learned = used + timedelta(hours=max(0.0, last.data["short"]) / 100 * capacity_kwh / power_kw)
        case Outcome.MET:
            learned = used - BUFFER_STEP
        case _:
            learned = used
    return min(MAX_BUFFER, max(timedelta(), learned))


@dataclass(frozen=True, slots=True, kw_only=True)
class Day:
    """One local day's charging, as it turned out."""

    day: date
    home_kwh: float
    planned_kwh: float | None
    cost: float | None
    planned_cost: float | None
    hours_above: int
    hours_below: int
    commands: int


def day_draft(day: Day, *, band_high: float, reserve_floor: float) -> Draft:
    """The day's outcome: what charging cost against the plan, and the hours outside the band."""
    parts = [f"{day.home_kwh:.1f} kWh at home"]
    if day.planned_kwh is not None:
        parts[0] += f" (planned {day.planned_kwh:.1f})"
    if day.cost is not None:
        parts.append(
            f"cost {day.cost:.2f}" + ("" if day.planned_cost is None else f" (planned {day.planned_cost:.2f})")
        )
    parts.append(f"{day.hours_above} h above {band_high:g}%")
    parts.append(f"{day.hours_below} h below {reserve_floor:g}%")
    parts.append(f"{day.commands} Tesla command{'' if day.commands == 1 else 's'}")
    return Draft(
        kind=Kind.OUTCOME,
        summary=f"Day {day.day:%a %d %b}",
        detail=", ".join(parts),
        data={
            "outcome": Outcome.DAY.value,
            "day": day.day.isoformat(),
            "home_kwh": round(day.home_kwh, 2),
            "planned_kwh": None if day.planned_kwh is None else round(day.planned_kwh, 2),
            "cost": None if day.cost is None else round(day.cost, 2),
            "planned_cost": None if day.planned_cost is None else round(day.planned_cost, 2),
            "hours_above": day.hours_above,
            "hours_below": day.hours_below,
            "commands": day.commands,
            "band_high": band_high,
            "reserve_floor": reserve_floor,
        },
    )


def commands_sent(entries: Iterable[Entry], car_roles: frozenset[Role]) -> int:
    """The car commands the entries sent, each folded run counted."""
    return sum(
        entry.repeats * sum(Role(sent["role"]) in car_roles for sent in entry.data.get("sent", []))
        for entry in entries
        if entry.kind is Kind.ACT
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Miss:
    """A missed need and the entries that may have led to it, newest first."""

    entry: Entry
    lead: tuple[Entry, ...]

    def to_json(self) -> dict[str, Any]:
        """The miss as the tools return it."""
        return {"outcome": self.entry.to_json(), "lead": [entry.seq for entry in self.lead]}


@dataclass(frozen=True, slots=True, kw_only=True)
class Review:
    """How the decisions in a window turned out."""

    since: datetime
    until: datetime
    met: int
    missed: int
    unknown: int
    days: int
    home_kwh: float
    planned_kwh: float
    cost: float | None
    planned_cost: float | None
    hours_above: int
    hours_below: int
    commands: int
    misses: tuple[Miss, ...]

    def to_json(self) -> dict[str, Any]:
        """The review as the tools return it."""
        return {
            "since": self.since.isoformat(),
            "until": self.until.isoformat(),
            "needs": {"met": self.met, "missed": self.missed, "unknown": self.unknown},
            "days_scored": self.days,
            "home_kwh": round(self.home_kwh, 2),
            "planned_kwh": round(self.planned_kwh, 2),
            "cost": None if self.cost is None else round(self.cost, 2),
            "planned_cost": None if self.planned_cost is None else round(self.planned_cost, 2),
            "hours_above": self.hours_above,
            "hours_below": self.hours_below,
            "commands": self.commands,
            "misses": [miss.to_json() for miss in self.misses],
        }


def _total(values: Sequence[float | None]) -> float | None:
    """The sum, or None when a value is unknown or there is none."""
    if not values or None in values:
        return None
    return sum(value or 0.0 for value in values)


def review(entries: Sequence[Entry], since: datetime, until: datetime) -> Review:
    """Score the entries from since to until, both included. A miss lists the plans and actions 12 hours before it."""
    window = [entry for entry in entries if since <= entry.at <= until]
    outcomes = [entry.data["outcome"] for entry in window if entry.kind is Kind.OUTCOME]
    days = [entry.data for entry in window if entry.kind is Kind.OUTCOME and entry.data["outcome"] == Outcome.DAY]
    misses = []
    for entry in window:
        if entry.kind is not Kind.OUTCOME or entry.data["outcome"] != Outcome.MISSED:
            continue
        ready_by = datetime.fromisoformat(entry.data["ready_by"])
        lead = [
            other
            for other in entries
            if other.kind is not Kind.OUTCOME
            and ready_by - LEAD <= (other.last_at or other.at)
            and other.at <= ready_by
        ]
        misses.append(Miss(entry=entry, lead=tuple(reversed(lead))))
    return Review(
        since=since,
        until=until,
        met=outcomes.count(Outcome.MET),
        missed=outcomes.count(Outcome.MISSED),
        unknown=outcomes.count(Outcome.UNKNOWN),
        days=len(days),
        home_kwh=sum(day["home_kwh"] for day in days),
        planned_kwh=sum(day["planned_kwh"] or 0.0 for day in days),
        cost=_total([day["cost"] for day in days]),
        planned_cost=_total([day["planned_cost"] for day in days]),
        hours_above=sum(day["hours_above"] for day in days),
        hours_below=sum(day["hours_below"] for day in days),
        commands=sum(day["commands"] for day in days),
        misses=tuple(reversed(misses)),
    )
