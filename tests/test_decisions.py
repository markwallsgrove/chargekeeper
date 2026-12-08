from dataclasses import replace
from datetime import date, timedelta
from itertools import pairwise

from hypothesis import given, strategies as st

from custom_components.chargekeeper.active import Aim, Command, Decision, Hold
from custom_components.chargekeeper.chemistry import Chemistry
from custom_components.chargekeeper.const import Role
from custom_components.chargekeeper.decisions import (
    Day,
    Draft,
    Entry,
    Kind,
    Outcome,
    Watched,
    act_draft,
    calibration_buffer,
    commands_sent,
    day_draft,
    fold,
    hand_back_draft,
    plan_draft,
    review,
    rewatch,
    score,
    stream,
    waiting_draft,
)
from custom_components.chargekeeper.planner import DEFAULTS, Charge, plan

from .test_planner import LONDON, NOW, _at, _situation

PLAN = plan(_situation())
CHARGE = Charge(
    start=_at(2, 2),
    end=_at(2, 5, 30),
    level_from=31,
    level_to=62,
    need_level=62,
    energy_kwh=16.3,
    cost=1.2,
    label="Departure",
    need="dep",
    short=False,
)
HELD = Draft(kind=Kind.HELD, summary="Held back: car offline", detail="Wanted charger on", data={})


def test_a_new_plan_lists_its_charges_and_an_unchanged_one_points_back() -> None:
    first = plan_draft(replace(PLAN, charges=(CHARGE,)), 31, None)
    assert (first.summary, first.detail) == ("New plan: 1 charge", "Mon 02:00-05:30 to 62% (grid) for Departure")
    assert first.data["level"] == 31
    entry = fold(None, first, NOW, 7)

    again = plan_draft(replace(PLAN, charges=(CHARGE,)), 35, entry)
    assert (again.summary, again.detail) == ("Replanned: unchanged", "Same as #7")
    third = plan_draft(replace(PLAN, charges=(CHARGE,)), 36, fold(entry, again, NOW, 8))
    assert third.detail == "Same as #7"
    assert plan_draft(replace(PLAN, charges=()), 35, entry).summary == "New plan: no charge"
    two = plan_draft(replace(PLAN, charges=(CHARGE, replace(CHARGE, solar=True))), 35, entry)
    assert two.summary == "New plan: 2 charges"
    assert "(solar)" in two.detail
    assert plan_draft(replace(PLAN, charges=()), 35, None).detail == "No need is short"


def test_the_same_decision_folds_and_a_different_one_is_new() -> None:
    held = fold(None, HELD, NOW, 1)
    later = NOW + timedelta(minutes=5)

    assert fold(held, HELD, later, 2) == replace(held, repeats=2, last_at=later)
    assert fold(held, replace(HELD, detail="Wanted limit 62%"), later, 2).seq == 2
    outcome = fold(None, replace(HELD, kind=Kind.OUTCOME), NOW, 3)
    assert fold(outcome, replace(HELD, kind=Kind.OUTCOME), later, 4).seq == 4
    assert stream(Kind.ACT) == stream(Kind.HELD) == {Kind.ACT, Kind.HELD}
    assert stream(Kind.PLAN) == {Kind.PLAN}


@given(st.lists(st.sampled_from(["a", "b"]), max_size=30))
def test_folding_keeps_the_numbers_in_order_and_counts_every_run(summaries: list[str]) -> None:
    entries: list[Entry] = []
    for minute, summary in enumerate(summaries):
        draft = replace(HELD, summary=summary)
        entry = fold(entries[-1] if entries else None, draft, NOW + timedelta(minutes=minute), len(entries) + 1)
        if entries and entry.seq == entries[-1].seq:
            entries[-1] = entry
        else:
            entries.append(entry)

    assert [entry.seq for entry in entries] == list(range(1, len(entries) + 1))
    assert sum(entry.repeats for entry in entries) == len(summaries)
    assert all(a.summary != b.summary for a, b in pairwise(entries))


