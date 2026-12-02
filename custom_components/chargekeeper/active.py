"""Active mode: what to change so the car charges to its plan, within the command budget. It never wakes the car.

Charging starts and stops at the charger when it has a switch, as that needs no word with the car. A plug charger
has none, so the car's own switch does it. The car only gets a command while it is online.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from math import ceil
from typing import Any

from .const import Role
from .planner import FULL, Charge

# Tesla commands per car per day.
COMMAND_BUDGET = 30
# Zaptec asks for at most one change every 15 minutes, and frequent changes may end the car's session.
CHARGER_GAP = timedelta(minutes=15)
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
    """The Tesla commands sent on one local day, and when the charger last changed."""

    day: date | None = None
    commands: int = 0
    charger_at: datetime | None = None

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
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Budget:
        """A stored budget."""
        return cls(
            day=None if data["day"] is None else date.fromisoformat(data["day"]),
            commands=data["commands"],
            charger_at=None if data["charger_at"] is None else datetime.fromisoformat(data["charger_at"]),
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


@dataclass(frozen=True, slots=True)
class Command:
    """Turn a switch on or off, or set the charge limit."""

    role: Role
    value: bool | int


def target(charges: Sequence[Charge], now: datetime, charge_now: ChargeNow | None) -> float | None:
    """The level the car charges to now, or None when the plan has no charge now."""
    if charge_now is not None:
        return charge_now.level
    return next((charge.level_to for charge in charges if charge.start <= now < charge.end), None)


def limit(level: float | None, band_high: float) -> int:
    """The charge limit: the level charging to, or else the top of the health band, in whole percent."""
    return min(int(FULL), max(MIN_LIMIT, ceil(band_high if level is None else level)))


def commands(
    reading: Reading, charges: Sequence[Charge], charge_now: ChargeNow | None, band_high: float, budget: Budget
) -> list[Command]:
    """The changes that bring the car to its plan now, the limit first. Only at home and plugged in."""
    if not (reading.plugged_in and reading.home):
        return []
    level = target(charges, reading.now, charge_now)
    charging = level is not None and (reading.level is None or reading.level < level)
    wanted: list[Command] = []
    if reading.online and reading.limit is not None and reading.limit != limit(level, band_high):
        wanted.append(Command(Role.CHARGE_LIMIT, limit(level, band_high)))
    if reading.with_charger:
        rested = budget.charger_at is None or reading.now - budget.charger_at >= CHARGER_GAP
        if reading.charger_on is not None and reading.charger_on != charging and rested:
            wanted.append(Command(Role.CHARGER_SWITCH, charging))
    elif reading.online and reading.car_switch_on is not None and reading.car_switch_on != charging:
        wanted.append(Command(Role.CHARGE_SWITCH, charging))
    left = COMMAND_BUDGET - budget.used(reading.today)
    sent: list[Command] = []
    for command in wanted:
        if command.role is not Role.CHARGER_SWITCH:
            if left == 0:
                continue
            left -= 1
        sent.append(command)
    return sent


def finished(reading: Reading, charge_now: ChargeNow | None) -> bool:
    """Whether the override has ended: the car reached its level or was unplugged."""
    if charge_now is None:
        return False
    return not reading.plugged_in or (reading.level is not None and reading.level >= charge_now.level)


def spent(budget: Budget, sent: Sequence[Command], reading: Reading) -> Budget:
    """The budget after the commands went out."""
    to_car = sum(command.role is not Role.CHARGER_SWITCH for command in sent)
    after = budget.spend(reading.today, to_car) if to_car else budget
    if any(command.role is Role.CHARGER_SWITCH for command in sent):
        after = replace(after, charger_at=reading.now)
    return after
