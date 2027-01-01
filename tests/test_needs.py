from dataclasses import replace
from datetime import date, datetime, timedelta
from math import pi
from zoneinfo import ZoneInfo

import pytest

from custom_components.chargekeeper.needs import (
    EARTH_RADIUS_KM,
    CalendarEvent,
    Context,
    Manual,
    Place,
    Source,
    distance_km,
    kwh_per_km,
    needs,
    winter_factor,
)
from custom_components.chargekeeper.usage import Season

LONDON = ZoneInfo("Europe/London")
# Wednesday 2 December 2026, noon.
NOW = datetime(2026, 12, 2, 12, tzinfo=LONDON)
HOME = Place(51.5, -0.5)
# 86 km by road from home: the straight line is 86 / 1.3 km due north.
OXFORD = Place(HOME.latitude + 86 / 1.3 / (EARTH_RADIUS_KM * pi / 180), HOME.longitude)
CONTEXT = Context(
    now=NOW,
    tz=LONDON,
    tag="#tessi",
    only_car=True,
    ready_before=timedelta(hours=1),
    reserve_floor=20,
    capacity_kwh=52.5,
    learned={},
    home=HOME,
    places={"Oxford OX1": OXFORD, "Nowhere": None},
)


def _event(
    summary: str, start: datetime, location: str | None = None, *, all_day: bool = False, description: str = ""
) -> CalendarEvent:
    return CalendarEvent(
        calendar="calendar.family",
        summary=summary,
        description=description,
        start=start,
        all_day=all_day,
        location=location,
    )


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=LONDON)


def test_the_calendar_board_gives_its_needs() -> None:
    events = [
        _event("Dentist", _at(3, 10)),
        _event("Oxford – Gran's #tessi", _at(5, 9), "Oxford OX1"),  # noqa: RUF001
        _event("Airport run #tessi 250km", _at(9, 7, 30)),
        _event("Manchester #Tessi 100%", _at(12, 8)),
        _event("Football #car", _at(14, 18)),
    ]

    found, ignored = needs(CONTEXT, events, [])

    assert ignored == ()
    assert [(need.label, need.ready_by, round(need.level), need.basis) for need in found] == [
        ("Oxford – Gran's", _at(5, 8), 74, "Location: 2 × 86 km"),  # noqa: RUF001
        ("Airport run", _at(9, 6, 30), 99, "250 km in tag"),
        ("Manchester", _at(12, 7), 100, "100% in tag"),
        ("Football", _at(14, 17), 100, "Plain #car, one car. No trip given: full"),
    ]
    # 0.15 kWh/km with the winter factor 1.1, on 52.5 kWh, over the 20% reserve.
    assert found[0].level == pytest.approx(20 + 172 * 0.165 / 52.5 * 100)
    assert {need.source for need in found} == {Source.CALENDAR}
    assert found[0].id.startswith("cal-")
    assert found[0].at == _at(5, 9)


def test_plain_car_tag_is_ignored_with_several_cars() -> None:
    found, ignored = needs(replace(CONTEXT, only_car=False), [_event("Football #car", _at(14, 18))], [])

    assert found == ()
    assert [(event.label, event.reason) for event in ignored] == [("Football", "Plain #car with several cars")]


def test_a_tag_in_the_description_counts_and_the_title_is_the_label() -> None:
    events = [
        _event("Charge Tessi", _at(8, 0), all_day=True, description="Notes\n#tessi 100%"),
        _event("Football", _at(14, 18), description="Bring boots #car"),
    ]

    found, _ = needs(CONTEXT, events, [])

    assert [(need.label, need.ready_by, need.level, need.basis) for need in found] == [
        ("Charge Tessi", _at(8, 7), 100, "100% in tag"),
        ("Football", _at(14, 17), 100, "Plain #car, one car. No trip given: full"),
    ]


def test_a_tag_in_the_title_wins_over_the_description() -> None:
    (need,), _ = needs(CONTEXT, [_event("Trip #tessi 80%", _at(8, 9), description="#tessi 50%")], [])

    assert (need.label, need.level) == ("Trip", 80)


def test_a_plain_car_tag_in_the_description_is_ignored_with_several_cars() -> None:
    event = _event("Football", _at(14, 18), description="#car")

    found, ignored = needs(replace(CONTEXT, only_car=False), [event], [])

    assert found == ()
    assert [(event.label, event.reason) for event in ignored] == [("Football", "Plain #car with several cars")]


