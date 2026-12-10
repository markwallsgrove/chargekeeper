from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.chargekeeper.needs import Ignored
from custom_components.chargekeeper.notify import (
    FORGET_AFTER,
    READY_KEY,
    SNOOZE,
    Action,
    Button,
    Notice,
    Sent,
    action_id,
    ambiguous,
    conflict,
    due,
    parse_action,
    plug_in,
    ready,
    remembered,
    sun_short,
)
from custom_components.chargekeeper.planner import Charge

LONDON = ZoneInfo("Europe/London")
# Friday 4 December 2026, 20:00.
NOW = datetime(2026, 12, 4, 20, tzinfo=LONDON)
OXFORD = Charge(
    start=NOW + timedelta(hours=3),
    end=NOW + timedelta(hours=5),
    level_from=66,
    level_to=74,
    need_level=74,
    energy_kwh=4.2,
    cost=None,
    label="Oxford trip Sat 09:00",
    need="cal-oxford",
    short=False,
)


def _remind(charges: list[Charge], *, plugged_in: bool = False, home: bool = True) -> Notice | None:
    return plug_in("Tessi", charges, level=66, plugged_in=plugged_in, home=home, now=NOW, tz=LONDON)


def test_a_car_home_and_unplugged_is_reminded_3_hours_before_its_charge() -> None:
    assert _remind([OXFORD]) == Notice(
        key="plug-cal-oxford",
        title="Plug in Tessi by 23:00",
        message="Oxford trip Sat 09:00 needs 74%. Now 66%, not plugged in.",
        need="cal-oxford",
    )


def test_a_charge_that_has_started_asks_to_plug_in_now() -> None:
    started = replace(OXFORD, start=NOW - timedelta(minutes=10))

    reminder = _remind([started])

    assert reminder is not None
    assert reminder.title == "Plug in Tessi now"


@pytest.mark.parametrize(
    ("charges", "plugged_in", "home"),
    [
        ([OXFORD], True, True),
        ([OXFORD], False, False),
        ([replace(OXFORD, start=NOW + timedelta(hours=3, minutes=1))], False, True),
        ([replace(OXFORD, start=NOW - timedelta(hours=2), end=NOW)], False, True),
        # A charge logged before needs had keys meets no need the Owner can skip.
        ([replace(OXFORD, need="")], False, True),
        ([], False, True),
    ],
    ids=["plugged in", "away", "more than 3 hours", "over", "no need", "no charge"],
)
def test_no_reminder_when_none_is_needed(charges: list[Charge], plugged_in: bool, home: bool) -> None:
    assert _remind(charges, plugged_in=plugged_in, home=home) is None


def test_a_notice_goes_once_unless_snoozed() -> None:
    notice = ready("Tessi", "28 days learned.")

    assert due(notice, {}, NOW)
    assert not due(notice, {READY_KEY: Sent(at=NOW)}, NOW + timedelta(days=9))
    snoozed = {READY_KEY: Sent(at=NOW, again=NOW + SNOOZE)}
    assert not due(notice, snoozed, NOW + SNOOZE - timedelta(seconds=1))
    assert due(notice, snoozed, NOW + SNOOZE)


def test_old_notices_are_forgotten_except_ready_for_active() -> None:
    old = Sent(at=NOW - FORGET_AFTER)
    sent = {READY_KEY: old, "plug-old": old, "plug-new": Sent(at=NOW - timedelta(days=1))}

    assert set(remembered(sent, NOW)) == {READY_KEY, "plug-new"}


def test_sent_round_trips_through_the_store() -> None:
    for sent in (Sent(at=NOW), Sent(at=NOW, again=NOW + SNOOZE)):
        assert Sent.from_json(sent.to_json()) == sent


def test_a_button_round_trips_through_its_action() -> None:
    action = action_id("entry-1", Button.NOT_DRIVING, "departure-2026-12-05")

    assert parse_action(action) == Action(entry_id="entry-1", button=Button.NOT_DRIVING, key="departure-2026-12-05")


@pytest.mark.parametrize(
    "action", ["", "OTHER|entry-1|snooze|key", "chargekeeper|entry-1|dance|key", "chargekeeper|entry-1|snooze"]
)
def test_another_integrations_action_is_not_ours(action: str) -> None:
    assert parse_action(action) is None


def test_an_ambiguous_tag_names_each_car_tag() -> None:
    event = Ignored(label="Dentist", at=datetime(2026, 12, 10, 9, tzinfo=LONDON), reason="Plain #car with several cars")

    assert ambiguous([event], ["#tessi", "#zoe"], LONDON) == [
        Notice(
            key="ambiguous-Dentist-2026-12-10T09:00:00+00:00",
            title="Calendar tag is ambiguous",
            message='"Dentist #car" Thu 09:00: 2 cars are set up. Use #tessi or #zoe. Ignored until then.',
        )
    ]


def test_two_cars_charging_at_once_on_one_charger_conflict() -> None:
    theirs = replace(OXFORD, start=NOW + timedelta(hours=4), end=NOW + timedelta(hours=6))

    notice = conflict("Tessi", "Zoe", [OXFORD], [theirs], now=NOW, tz=LONDON)

    assert notice is not None
    assert notice.key == "conflict-Zoe-2026-12-05"
    assert notice.title == "Tessi and Zoe both need the charger"
    assert notice.message.startswith("Both plan to charge Sat 00:00–01:00 on the charger they share.")  # noqa: RUF001


def test_charges_that_do_not_overlap_or_are_over_do_not_conflict() -> None:
    after = replace(OXFORD, start=OXFORD.end, end=OXFORD.end + timedelta(hours=1))
    past = replace(OXFORD, start=NOW - timedelta(hours=3), end=NOW - timedelta(hours=1))

    assert conflict("Tessi", "Zoe", [OXFORD], [after], now=NOW, tz=LONDON) is None
    assert conflict("Tessi", "Zoe", [past], [past], now=NOW, tz=LONDON) is None


def test_ready_for_active_has_no_buttons() -> None:
    assert ready("Tessi", "28 days learned.") == Notice(
        key=READY_KEY, title="Tessi is ready for Active mode", message="28 days learned."
    )


def test_a_solar_charge_that_ended_short_tells_of_the_grid_charge_booked() -> None:
    sunlit = replace(OXFORD, start=NOW - timedelta(hours=6), end=NOW - timedelta(hours=1), solar=True)

    notice = sun_short("Tessi", [sunlit], [OXFORD], now=NOW, tz=LONDON)

    assert notice == Notice(
        key="sun-short-cal-oxford",
        title="Sun was short: grid charge booked",
        message="Tessi did not reach 74% for Oxford trip Sat 09:00 from the sun. It charges from the grid Fri 23:00–01:00 instead.",  # noqa: E501, RUF001
    )
    # Still running, or no grid charge for that need: nothing to tell.
    assert sun_short("Tessi", [replace(sunlit, end=NOW + timedelta(hours=1))], [OXFORD], now=NOW, tz=LONDON) is None
    assert sun_short("Tessi", [sunlit], [replace(OXFORD, need="cal-bath")], now=NOW, tz=LONDON) is None
