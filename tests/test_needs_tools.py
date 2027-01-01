from datetime import datetime, timedelta
from math import pi
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.json import JsonValueType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.chargekeeper import CALENDAR_REFRESH, recorder
from custom_components.chargekeeper.const import Role
from custom_components.chargekeeper.needs import EARTH_RADIUS_KM, Place
from custom_components.chargekeeper.recorder import GEOCODE_URL, USER_AGENT

from .conftest import TESSI_ENTITIES
from .test_llm import _call

LONDON = ZoneInfo("Europe/London")
# Wednesday 2 December 2026, noon.
NOW = datetime(2026, 12, 2, 12, tzinfo=LONDON)
HOME = (51.5, -0.5)
# 86 km by road from home, due north.
OXFORD = (HOME[0] + 86 / 1.3 / (EARTH_RADIUS_KM * pi / 180), HOME[1])
FAMILY = "calendar.family"
EVENTS = [
    {"start": "2026-12-03T10:00:00+00:00", "end": "2026-12-03T11:00:00+00:00", "summary": "Dentist"},
    {
        "start": "2026-12-05T09:00:00+00:00",
        "end": "2026-12-06T17:00:00+00:00",
        "summary": "Oxford – Gran's #tessi",  # noqa: RUF001
        "location": "Oxford OX1",
    },
    {
        "start": "2026-12-04T09:00:00+00:00",
        "end": "2026-12-04T10:00:00+00:00",
        "summary": "Lost #tessi",
        "location": "Nowhere",
    },
]


class Calendars:
    """A stand-in for calendar.get_events: the events, or an error."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.events: list[dict[str, Any]] = list(EVENTS)
        self.error = False
        self.calls = 0
        hass.services.async_register("calendar", "get_events", self._get, supports_response=SupportsResponse.ONLY)

    async def _get(self, call: ServiceCall) -> ServiceResponse:
        self.calls += 1
        if self.error:
            raise HomeAssistantError("calendar offline")
        events: list[JsonValueType] = list(self.events)
        return {entity_id: {"events": events} for entity_id in call.data["entity_id"]}


@pytest.fixture
async def london(hass: HomeAssistant, freezer: FrozenDateTimeFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    hass.config.latitude, hass.config.longitude = HOME
    freezer.move_to(NOW)
    monkeypatch.setattr(recorder, "GEOCODE_GAP_SECONDS", 0)


@pytest.fixture
def calendars(hass: HomeAssistant) -> Calendars:
    return Calendars(hass)


@pytest.fixture
def nominatim(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    aioclient_mock.get(  # type: ignore[no-untyped-call]
        GEOCODE_URL,
        params={"q": "Oxford OX1", "format": "jsonv2", "limit": "1"},
        json=[{"lat": str(OXFORD[0]), "lon": str(OXFORD[1])}],
    )
    aioclient_mock.get(GEOCODE_URL, params={"q": "Nowhere", "format": "jsonv2", "limit": "1"}, json=[])  # type: ignore[no-untyped-call]
    return aioclient_mock


async def _ok(hass: HomeAssistant, name: str, args: dict[str, Any]) -> dict[str, Any]:
    error, data = await _call(hass, name, {"car": "Tessi", **args})
    assert not error, data
    result: dict[str, Any] = data
    return result


async def _watch(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add the family calendar and read it, as the next calendar refresh would."""
    hass.states.async_set(FAMILY, "off")
    await entry.runtime_data.async_refresh_calendars("#tessi")
    await hass.async_block_till_done()


@pytest.mark.usefixtures("london")
async def test_tagged_events_in_every_calendar_are_needs(
    hass: HomeAssistant,
    calendars: Calendars,
    nominatim: AiohttpClientMocker,
    loaded_entry: MockConfigEntry,
) -> None:
    await _watch(hass, loaded_entry)

    data = await _ok(hass, "list_needs", {})

    assert (data["tag"], data["calendars"], data["kwh_per_km"], data["winter_factor"]) == (
        "#tessi",
        [FAMILY],
        0.165,
        1.1,
    )
    assert [(need["label"], need["ready_by"], round(need["level"]), need["basis"]) for need in data["needs"]] == [
        ("Lost", "2026-12-04T08:00:00+00:00", 100, "Location not found: full"),
        ("Oxford – Gran's", "2026-12-05T08:00:00+00:00", 74, "Location: 2 × 86 km"),  # noqa: RUF001
    ]
    assert data["ignored"] == []
    assert {call[3]["User-Agent"] for call in nominatim.mock_calls} == {USER_AGENT}
    # Each place is looked up once.
    await loaded_entry.runtime_data.async_refresh_calendars("#tessi")
    assert nominatim.call_count == 2