def test_an_entry_round_trips() -> None:
    entry = replace(fold(None, HELD, NOW, 1), repeats=3, last_at=NOW + timedelta(minutes=10))

    assert Entry.from_json(entry.to_json()) == entry
    assert Entry.from_json(fold(None, HELD, NOW, 1).to_json()) == fold(None, HELD, NOW, 1)


def _decision(**changes: object) -> Decision:
    base = Decision(aim=Aim.PLAN, level=62, charging=True, amps=16, charge=CHARGE)
    return replace(base, **changes)  # type: ignore[arg-type]


def test_an_action_says_what_it_sent_and_how_each_command_went() -> None:
    results = [(Command(Role.CHARGE_LIMIT, 62), None), (Command(Role.CHARGER_SWITCH, True), "Charger is offline")]
    draft = act_draft(_decision(), results, 31, LONDON)

    assert draft is not None
    assert (draft.kind, draft.summary) == (Kind.ACT, "Started charging at 31%, aiming for 62%")
    assert draft.detail == (
        "For plan charge Mon 02:00-05:30 to 62% (grid) for Departure · "
        "Sent: limit 62% ✓, charger on ✗ (Charger is offline)"
    )
    assert draft.data["sent"][1] == {"role": "charger_switch", "value": True, "error": "Charger is offline"}


def test_each_kind_of_action_has_its_own_summary() -> None:
    stop = act_draft(
        _decision(aim=Aim.REST, level=None, charging=False), [(Command(Role.CHARGE_SWITCH, False), None)], None, LONDON
    )
    assert stop is not None
    assert (stop.summary, stop.detail) == ("Stopped charging", "For no charge due · Sent: car charging off ✓")
    current = act_draft(
        _decision(aim=Aim.SOLAR, held=((Command(Role.CHARGE_LIMIT, 80), Hold.BUDGET),)),
        [(Command(Role.CURRENT_CONTROL, 8), None)],
        50,
        LONDON,
    )
    assert current is not None
    assert current.summary == "Changed current 8 A"
    assert current.detail == "For spare solar · Sent: current 8 A ✓ · Held: limit 80% (command budget spent)"
    now = act_draft(_decision(aim=Aim.SOLAR, level=None), [(Command(Role.CHARGER_SWITCH, True), None)], 40, LONDON)
    assert now is not None
    assert now.summary == "Started charging at 40%"


def test_commands_held_back_say_why_and_no_change_logs_nothing() -> None:
    held = _decision(
        aim=Aim.CHARGE_NOW,
        level=90,
        held=((Command(Role.CHARGE_LIMIT, 90), Hold.OFFLINE), (Command(Role.CHARGER_SWITCH, True), Hold.RESTING)),
    )
    draft = act_draft(held, [], 40, LONDON)

    assert draft is not None
    assert draft.summary == "Held back: car offline, less than 15 minutes since the last change"
    assert draft.detail == (
        "Wanted limit 90% (car offline), charger on (less than 15 minutes since the last change) for charge now to 90%"
    )
    assert act_draft(_decision(), [], 40, LONDON) is None


def test_handing_back_and_waiting_for_the_level_are_logged() -> None:
    back = hand_back_draft([(Command(Role.CHARGER_SWITCH, True), None)])
    assert (back.kind, back.detail) == (Kind.ACT, "Passive mode · Sent: charger on ✓")
    waiting = waiting_draft(_at(1, 21, 40), LONDON)
    assert (waiting.kind, waiting.summary) == (Kind.HELD, "Held back: level assumed")
    assert waiting.detail == "Waiting for the car to report its level, last seen Sun 21:40"


WATCHED = Watched(key="dep", label="Departure", ready_by=_at(2, 7, 30), level=62)


