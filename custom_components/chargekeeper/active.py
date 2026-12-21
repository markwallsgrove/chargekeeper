"""Active mode: what to change so the car charges to its plan, within the command budget. It never wakes the car.

Charging starts and stops at the charger when it has a switch, as that needs no word with the car. A plug charger
has none, so the car's own switch does it. The car only gets a command while it is online.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from math import ceil
from typing import Any

from .const import Role
from .planner import FULL, Charge
from .solar import CURRENT_GAP, Want

# Tesla commands per car per day.
COMMAND_BUDGET = 30
# Zaptec asks for at most one change every 15 minutes, and frequent changes may end the car's session.
CHARGER_GAP = CURRENT_GAP
# Following export through the car stops with this many commands left, so the plan still has them.
SOLAR_KEEPS = 10
# The lowest charge limit a Tesla takes.
MIN_LIMIT = 50


@dataclass(frozen=True, slots=True)
class ChargeNow:
    """The Owner's override: charge now to a level. It ends at that level or when the car is unplugged."""

    level: float
    since: datetime

    def to_json(self) -> dict[str, Any]:
        """The override as stored."""
        return {"level": self.level, "since": self.since.isoformat()}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ChargeNow:
        """A stored override."""
        return cls(level=data["level"], since=datetime.fromisoformat(data["since"]))