@pytest.mark.usefixtures("london")
async def test_needs_reach_the_plan(
    hass: HomeAssistant,
    calendars: Calendars,
    nominatim: AiohttpClientMocker,
    loaded_entry: MockConfigEntry,
) -> None:
    hass.states.async_set(TESSI_ENTITIES[Role.LEVEL], "40")
    await _watch(hass, loaded_entry)

    data = await _ok(hass, "explain_plan", {})

    assert "Event needs: Lost 100% by Fri 08:00, Oxford – Gran's 74% by Sat 08:00." in data["steps"][1]["text"]  # noqa: RUF001
    assert "Lost needs a full battery, so it replaces this week's calibration charge." in data["steps"][1]["text"]
    assert (await _ok(hass, "get_plan", {}))["calibration_replaced_by"] == "Lost"


@pytest.mark.usefixtures("london")
async def test_a_plain_car_tag_with_two_cars_is_ignored(
    hass: HomeAssistant,
    calendars: Calendars,
    nominatim: AiohttpClientMocker,
    loaded_entry: MockConfigEntry,
) -> None:
    other = MockConfigEntry(domain=loaded_entry.domain, data={**loaded_entry.data, "name": "Zippy", "tag": "#zippy"})
    other.add_to_hass(hass)
    await hass.config_entries.async_setup(other.entry_id)
    calendars.events = [{"start": "2026-12-14T18:00:00+00:00", "summary": "Football #car"}]
    await _watch(hass, loaded_entry)

    data = await _ok(hass, "list_needs", {})

    assert data["needs"] == []
    assert data["ignored"] == [
        {"label": "Football", "at": "2026-12-14T18:00:00+00:00", "reason": "Plain #car with several cars"}
    ]


