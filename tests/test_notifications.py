from datetime import timedelta
import logging
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

from custom_components.chargekeeper import NOTIFICATION_ACTION, service
from custom_components.chargekeeper.const import CONF_ENTITIES, CONF_MODE, CONF_NOTIFY, Role
from custom_components.chargekeeper.notify import Action, Button, action_id

from .conftest import CHARGER_SWITCH, TESSI_ENTITIES, Tesla
from .test_llm import _call
from .test_needs_tools import Calendars
from .test_plan_tools import NOW

LEVEL = TESSI_ENTITIES[Role.LEVEL]
PLUGGED_IN = TESSI_ENTITIES[Role.PLUGGED_IN]
LIMIT = TESSI_ENTITIES[Role.CHARGE_LIMIT]
LOCATION = TESSI_ENTITIES[Role.LOCATION]
PHONE = "notify.mobile_app_pixel"
# A new LFP car at 40% tonight: a calibration charge to 100% from 02:30, so the reminder goes from 23:30.
CALIBRATION = "calibration-2026-12-02"
REMIND_AT = 3 * 60 + 30


@pytest.fixture
async def london(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)


@pytest.fixture
def phone(hass: HomeAssistant) -> list[ServiceCall]:
    return async_mock_service(hass, "notify", PHONE.removeprefix("notify."))


async def _entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, *, name: str = "Tessi", mode: str = "passive", **data: Any
) -> MockConfigEntry:
    """A car at home and unplugged at 40%, with the Zaptec charger's switch mapped."""
    entities = {**config_entry.data[CONF_ENTITIES], Role.CHARGER_SWITCH.value: CHARGER_SWITCH}
    entry = MockConfigEntry(
        domain=config_entry.domain,
        title=name,
        unique_id=f"{config_entry.unique_id}-{name}",
        minor_version=3,
        data={**config_entry.data, "name": name, "tag": f"#{name.lower()}", CONF_ENTITIES: entities, CONF_MODE: mode}
        | data,
    )
    hass.states.async_set(LEVEL, "40")
    hass.states.async_set(LIMIT, "80")
    hass.states.async_set(LOCATION, "home")
    hass.states.async_set(PLUGGED_IN, "off")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def tessi(
    hass: HomeAssistant, london: None, tesla: Tesla, config_entry: MockConfigEntry, phone: list[ServiceCall]
) -> MockConfigEntry:
    """Tessi in Passive mode, telling the Owner's phone."""
    return await _entry(hass, config_entry, **{CONF_NOTIFY: PHONE})


async def _at(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: float) -> None:
    now = NOW + timedelta(minutes=minutes)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done()


async def _press(hass: HomeAssistant, entry: MockConfigEntry, button: Button, key: str) -> None:
    hass.bus.async_fire(NOTIFICATION_ACTION, {"action": action_id(entry.entry_id, button, key)})
    await hass.async_block_till_done()


async def _ok(hass: HomeAssistant, name: str, args: dict[str, Any]) -> dict[str, Any]:
    error, data = await _call(hass, name, {"car": "Tessi", **args})
    assert not error, data
    result: dict[str, Any] = data
    return result


def _titles(phone: list[ServiceCall]) -> list[str]:
    return [call.data["title"] for call in phone]


async def test_the_owner_is_reminded_to_plug_in_once(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry, phone: list[ServiceCall]
) -> None:
    await _at(hass, freezer, REMIND_AT - 5)
    assert phone == []

    await _at(hass, freezer, REMIND_AT)
    await _at(hass, freezer, REMIND_AT + 5)

    assert len(phone) == 1
    assert phone[0].data == {
        "title": "Plug in Tessi by 02:30",
        "message": "Weekly calibration charge needs 100%. Now 40%, not plugged in.",
        "data": {
            "tag": f"{tessi.entry_id}-plug-{CALIBRATION}",
            "actions": [
                {"action": action_id(tessi.entry_id, Button.SNOOZE, f"plug-{CALIBRATION}"), "title": "Snooze 1 h"},
                {"action": action_id(tessi.entry_id, Button.NOT_DRIVING, CALIBRATION), "title": "Not driving"},
            ],
        },
    }