def test_another_cars_tag_is_not_this_car() -> None:
    found, ignored = needs(CONTEXT, [_event("#zippy 80% then #tessi 60%", _at(3, 9)), _event("#zippy", _at(3, 9))], [])

    assert [(need.label, need.level) for need in found] == [("#zippy 80% then", 60)]
    assert ignored == ()


def test_past_events_are_skipped_and_a_late_need_is_ready_now() -> None:
    events = [_event("Gone #tessi", _at(2, 11)), _event("Soon #tessi 50%", _at(2, 12, 30))]

    (need,), _ = needs(CONTEXT, events, [])

    assert need.label == "Soon"
    assert need.ready_by == NOW


def test_an_all_day_event_is_ready_in_the_morning() -> None:
    (need,), _ = needs(CONTEXT, [_event("#tessi 90%", _at(4, 0), all_day=True)], [])

    assert need.ready_by == _at(4, 7)
    assert need.label == "Calendar event"


def test_a_location_the_map_does_not_know_needs_a_full_battery() -> None:
    events = [_event("A #tessi", _at(3, 9), "Nowhere"), _event("B #tessi", _at(3, 10), "Not looked up")]

    found, _ = needs(CONTEXT, events, [])

    assert [(need.level, need.basis) for need in found] == [
        (100, "Location not found: full"),
        (100, "Location not looked up yet: full"),
    ]


def test_a_trip_longer_than_the_battery_needs_it_full() -> None:
    (need,), _ = needs(CONTEXT, [_event("#tessi 900km", _at(3, 9))], [])

    assert need.level == 100


def test_learned_seasons_replace_the_default_use() -> None:
    learned = {Season.WINTER: 0.2, Season.SUMMER: 0.125}

    assert kwh_per_km({}, date(2026, 12, 1)) == pytest.approx(0.165)
    assert kwh_per_km({}, date(2026, 7, 1)) == 0.15
    assert kwh_per_km(learned, date(2026, 12, 1)) == 0.2
    assert winter_factor({}) == 1.1
    assert winter_factor({Season.WINTER: 0.2}) == 1.1
    assert winter_factor(learned) == 1.6
    (need,), _ = needs(replace(CONTEXT, learned=learned), [_event("#tessi 105km", _at(3, 9))], [])
    assert need.level == pytest.approx(60)


def test_the_owners_needs_join_the_calendars() -> None:
    manual = [
        Manual(id="need-1", at=_at(4, 8), label="Level", level=80),
        Manual(id="need-2", at=_at(4, 9), label="Trip", km=105),
        Manual(id="need-3", at=_at(4, 10), label="Full"),
        Manual(id="need-4", at=_at(1, 10), label="Past"),
    ]

    found, _ = needs(CONTEXT, [_event("#tessi 50%", _at(4, 7))], manual)

    assert [(need.id, need.ready_by, round(need.level), need.basis) for need in found] == [
        (found[0].id, _at(4, 6), 50, "50% in tag"),
        ("need-1", _at(4, 7), 80, "80% asked"),
        ("need-2", _at(4, 8), 53, "105 km asked"),
        ("need-3", _at(4, 9), 100, "No trip given: full"),
    ]
    assert found[1].source is Source.MANUAL
    assert Manual.from_json(manual[1].to_json()) == manual[1]


def test_calendar_events_read_from_the_service_response() -> None:
    timed = CalendarEvent.from_response(
        "calendar.family",
        {"start": "2026-12-05T09:00:00+00:00", "summary": "Oxford", "description": "#tessi", "location": ""},
        LONDON,
    )
    all_day = CalendarEvent.from_response("calendar.family", {"start": "2026-12-05"}, LONDON)

    assert (timed.start, timed.all_day, timed.location, timed.summary, timed.description) == (
        _at(5, 9),
        False,
        None,
        "Oxford",
        "#tessi",
    )
    assert (all_day.start, all_day.all_day, all_day.summary, all_day.description) == (_at(5, 0), True, "", "")


def test_distance_is_the_great_circle() -> None:
    assert distance_km(HOME, HOME) == 0
    assert distance_km(HOME, OXFORD) == pytest.approx(86 / 1.3)