@pytest.mark.usefixtures("london")
async def test_a_calendar_that_fails_keeps_its_events(
    hass: HomeAssistant,
    calendars: Calendars,
    nominatim: AiohttpClientMocker,
    loaded_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _watch(hass, loaded_entry)
    calendars.error = True

    await loaded_entry.runtime_data.async_refresh_calendars("#tessi")

    assert len((await _ok(hass, "list_needs", {}))["needs"]) == 2
    assert "Could not read the calendars calendar.family: calendar offline" in caplog.text


@pytest.mark.usefixtures("london")
async def test_no_calendars_means_no_calendar_needs(
    hass: HomeAssistant,
    calendars: Calendars,
    nominatim: AiohttpClientMocker,
    loaded_entry: MockConfigEntry,
) -> None:
    await _watch(hass, loaded_entry)
    hass.states.async_remove(FAMILY)
    await loaded_entry.runtime_data.async_refresh_calendars("#tessi")

    assert (await _ok(hass, "list_needs", {}))["needs"] == []


@pytest.mark.usefixtures("london")
async def test_only_events_with_the_car_tag_are_kept_or_looked_up(
    hass: HomeAssistant,
    calendars: Calendars,
    aioclient_mock: AiohttpClientMocker,
    loaded_entry: MockConfigEntry,
) -> None:
    calendars.events = [
        {"start": "2026-12-14T09:00:00+00:00", "summary": "Dentist", "location": "Harley Street"},
        {"start": "2026-12-14T10:00:00+00:00", "summary": "Standup #work", "location": "Office"},
        {"start": "2026-12-14T11:00:00+00:00", "summary": "Trip #TESSI 90%"},
        {"start": "2026-12-14T12:00:00+00:00", "summary": "Football #car"},
        {"start": "2026-12-14T13:00:00+00:00", "summary": "Charge", "description": "#tessi 100%"},
    ]

    await _watch(hass, loaded_entry)

    assert [event.summary for event in loaded_entry.runtime_data.events] == [
        "Trip #TESSI 90%",
        "Football #car",
        "Charge",
    ]
    assert aioclient_mock.call_count == 0


@pytest.mark.usefixtures("london")
async def test_a_failed_lookup_is_tried_again(
    hass: HomeAssistant,
    calendars: Calendars,
    aioclient_mock: AiohttpClientMocker,
    loaded_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calendars.events = [EVENTS[1]]
    aioclient_mock.get(GEOCODE_URL, exc=aiohttp.ClientError("down"))  # type: ignore[no-untyped-call]
    await _watch(hass, loaded_entry)

    assert loaded_entry.runtime_data.places == {}
    assert "Could not look up Oxford OX1: down" in caplog.text
    (need,) = (await _ok(hass, "list_needs", {}))["needs"]
    assert need["basis"] == "Location not looked up yet: full"


@pytest.mark.usefixtures("london")
async def test_calendars_are_read_again_and_places_kept(
    hass: HomeAssistant,
    calendars: Calendars,
    nominatim: AiohttpClientMocker,
    loaded_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _watch(hass, loaded_entry)
    calls = calendars.calls

    freezer.tick(CALENDAR_REFRESH)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert calendars.calls == calls + 1

    await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert loaded_entry.runtime_data.places == {"Nowhere": None, "Oxford OX1": Place(*OXFORD)}
    assert nominatim.call_count == 2


@pytest.mark.usefixtures("london")
async def test_the_owner_adds_and_removes_needs(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    hass.states.async_set(TESSI_ENTITIES[Role.LEVEL], "40")

    full = await _ok(hass, "add_need", {"at": "2026-12-05T08:00", "label": "Manchester"})
    trip = await _ok(hass, "add_need", {"at": "2026-12-06T08:00:00+00:00", "km": 105})
    level = await _ok(hass, "add_need", {"at": "2026-12-07T08:00:00+00:00", "level": 80})

    assert full["replaces_calibration"] is True
    assert full["need"]["ready_by"] == "2026-12-05T07:00:00+00:00"
    assert (full["need"]["level"], full["need"]["basis"]) == (100, "No trip given: full")
    assert trip["replaces_calibration"] is False
    assert (trip["need"]["label"], trip["need"]["basis"]) == ("Added need", "105 km asked")
    assert level["need"]["level"] == 80
    listed = await _ok(hass, "list_needs", {})
    assert [need["source"] for need in listed["needs"]] == ["manual"] * 3

    removed = await _ok(hass, "remove_need", {"id": trip["need"]["id"]})

    assert removed == {"car": "Tessi", "removed": trip["need"]["id"]}
    assert len((await _ok(hass, "list_needs", {}))["needs"]) == 2


@pytest.mark.usefixtures("london")
async def test_adding_a_need_without_a_level_still_adds_it(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    added = await _ok(hass, "add_need", {"at": "2026-12-05T08:00"})

    assert added["replaces_calibration"] is False


@pytest.mark.usefixtures("london")
async def test_past_needs_are_dropped_when_another_is_added(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    await _ok(hass, "add_need", {"at": "2026-12-02T13:00"})
    freezer.move_to(NOW + timedelta(hours=2))

    await _ok(hass, "add_need", {"at": "2026-12-05T08:00"})

    assert len(loaded_entry.data["needs"]) == 1


@pytest.mark.parametrize(
    ("name", "args", "key"),
    [
        ("add_need", {"at": "2026-12-05T08:00", "level": 80, "km": 100}, "level_or_trip"),
        ("add_need", {"at": "2026-12-01T08:00"}, "past_need"),
        ("add_need", {"at": "Saturday"}, "invalid_input"),
        ("remove_need", {"id": "cal-0123456789"}, "calendar_need"),
        ("remove_need", {"id": "need-nope"}, "unknown_need"),
    ],
)
@pytest.mark.usefixtures("london")
async def test_needs_that_cannot_be_are_refused(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, name: str, args: dict[str, Any], key: str
) -> None:
    error, data = await _call(hass, name, {"car": "Tessi", **args})

    assert error
    assert data["error"] == key
