from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from custom_components.chargekeeper.active import (
    COMMAND_BUDGET,
    Aim,
    Budget,
    ChargeNow,
    Command,
    Hold,
    Reading,
    commands,
    decide,
    finished,
    limit,
    owner_limit,
    spent,
    target,
)
from custom_components.chargekeeper.const import Role
from custom_components.chargekeeper.planner import Charge

NOW = datetime(2026, 12, 2, 2, tzinfo=UTC)
TODAY = NOW.date()
CHARGE = Charge(
    start=NOW - timedelta(hours=1),
    end=NOW + timedelta(hours=2),
    level_from=40,
    level_to=70,
    need_level=70,
    energy_kwh=15.75,
    cost=None,
    label="Need",
    need="cal-need",
    short=False,
)
# Plugged in at home, online, the limit and both switches known: the plan wants a charge to 70%.
READING = Reading(
    now=NOW,
    today=TODAY,
    level=50,
    plugged_in=True,
    home=True,
    online=True,
    limit=70,
    with_charger=True,
    charger_on=True,
    car_switch_on=True,
)


def test_the_target_is_the_override_or_the_charge_running_now() -> None:
    assert target([CHARGE], NOW, None) == 70
    assert target([CHARGE], NOW + timedelta(hours=2), None) is None
    assert target([CHARGE], NOW, ChargeNow(level=90, since=NOW)) == 90


def test_the_owner_set_the_limit_when_it_moved_from_the_one_last_seen() -> None:
    assert owner_limit(replace(READING, limit=80), 70) == 80
    assert owner_limit(READING, 70) is None
    assert owner_limit(READING, None) is None
    assert owner_limit(replace(READING, limit=None), 70) is None


def test_the_target_is_the_need_not_where_the_charge_is_planned_to_end() -> None:
    assert target([replace(CHARGE, level_to=96.4, need_level=100, short=True)], NOW, None) == 100


def test_replans_that_move_where_a_charge_ends_send_the_car_nothing() -> None:
    # Near the end of a short calibration charge, each replan moves where it ends.
    reading = replace(READING, level=91, limit=100)
    for level_to in (94.8, 96.9, 95.3, 97.4):
        charge = replace(CHARGE, level_to=level_to, need_level=100, short=True)

        assert commands(reading, [charge], None, 60, Budget()) == []


def test_the_limit_is_whole_and_between_50_and_100() -> None:
    assert limit(70.2, 80) == 71
    assert limit(None, 80) == 80
    assert limit(30, 80) == 50
    assert limit(100.5, 80) == 100


def test_nothing_happens_away_from_home_or_unplugged() -> None:
    assert commands(replace(READING, home=False, charger_on=False), [CHARGE], None, 80, Budget()) == []
    assert commands(replace(READING, plugged_in=False, charger_on=False), [CHARGE], None, 80, Budget()) == []


def test_nothing_changes_when_the_car_already_follows_the_plan() -> None:
    assert commands(READING, [CHARGE], None, 80, Budget()) == []


def test_the_limit_goes_first_then_the_charger_starts() -> None:
    reading = replace(READING, limit=80, charger_on=False)

    assert commands(reading, [CHARGE], None, 80, Budget()) == [
        Command(Role.CHARGE_LIMIT, 70),
        Command(Role.CHARGER_SWITCH, True),
    ]


def test_with_no_charge_due_the_charger_stops_and_the_limit_rests_at_the_band() -> None:
    assert commands(replace(READING, limit=70), [], None, 80, Budget()) == [
        Command(Role.CHARGE_LIMIT, 80),
        Command(Role.CHARGER_SWITCH, False),
    ]


def test_the_charger_stops_once_the_car_reaches_its_level() -> None:
    assert commands(replace(READING, level=70), [CHARGE], None, 80, Budget()) == [Command(Role.CHARGER_SWITCH, False)]


def test_an_unknown_level_still_charges() -> None:
    assert commands(replace(READING, level=None, charger_on=False), [CHARGE], None, 80, Budget()) == [
        Command(Role.CHARGER_SWITCH, True)
    ]


def test_the_charger_rests_15_minutes_between_changes() -> None:
    reading = replace(READING, charger_on=False)
    recent = Budget(charger_at=NOW - timedelta(minutes=14))

    assert commands(reading, [CHARGE], None, 80, recent) == []
    assert commands(reading, [CHARGE], None, 80, replace(recent, charger_at=NOW - timedelta(minutes=15))) == [
        Command(Role.CHARGER_SWITCH, True)
    ]


def test_without_a_charger_switch_the_car_switch_starts_charging() -> None:
    reading = replace(READING, with_charger=False, charger_on=None, car_switch_on=False)

    assert commands(reading, [CHARGE], None, 80, Budget()) == [Command(Role.CHARGE_SWITCH, True)]


def test_an_unavailable_charger_switch_never_falls_back_to_the_car() -> None:
    reading = replace(READING, charger_on=None, car_switch_on=False)

    assert commands(reading, [CHARGE], None, 80, Budget()) == []


