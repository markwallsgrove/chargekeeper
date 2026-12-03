"""What Chargekeeper tells the Owner through their notify service, and when.

Each notice goes once. A snoozed notice goes again an hour later, if it still holds then.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from enum import StrEnum
from typing import Any

from .needs import Ignored
from .planner import Charge

# A plug-in reminder goes this long before the charge it is for starts.
REMIND_BEFORE = timedelta(hours=3)
SNOOZE = timedelta(hours=1)
# Sent notices are forgotten after this, except the one that says the car is ready for Active mode.
FORGET_AFTER = timedelta(days=30)
READY_KEY = "ready-for-active"
# The action a notification button sends back: chargekeeper|<entry id>|<button>|<notice key>.
ACTION_PREFIX = "chargekeeper"
ACTION_SEPARATOR = "|"


class Button(StrEnum):
    """A button on a plug-in reminder."""

    SNOOZE = "snooze"
    NOT_DRIVING = "not_driving"


BUTTON_TITLES = {Button.SNOOZE: "Snooze 1 h", Button.NOT_DRIVING: "Not driving"}


@dataclass(frozen=True, slots=True, kw_only=True)
class Notice:
    """One notification for the Owner."""

    # Names the notice across checks, so it goes once.
    key: str
    title: str
    message: str
    # The need the Not driving button skips. Only a plug-in reminder has one, and with it the buttons.
    need: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Action:
    """A button the Owner pressed on a notification."""

    entry_id: str
    button: Button
    key: str


def action_id(entry_id: str, button: Button, key: str) -> str:
    """The action a button sends back to Home Assistant."""
    return ACTION_SEPARATOR.join((ACTION_PREFIX, entry_id, button.value, key))


def parse_action(action: str) -> Action | None:
    """The button behind an action, or None for another integration's action."""
    parts = action.split(ACTION_SEPARATOR, 3)
    if len(parts) != 4 or parts[0] != ACTION_PREFIX or parts[2] not in set(Button):
        return None
    return Action(entry_id=parts[1], button=Button(parts[2]), key=parts[3])


@dataclass(frozen=True, slots=True, kw_only=True)
class Sent:
    """When a notice went, and when it goes again if the Owner snoozed it."""

    at: datetime
    again: datetime | None = None

    def to_json(self) -> dict[str, Any]:
        """As stored."""
        return {"at": self.at.isoformat(), "again": None if self.again is None else self.again.isoformat()}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Sent:
        """From the store."""
        again = data["again"]
        return cls(
            at=datetime.fromisoformat(data["at"]), again=None if again is None else datetime.fromisoformat(again)
        )


def due(notice: Notice, sent: Mapping[str, Sent], now: datetime) -> bool:
    """Whether the notice goes now: never sent, or snoozed until now."""
    if (before := sent.get(notice.key)) is None:
        return True
    return before.again is not None and now >= before.again


def remembered(sent: Mapping[str, Sent], now: datetime) -> dict[str, Sent]:
    """The sent notices still worth remembering."""
    return {key: at for key, at in sent.items() if key == READY_KEY or at.at > now - FORGET_AFTER}


def plug_in(
    name: str,
    charges: Sequence[Charge],
    *,
    level: float,
    plugged_in: bool,
    home: bool,
    now: datetime,
    tz: tzinfo,
) -> Notice | None:
    """Remind the Owner to plug in when the car is home, unplugged, and its next charge starts within 3 hours."""
    if plugged_in or not home:
        return None
    charge = next((charge for charge in charges if charge.end > now and charge.need), None)
    if charge is None or charge.start > now + REMIND_BEFORE:
        return None
    by = "now" if charge.start <= now else f"by {charge.start.astimezone(tz):%H:%M}"
    return Notice(
        key=f"plug-{charge.need}",
        title=f"Plug in {name} {by}",
        message=f"{charge.label} needs {charge.level_to:.0f}%. Now {level:.0f}%, not plugged in.",
        need=charge.need,
    )


def ambiguous(ignored: Sequence[Ignored], tags: Sequence[str], tz: tzinfo) -> list[Notice]:
    """One notice for each event with the plain #car tag while several cars are set up."""
    use = " or ".join(tags)
    return [
        Notice(
            key=f"ambiguous-{event.label}-{event.at.isoformat()}",
            title="Calendar tag is ambiguous",
            message=(
                f'"{event.label} #car" {event.at.astimezone(tz):%a %H:%M}: {len(tags)} cars are set up. '
                f"Use {use}. Ignored until then."
            ),
        )
        for event in ignored
    ]


def conflict(
    name: str, other: str, ours: Sequence[Charge], theirs: Sequence[Charge], *, now: datetime, tz: tzinfo
) -> Notice | None:
    """The first time both cars plan to charge on the charger they share. Chargekeeper does not choose between them."""
    for mine in ours:
        for their in theirs:
            start, end = max(mine.start, their.start), min(mine.end, their.end)
            if start < end and end > now:
                local_start, local_end = start.astimezone(tz), end.astimezone(tz)
                return Notice(
                    key=f"conflict-{other}-{local_start.date()}",
                    title=f"{name} and {other} both need the charger",
                    message=(
                        f"Both plan to charge {local_start:%a %H:%M}–{local_end:%H:%M} on the charger they share. "  # noqa: RUF001
                        "Chargekeeper does not choose between them: plug in the one that needs it most."
                    ),
                )
    return None


def sun_short(
    name: str, shadow: Sequence[Charge], charges: Sequence[Charge], *, now: datetime, tz: tzinfo
) -> Notice | None:
    """A solar charge ended and the plan now books a grid charge for the same need."""
    ended = {charge.need for charge in shadow if charge.solar and charge.end <= now and charge.need}
    grid = next((charge for charge in charges if not charge.solar and charge.end > now and charge.need in ended), None)
    if grid is None:
        return None
    start, end = grid.start.astimezone(tz), grid.end.astimezone(tz)
    return Notice(
        key=f"sun-short-{grid.need}",
        title="Sun was short: grid charge booked",
        message=(
            f"{name} did not reach {grid.level_to:.0f}% for {grid.label} from the sun. It charges from the grid "
            f"{start:%a %H:%M}–{end:%H:%M} instead."  # noqa: RUF001
        ),
    )


def ready(name: str, outcome: str) -> Notice:
    """The car has learned enough for Active mode."""
    return Notice(key=READY_KEY, title=f"{name} is ready for Active mode", message=outcome)