def test_needs_are_scored_when_their_time_comes() -> None:
    later = replace(WATCHED, key="eve", ready_by=_at(2, 18))
    at = _at(2, 7, 35)

    drafts, left = score([WATCHED, later], at, 58, LONDON)
    assert left == [later]
    assert [(d.summary, d.detail) for d in drafts] == [
        ("Departure Mon 07:30: missed", "Needed 62%, had 58%. Short by 4%")
    ]
    assert drafts[0].data["outcome"] == Outcome.MISSED
    met, _ = score([WATCHED], at, 61.5, LONDON)
    assert (met[0].summary, met[0].data["outcome"]) == ("Departure Mon 07:30: met", Outcome.MET)
    unknown, _ = score([WATCHED], at, None, LONDON)
    assert (unknown[0].summary, unknown[0].data["outcome"]) == ("Departure Mon 07:30: level unknown", Outcome.UNKNOWN)


def test_a_new_plan_keeps_needs_still_to_score_and_drops_skipped_ones() -> None:
    need = PLAN.needs[0]
    gone = replace(WATCHED, key="gone", ready_by=need.ready_by + timedelta(hours=1))
    due = replace(WATCHED, key="due", ready_by=NOW - timedelta(minutes=1))

    watch = rewatch([due, gone], PLAN, NOW)
    assert watch[0] == due
    assert "gone" not in {w.key for w in watch}
    assert {w.key for w in watch[1:]} == {n.key for n in PLAN.needs}
    assert Watched.from_json(watch[1].to_json()) == watch[1]


def test_a_calibration_need_is_watched_and_scored_with_its_buffer() -> None:
    early = plan(_situation(settings=DEFAULTS[Chemistry.LFP], calibration_buffer=timedelta(minutes=15), last_full=None))

    watch = rewatch([], early, NOW)
    calibration = next(need for need in watch if need.key.startswith("calibration-"))
    assert calibration.buffer_minutes == 15
    assert {need.buffer_minutes for need in watch if need is not calibration} == {None}
    assert Watched.from_json(calibration.to_json()) == calibration
    assert Watched.from_json(WATCHED.to_json() | {"buffer_minutes": None}) == WATCHED
    drafts, _ = score([calibration], calibration.ready_by, 97, LONDON)
    assert drafts[0].data["buffer_minutes"] == 15
    plain, _ = score([WATCHED], WATCHED.ready_by, 62, LONDON)
    assert "buffer_minutes" not in plain[0].data


def _calibration_outcome(outcome: Outcome, short: float, buffer_minutes: float | None = None) -> Entry:
    data: dict[str, object] = {"need": "calibration-2026-12-08", "outcome": outcome.value, "short": short}
    if buffer_minutes is not None:
        data["buffer_minutes"] = buffer_minutes
    return Entry(seq=1, at=NOW, kind=Kind.OUTCOME, summary="", detail="", data=data)


def _buffer(*entries: Entry) -> timedelta:
    # 52.5 kWh at 6.3 kW: each 1% short is 5 minutes of charging.
    return calibration_buffer(entries, power_kw=6.3, capacity_kwh=52.5)


def test_a_missed_calibration_starts_the_next_one_earlier_by_the_shortfall() -> None:
    assert _buffer() == timedelta()
    # Outcomes from before the buffer existed used none.
    assert _buffer(_calibration_outcome(Outcome.MISSED, 3)) == timedelta(minutes=15)
    assert _buffer(_calibration_outcome(Outcome.MISSED, 3, 15)) == timedelta(minutes=30)


def test_a_met_calibration_starts_the_next_one_a_little_later() -> None:
    assert _buffer(_calibration_outcome(Outcome.MET, 0, 15)) == timedelta(minutes=10)
    assert _buffer(_calibration_outcome(Outcome.MET, 0, 3)) == timedelta()
    assert _buffer(_calibration_outcome(Outcome.UNKNOWN, 0, 15)) == timedelta(minutes=15)


def test_the_buffer_follows_the_latest_calibration_outcome_only() -> None:
    older = _calibration_outcome(Outcome.MISSED, 3)
    morning = Entry(
        seq=3, at=NOW, kind=Kind.OUTCOME, summary="", detail="", data={"need": "morning-1", "outcome": "missed"}
    )
    latest = replace(_calibration_outcome(Outcome.MET, 0, 20), seq=2)

    assert _buffer(older, latest, morning) == timedelta(minutes=15)