@dataclass(frozen=True, slots=True)
class Budget:
    """The Tesla commands sent on one local day, and when the charger and the charging current last changed."""

    day: date | None = None
    commands: int = 0
    charger_at: datetime | None = None
    current_at: datetime | None = None

    def used(self, today: date) -> int:
        """The commands sent today."""
        return self.commands if self.day == today else 0

    def spend(self, today: date, commands: int) -> Budget:
        """The budget after sending more commands today."""
        return replace(self, day=today, commands=self.used(today) + commands)

    def to_json(self) -> dict[str, Any]:
        """The budget as stored."""
        return {
            "day": None if self.day is None else self.day.isoformat(),
            "commands": self.commands,
            "charger_at": None if self.charger_at is None else self.charger_at.isoformat(),
            "current_at": None if self.current_at is None else self.current_at.isoformat(),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Budget:
        """A stored budget."""
        return cls(
            day=None if data["day"] is None else date.fromisoformat(data["day"]),
            commands=data["commands"],
            charger_at=None if data["charger_at"] is None else datetime.fromisoformat(data["charger_at"]),
            current_at=None if (at := data.get("current_at")) is None else datetime.fromisoformat(at),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Reading:
    """What the car and the charger last reported. None where an entity is not mapped or has no state.

    with_charger says the charger switch is mapped: then the car's switch is never used, even while the charger's
    is unavailable, as it is once charging has finished.
    """

    now: datetime
    today: date
    level: float | None
    plugged_in: bool
    home: bool
    online: bool
    limit: float | None
    with_charger: bool
    charger_on: bool | None
    car_switch_on: bool | None
    # The charging current and the most it can be set to. None without a current control.
    current: float | None = None
    max_current: int | None = None
    # The current control is the car's own, so changing it is a Tesla command.
    current_on_car: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Solar:
    """Charging from spare solar while no grid charge runs: up to a level, as following export wants."""

    level: float
    want: Want


@dataclass(frozen=True, slots=True)
class Command:
    """Turn a switch on or off, or set the charge limit or the charging current."""

    role: Role
    value: bool | int


def target(charges: Sequence[Charge], now: datetime, charge_now: ChargeNow | None) -> float | None:
    """The level the car charges to from the grid now, or None when the plan has no grid charge now.

    A planned charge aims for its need's level, which stays put across replans, so the limit is set once per charge.
    The charger stops it at the planned end.
    """
    if charge_now is not None:
        return charge_now.level
    return None if (charge := _grid_charge(charges, now)) is None else charge.need_level


def limit(level: float | None, band_high: float) -> int:
    """The charge limit: the level charging to, or else the top of the health band, in whole percent."""
    return min(int(FULL), max(MIN_LIMIT, ceil(band_high if level is None else level)))


def _on_car(command: Command, reading: Reading) -> bool:
    if command.role is Role.CURRENT_CONTROL:
        return reading.current_on_car
    return command.role is not Role.CHARGER_SWITCH


class Aim(StrEnum):
    """What Active mode charges for now."""

    # Not at home or not plugged in, so it changes nothing.
    AWAY = "away"
    CHARGE_NOW = "charge_now"
    PLAN = "plan"
    SOLAR = "solar"
    # No charge is due: the limit rests at the top of the health band.
    REST = "rest"


class Hold(StrEnum):
    """Why Active mode held a command back."""

    OFFLINE = "offline"
    BUDGET = "budget"
    # The charger or the current changed less than 15 minutes ago.
    RESTING = "resting"


@dataclass(frozen=True, slots=True, kw_only=True)
class Decision:
    """What Active mode aims for now, the commands it sends and the ones it holds back."""

    aim: Aim
    level: float | None = None
    charging: bool = False
    amps: int | None = None
    # The planned charge it follows, for Aim.PLAN.
    charge: Charge | None = None
    sent: tuple[Command, ...] = ()
    held: tuple[tuple[Command, Hold], ...] = ()


def commands(
    reading: Reading,
    charges: Sequence[Charge],
    charge_now: ChargeNow | None,
    band_high: float,
    budget: Budget,
    *,
    solar: Solar | None = None,
) -> list[Command]:
    """The changes that bring the car to its plan now, the limit first. Only at home and plugged in."""
    return list(decide(reading, charges, charge_now, band_high, budget, solar=solar).sent)


def decide(
    reading: Reading,
    charges: Sequence[Charge],
    charge_now: ChargeNow | None,
    band_high: float,
    budget: Budget,
    *,
    solar: Solar | None = None,
) -> Decision:
    """What to aim for and the changes that bring the car there, the limit first. Only at home and plugged in.

    A grid charge runs at the full current. Without one, spare solar charges the car as following export wants.
    """
    if not (reading.plugged_in and reading.home):
        return Decision(aim=Aim.AWAY)
    left = COMMAND_BUDGET - budget.used(reading.today)
    if solar is not None and (reading.current_on_car or not reading.with_charger) and left <= SOLAR_KEEPS:
        # Following export on the car would spend the commands the plan needs.
        solar = None
    aim, charge = _why(charges, reading.now, charge_now, solar)
    level, charging, amps = _aim(reading, target(charges, reading.now, charge_now), solar)
    wanted: list[tuple[Command, Hold | None]] = []
    if reading.limit is not None and reading.limit != limit(level, band_high):
        wanted.append((Command(Role.CHARGE_LIMIT, limit(level, band_high)), None if reading.online else Hold.OFFLINE))
    if reading.with_charger:
        rested = budget.charger_at is None or reading.now - budget.charger_at >= CHARGER_GAP
        if reading.charger_on is not None and reading.charger_on != charging:
            wanted.append((Command(Role.CHARGER_SWITCH, charging), None if rested else Hold.RESTING))
    elif reading.car_switch_on is not None and reading.car_switch_on != charging:
        wanted.append((Command(Role.CHARGE_SWITCH, charging), None if reading.online else Hold.OFFLINE))
    if charging and (current := _current(reading, amps, budget)) is not None:
        wanted.append(current)
    sent, held = _within_budget(wanted, reading, left)
    return Decision(
        aim=aim, level=level, charging=charging, amps=amps, charge=charge, sent=tuple(sent), held=tuple(held)
    )


def _within_budget(
    wanted: Sequence[tuple[Command, Hold | None]], reading: Reading, left: int
) -> tuple[list[Command], list[tuple[Command, Hold]]]:
    """The commands to send and the ones held back. Car commands past the budget are held back too."""
    sent: list[Command] = []
    held: list[tuple[Command, Hold]] = []
    for command, hold in wanted:
        if hold is None and _on_car(command, reading) and left == 0:
            held.append((command, Hold.BUDGET))
        elif hold is None:
            left -= _on_car(command, reading)
            sent.append(command)
        else:
            held.append((command, hold))
    return sent, held


def _why(
    charges: Sequence[Charge], now: datetime, charge_now: ChargeNow | None, solar: Solar | None
) -> tuple[Aim, Charge | None]:
    if charge_now is not None:
        return Aim.CHARGE_NOW, None
    if (charge := _grid_charge(charges, now)) is not None:
        return Aim.PLAN, charge
    return (Aim.REST if solar is None else Aim.SOLAR), None


def _grid_charge(charges: Sequence[Charge], now: datetime) -> Charge | None:
    return next((charge for charge in charges if charge.start <= now < charge.end and not charge.solar), None)


def _aim(reading: Reading, level: float | None, solar: Solar | None) -> tuple[float | None, bool, int | None]:
    """The level to charge to, whether to charge now and at what current: the plan first, then spare solar."""
    if level is not None:
        return level, reading.level is None or reading.level < level, reading.max_current
    if solar is not None:
        below = reading.level is None or reading.level < solar.level
        return solar.level, solar.want.charging and below, solar.want.amps
    return None, False, None


def _current(reading: Reading, amps: int | None, budget: Budget) -> tuple[Command, Hold | None] | None:
    """The change to the charging current when it differs, and what holds it back: the rest or the car offline."""
    if amps is None or reading.current is None or amps == reading.current:
        return None
    command = Command(Role.CURRENT_CONTROL, amps)
    if budget.current_at is not None and reading.now - budget.current_at < CURRENT_GAP:
        return command, Hold.RESTING
    if reading.current_on_car and not reading.online:
        return command, Hold.OFFLINE
    return command, None


def owner_limit(reading: Reading, seen: float | None) -> float | None:
    """The limit the Owner set on the car since Active mode last saw it, or None when it has not changed."""
    if reading.limit is None or seen is None or reading.limit == seen:
        return None
    return reading.limit


def finished(reading: Reading, charge_now: ChargeNow | None) -> bool:
    """Whether the override has ended: the car reached its level or was unplugged."""
    if charge_now is None:
        return False
    return not reading.plugged_in or (reading.level is not None and reading.level >= charge_now.level)


def spent(budget: Budget, sent: Sequence[Command], reading: Reading) -> Budget:
    """The budget after the commands went out."""
    to_car = sum(_on_car(command, reading) for command in sent)
    after = budget.spend(reading.today, to_car) if to_car else budget
    if any(command.role is Role.CHARGER_SWITCH for command in sent):
        after = replace(after, charger_at=reading.now)
    if any(command.role is Role.CURRENT_CONTROL for command in sent):
        after = replace(after, current_at=reading.now)
    return after