async def test_snooze_reminds_again_in_an_hour_while_unplugged(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry, phone: list[ServiceCall]
) -> None:
    await _at(hass, freezer, REMIND_AT)
    await _press(hass, tessi, Button.SNOOZE, f"plug-{CALIBRATION}")

    await _at(hass, freezer, REMIND_AT + 55)
    assert len(phone) == 1
    await _at(hass, freezer, REMIND_AT + 60)
    assert _titles(phone) == ["Plug in Tessi by 02:30"] * 2

    await _press(hass, tessi, Button.SNOOZE, f"plug-{CALIBRATION}")
    hass.states.async_set(PLUGGED_IN, "on")
    await _at(hass, freezer, REMIND_AT + 125)
    assert len(phone) == 2


async def test_not_driving_skips_the_need_and_its_charge(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry, phone: list[ServiceCall]
) -> None:
    await _at(hass, freezer, REMIND_AT)
    await _press(hass, tessi, Button.NOT_DRIVING, CALIBRATION)

    plan = await _ok(hass, "get_plan", {})
    assert plan["skipped"] == [CALIBRATION]
    assert CALIBRATION not in [need["key"] for need in plan["needs"]]
    assert CALIBRATION not in [charge["need"] for charge in plan["charges"]]

    data = await _ok(hass, "skip_need", {"need": CALIBRATION, "undo": True})
    assert data == {"car": "Tessi", "need": CALIBRATION, "label": None, "skipped": False}
    plan = await _ok(hass, "get_plan", {})
    assert plan["skipped"] == []
    assert plan["needs"][0] == {
        "key": CALIBRATION,
        "reason": "calibration",
        "label": "Weekly calibration charge",
        "ready_by": "2026-12-02T07:00:00+00:00",
        "level": 100.0,
    }


async def test_skipping_a_need_by_tool(hass: HomeAssistant, tessi: MockConfigEntry) -> None:
    data = await _ok(hass, "skip_need", {"need": CALIBRATION})

    assert data == {"car": "Tessi", "need": CALIBRATION, "label": "Weekly calibration charge", "skipped": True}