@given(
    outcome=st.sampled_from([Outcome.MET, Outcome.MISSED, Outcome.UNKNOWN]),
    short=st.floats(min_value=-5, max_value=100),
    used=st.floats(min_value=0, max_value=1000),
)
def test_the_buffer_stays_between_none_and_two_hours(outcome: Outcome, short: float, used: float) -> None:
    buffer = _buffer(_calibration_outcome(outcome, short, used))

    assert timedelta() <= buffer <= timedelta(hours=2)
    if outcome is Outcome.MISSED and short > 0:
        assert buffer >= min(timedelta(minutes=used), timedelta(hours=2))


DAY = Day(
    day=date(2026, 12, 1),
    home_kwh=16.3,
    planned_kwh=15.8,
    cost=1.1,
    planned_cost=1.2,
    hours_above=3,
    hours_below=0,
    commands=6,
)


def test_a_day_scores_cost_and_hours_outside_the_band() -> None:
    draft = day_draft(DAY, band_high=80, reserve_floor=20)
    assert draft.summary == "Day Tue 01 Dec"
    assert draft.detail == (
        "16.3 kWh at home (planned 15.8), cost 1.10 (planned 1.20), 3 h above 80%, 0 h below 20%, 6 Tesla commands"
    )
    bare = day_draft(replace(DAY, planned_kwh=None, cost=None), band_high=80, reserve_floor=20)
    assert bare.detail.startswith("16.3 kWh at home, 3 h above")
    no_plan = day_draft(replace(DAY, planned_cost=None), band_high=80, reserve_floor=20)
    assert "cost 1.10, " in no_plan.detail


def test_only_car_commands_count_with_each_run() -> None:
    sent = {"sent": [{"role": "charge_limit", "value": 62, "error": None}, {"role": "charger_switch", "value": True}]}
    act = replace(fold(None, replace(HELD, kind=Kind.ACT, data=sent), NOW, 1), repeats=2)

    assert commands_sent([act, fold(None, HELD, NOW, 2)], frozenset({Role.CHARGE_LIMIT})) == 2


def test_the_review_scores_needs_and_days_and_explains_each_miss() -> None:
    planned = fold(None, plan_draft(replace(PLAN, charges=(CHARGE,)), 31, None), _at(1, 22), 1)
    held = replace(fold(None, HELD, _at(2, 2), 2), repeats=10, last_at=_at(2, 2, 45))
    old = fold(None, HELD, _at(1, 12), 3)
    missed = fold(None, score([WATCHED], _at(2, 7, 31), 58, LONDON)[0][0], _at(2, 7, 31), 4)
    met = fold(None, score([WATCHED], _at(2, 7, 31), 70, LONDON)[0][0], _at(2, 7, 32), 5)
    day = fold(None, day_draft(DAY, band_high=80, reserve_floor=20), _at(2, 0, 5), 6)
    other_day = fold(
        None, day_draft(replace(DAY, planned_kwh=None, cost=None), band_high=80, reserve_floor=20), _at(3, 0, 5), 7
    )
    entries = [old, planned, day, held, missed, met, other_day]

    found = review(entries, _at(1, 0), _at(3, 0, 5))
    assert (found.met, found.missed, found.unknown, found.days) == (1, 1, 0, 2)
    assert (found.home_kwh, found.planned_kwh, found.cost, found.planned_cost) == (32.6, 15.8, None, 2.4)
    assert (found.hours_above, found.hours_below, found.commands) == (6, 0, 12)
    assert [entry.seq for entry in found.misses[0].lead] == [2, 1]
    data = found.to_json()
    assert data["needs"] == {"met": 1, "missed": 1, "unknown": 0}
    assert data["misses"] == [{"outcome": missed.to_json(), "lead": [2, 1]}]
    empty = review(entries, _at(5, 0), _at(6, 0))
    assert (empty.cost, empty.days, empty.to_json()["planned_cost"]) == (None, 0, None)
    assert review([day], _at(1, 0), _at(4, 0)).to_json()["cost"] == 1.1