def test_an_offline_car_gets_no_command() -> None:
    reading = replace(READING, online=False, limit=80, with_charger=False, charger_on=None, car_switch_on=False)

    assert commands(reading, [CHARGE], None, 80, Budget()) == []


def test_unknown_states_get_no_command() -> None:
    reading = replace(READING, limit=None, with_charger=False, charger_on=None, car_switch_on=None)

    assert commands(reading, [CHARGE], None, 80, Budget()) == []


def test_the_budget_drops_car_commands_but_not_the_charger() -> None:
    full = Budget(day=TODAY, commands=COMMAND_BUDGET)
    reading = replace(READING, limit=80, charger_on=False)

    assert commands(reading, [CHARGE], None, 80, full) == [Command(Role.CHARGER_SWITCH, True)]
    plug = replace(reading, with_charger=False, charger_on=None, car_switch_on=False)
    assert commands(plug, [CHARGE], None, 80, full) == []
    one_left = replace(full, commands=COMMAND_BUDGET - 1)
    assert commands(plug, [CHARGE], None, 80, one_left) == [Command(Role.CHARGE_LIMIT, 70)]


def test_each_decision_says_what_it_aims_for() -> None:
    assert decide(replace(READING, home=False), [CHARGE], None, 80, Budget()).aim is Aim.AWAY
    following = decide(READING, [CHARGE], None, 80, Budget())
    assert (following.aim, following.charge, following.level, following.charging) == (Aim.PLAN, CHARGE, 70, True)
    assert decide(READING, [CHARGE], ChargeNow(level=90, since=NOW), 80, Budget()).aim is Aim.CHARGE_NOW
    assert decide(READING, [], None, 80, Budget()).aim is Aim.REST


def test_each_command_held_back_says_why() -> None:
    offline = replace(READING, online=False, limit=80, with_charger=False, charger_on=None, car_switch_on=False)
    assert decide(offline, [CHARGE], None, 80, Budget()).held == (
        (Command(Role.CHARGE_LIMIT, 70), Hold.OFFLINE),
        (Command(Role.CHARGE_SWITCH, True), Hold.OFFLINE),
    )
    resting = decide(replace(READING, charger_on=False), [CHARGE], None, 80, Budget(charger_at=NOW))
    assert resting.held == ((Command(Role.CHARGER_SWITCH, True), Hold.RESTING),)
    full = Budget(day=TODAY, commands=COMMAND_BUDGET)
    spent_out = decide(replace(READING, limit=80, charger_on=False), [CHARGE], None, 80, full)
    assert spent_out.sent == (Command(Role.CHARGER_SWITCH, True),)
    assert spent_out.held == ((Command(Role.CHARGE_LIMIT, 70), Hold.BUDGET),)


def test_a_current_change_held_back_says_why() -> None:
    reading = replace(READING, current=10, max_current=16, current_on_car=True)
    assert decide(reading, [CHARGE], None, 80, Budget(current_at=NOW)).held == (
        (Command(Role.CURRENT_CONTROL, 16), Hold.RESTING),
    )
    assert decide(replace(reading, online=False), [CHARGE], None, 80, Budget()).held == (
        (Command(Role.CURRENT_CONTROL, 16), Hold.OFFLINE),
    )


def test_charge_now_charges_to_its_level_past_the_plan() -> None:
    reading = replace(READING, charger_on=False)

    assert commands(reading, [], ChargeNow(level=80, since=NOW), 80, Budget()) == [
        Command(Role.CHARGE_LIMIT, 80),
        Command(Role.CHARGER_SWITCH, True),
    ]


def test_charge_now_ends_at_its_level_or_unplugged() -> None:
    override = ChargeNow(level=80, since=NOW)

    assert finished(READING, None) is False
    assert finished(READING, override) is False
    assert finished(replace(READING, level=None), override) is False
    assert finished(replace(READING, level=80), override) is True
    assert finished(replace(READING, plugged_in=False), override) is True


def test_only_car_commands_count_and_the_charger_change_is_timed() -> None:
    sent = [Command(Role.CHARGE_LIMIT, 70), Command(Role.CHARGER_SWITCH, True)]

    assert spent(Budget(), sent, READING) == Budget(day=TODAY, commands=1, charger_at=NOW)
    assert spent(Budget(), [Command(Role.CHARGE_SWITCH, False)], READING) == Budget(day=TODAY, commands=1)
    assert spent(Budget(), [Command(Role.CHARGER_SWITCH, False)], READING) == Budget(charger_at=NOW)


def test_the_budget_starts_again_each_day() -> None:
    budget = Budget(day=TODAY - timedelta(days=1), commands=COMMAND_BUDGET)

    assert budget.used(TODAY) == 0
    assert budget.spend(TODAY, 2) == Budget(day=TODAY, commands=2)


@pytest.mark.parametrize(
    "budget",
    [Budget(), Budget(day=date(2026, 12, 2), commands=3, charger_at=NOW)],
)
def test_the_budget_round_trips(budget: Budget) -> None:
    assert Budget.from_json(budget.to_json()) == budget


def test_charge_now_round_trips() -> None:
    override = ChargeNow(level=80, since=NOW)

    assert ChargeNow.from_json(override.to_json()) == override