async def test_skipping_in_active_mode_drives_the_new_plan(
    hass: HomeAssistant, london: None, tesla: Tesla, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _entry(hass, config_entry, mode="active")
    driven: list[str] = []

    async def drive(_hass: HomeAssistant, car: service.Car) -> None:
        driven.append(car.name)

    monkeypatch.setattr(service, "drive", drive)

    await _ok(hass, "skip_need", {"need": CALIBRATION})
    await hass.async_block_till_done()

    assert driven == ["Tessi"]


@pytest.mark.parametrize(
    ("name", "args", "error"),
    [
        ("skip_need", {"need": "departure-1999-01-01"}, "unknown_need"),
        ("skip_need", {"need": CALIBRATION, "undo": True}, "not_skipped"),
        ("snooze_notice", {"notice": "plug-nothing"}, "unknown_notice"),
        ("set_notify", {"service": "notify.pager"}, "unknown_notify"),
    ],
)
async def test_unknown_needs_notices_and_services_are_refused(
    hass: HomeAssistant, tessi: MockConfigEntry, name: str, args: dict[str, Any], error: str
) -> None:
    failed, data = await _call(hass, name, {"car": "Tessi", **args})

    assert failed
    assert data["error"] == error


async def test_snooze_by_tool(hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry) -> None:
    await _at(hass, freezer, REMIND_AT)

    data = await _ok(hass, "snooze_notice", {"notice": f"plug-{CALIBRATION}"})

    assert data == {"car": "Tessi", "notice": f"plug-{CALIBRATION}", "again_at": "2026-12-02T00:30:00+00:00"}


async def test_set_notify_chooses_and_stops_the_service(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry, phone: list[ServiceCall]
) -> None:
    assert await _ok(hass, "set_notify", {}) == {"car": "Tessi", "notify": None}
    status = await _ok(hass, "get_status", {})
    assert status["cars"][0]["notify"] is None
    await _at(hass, freezer, REMIND_AT)
    assert phone == []

    assert await _ok(hass, "set_notify", {"service": "mobile_app_pixel"}) == {"car": "Tessi", "notify": PHONE}
    await _at(hass, freezer, REMIND_AT + 5)
    assert len(phone) == 1


async def test_sent_notices_are_kept_across_a_restart(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry, phone: list[ServiceCall]
) -> None:
    await _at(hass, freezer, REMIND_AT)
    await _press(hass, tessi, Button.NOT_DRIVING, "departure-nothing")

    assert await hass.config_entries.async_reload(tessi.entry_id)
    await _at(hass, freezer, REMIND_AT + 5)

    assert len(phone) == 1


@pytest.mark.usefixtures("london", "tesla")
async def test_a_notice_that_fails_to_send_is_logged(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def offline(_call: ServiceCall) -> None:
        raise HomeAssistantError("Phone is offline")

    hass.services.async_register("notify", "mobile_app_pixel", offline)
    await _entry(hass, config_entry, **{CONF_NOTIFY: PHONE})

    with caplog.at_level(logging.WARNING):
        await _at(hass, freezer, REMIND_AT)

    assert f"Tessi could not send plug-{CALIBRATION}: Phone is offline" in caplog.text


async def test_buttons_for_another_car_or_integration_do_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry, phone: list[ServiceCall]
) -> None:
    hass.bus.async_fire(NOTIFICATION_ACTION, {"action": "SOMETHING_ELSE"})
    service.press(hass, Action(entry_id="gone", button=Button.SNOOZE, key=f"plug-{CALIBRATION}"))
    await _press(hass, tessi, Button.SNOOZE, "plug-nothing")

    await _at(hass, freezer, REMIND_AT)

    assert len(phone) == 1


async def test_no_level_means_no_reminder(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, tessi: MockConfigEntry, phone: list[ServiceCall]
) -> None:
    hass.states.async_set(LEVEL, "unavailable")

    await _at(hass, freezer, REMIND_AT)

    assert phone == []


async def test_the_owner_hears_once_when_the_car_is_ready_for_active_mode(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    tessi: MockConfigEntry,
    phone: list[ServiceCall],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "WINDOW_DAYS", 0)

    await _at(hass, freezer, 5)
    await _at(hass, freezer, 10)

    assert _titles(phone) == ["Tessi is ready for Active mode"]
    assert phone[0].data["message"] == "0 days learned. Its plans would have kept you ready on 1 of 1 days."
    assert "data" not in phone[0].data


async def test_a_plain_car_tag_with_two_cars_is_flagged(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    tessi: MockConfigEntry,
    config_entry: MockConfigEntry,
    phone: list[ServiceCall],
) -> None:
    calendars = Calendars(hass)
    calendars.events = [{"start": "2026-12-14T18:00:00+00:00", "summary": "Football #car"}]
    await _entry(hass, config_entry, name="Zoe", **{CONF_NOTIFY: PHONE})
    await _ok(hass, "set_calendars", {"calendars": ["calendar.family"]})
    await _call(hass, "set_calendars", {"car": "Zoe", "calendars": ["calendar.family"]})

    await _at(hass, freezer, 5)

    # Zoe tells the same phone, so the tag is flagged once. She shares Tessi's charger too, so that notice goes as well.
    ambiguous = [call.data["message"] for call in phone if call.data["title"] == "Calendar tag is ambiguous"]
    assert ambiguous == ['"Football #car" Mon 18:00: 2 cars are set up. Use #tessi or #zoe. Ignored until then.']


async def test_two_cars_on_one_charger_are_flagged_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    tessi: MockConfigEntry,
    config_entry: MockConfigEntry,
    phone: list[ServiceCall],
) -> None:
    # Zoe shares Tessi's entities, so her plan charges at the same time on the same charger.
    zoe = await _entry(hass, config_entry, name="Zoe", **{CONF_NOTIFY: PHONE})
    hass.states.async_set(PLUGGED_IN, "on")

    await _at(hass, freezer, 5)

    first, second = sorted([tessi, zoe], key=lambda entry: entry.entry_id)
    assert _titles(phone) == [f"{first.title} and {second.title} both need the charger"]


async def test_a_car_without_a_plan_or_a_charge_does_not_conflict(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    tessi: MockConfigEntry,
    config_entry: MockConfigEntry,
    phone: list[ServiceCall],
) -> None:
    zoe_level = "sensor.zoe_battery"
    zoe = await _entry(hass, config_entry, name="Zoe")
    entities = {**zoe.data[CONF_ENTITIES], Role.LEVEL.value: zoe_level}
    hass.config_entries.async_update_entry(zoe, data={**zoe.data, CONF_ENTITIES: entities})
    await hass.async_block_till_done()
    hass.states.async_set(PLUGGED_IN, "on")

    await _at(hass, freezer, 5)

    assert phone == []
    # Full, Zoe plans no charge at all.
    hass.states.async_set(zoe_level, "100")
    await _at(hass, freezer, 10)

    assert phone == []
