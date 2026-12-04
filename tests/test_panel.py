from datetime import datetime, timedelta
from http import HTTPStatus
import json
import os
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.frontend import DATA_PANELS
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator, WebSocketGenerator

from custom_components.chargekeeper.const import DOMAIN, VERSION, Role
from custom_components.chargekeeper.decision_log import DecisionLog
from custom_components.chargekeeper.decisions import Draft, Kind, Watched, score
from custom_components.chargekeeper.sessions import ChargeSession, History

from .conftest import TESSI_ENTITIES
from .test_llm import _call

LONDON = ZoneInfo("Europe/London")
# Tuesday 1 December 2026, 20:00.
NOW = datetime(2026, 12, 1, 20, tzinfo=LONDON)
# What each board reads, as the tools return it. The panel's tests render it, so it must match the tools.
FIXTURE = Path(__file__).parent / "fixtures" / "panel.json"
READS = {
    "status": "get_status",
    "plan": "get_plan",
    "explain": "explain_plan",
    "usage": "get_usage",
    "health": "get_health",
    "sessions": "list_sessions",
    "solar": "get_solar",
    "needs": "list_needs",
    "decisions": "list_decisions",
    "review": "review_decisions",
}


def _session(
    ended: datetime, hours: float, levels: tuple[float, float], kwh: float, wall: float | None
) -> ChargeSession:
    return ChargeSession(
        started_at=ended - timedelta(hours=hours),
        ended_at=ended,
        level_before=levels[0],
        level_after=levels[1],
        energy_added_kwh=kwh,
        location="home" if wall is not None else "Supercharger",
        charger_type=None if wall is not None else "Tesla",
        wall_before_kwh=None if wall is None else 1000.0,
        wall_after_kwh=None if wall is None else 1000.0 + wall,
    )


async def test_the_panel_is_in_the_sidebar_for_admins(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    panel = hass.data[DATA_PANELS][DOMAIN]

    assert panel.sidebar_title == "Chargekeeper"
    assert panel.require_admin
    assert panel.config is not None
    assert panel.config["_panel_custom"]["name"] == "chargekeeper-panel"
    assert panel.config["_panel_custom"]["module_url"] == f"/chargekeeper_static/chargekeeper-panel.js?v={VERSION}"


async def test_the_panel_script_is_served(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, hass_client: ClientSessionGenerator
) -> None:
    client = await hass_client()

    response = await client.get(f"/chargekeeper_static/chargekeeper-panel.js?v={VERSION}")

    assert response.status == HTTPStatus.OK
    assert "customElements.define" in await response.text()


async def test_a_tool_runs_over_the_websocket(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, hass_ws_client: WebSocketGenerator
) -> None:
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "chargekeeper/tool", "tool": "get_health", "args": {"car": "#tessi"}})
    reply = await client.receive_json()

    assert reply["success"], reply
    assert reply["result"]["car"] == "Tessi"
    assert reply["result"]["new_capacity_kwh"] == 52.5


async def test_a_change_over_the_websocket_is_the_tools_change(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, hass_ws_client: WebSocketGenerator
) -> None:
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "chargekeeper/tool", "tool": "set_settings", "args": {"car": "Tessi", "reserve_floor": 25}}
    )
    reply = await client.receive_json()

    assert reply["success"], reply
    error, data = await _call(hass, "get_status", {"car": "Tessi"})
    assert not error
    assert data["cars"][0]["settings"]["reserve_floor"] == 25


async def test_bad_arguments_are_refused_as_over_mcp(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, hass_ws_client: WebSocketGenerator
) -> None:
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "chargekeeper/tool", "tool": "set_settings", "args": {"car": "Tessi", "band_low": 120}}
    )
    reply = await client.receive_json()

    assert not reply["success"]
    assert reply["error"]["code"] == "invalid_input"


async def test_a_service_error_keeps_its_key(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, hass_ws_client: WebSocketGenerator
) -> None:
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "chargekeeper/tool", "tool": "get_prices", "args": {"car": "Tessi"}})
    reply = await client.receive_json()

    assert not reply["success"]
    assert reply["error"] == {"code": "no_tariff", "message": "Tessi has no tariff yet. Set one with set_tariff."}


async def test_an_unknown_tool_is_refused(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, hass_ws_client: WebSocketGenerator
) -> None:
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "chargekeeper/tool", "tool": "wake_car", "args": {}})
    reply = await client.receive_json()

    assert not reply["success"]
    assert reply["error"]["code"] == "invalid_format"


async def test_only_admins_call_tools(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json_auto_id({"type": "chargekeeper/tool", "tool": "get_status"})
    reply = await client.receive_json()

    assert not reply["success"]
    assert reply["error"]["code"] == "unauthorized"


async def test_the_panel_fixture_is_what_the_tools_return(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, loaded_entry: MockConfigEntry
) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)
    hass.states.async_set(TESSI_ENTITIES[Role.LEVEL], "64")
    hass.states.async_set(TESSI_ENTITIES[Role.CHARGE_LIMIT], "80")
    loaded_entry.runtime_data.history = History(
        values={},
        started=None,
        sessions=(
            _session(datetime(2026, 11, 25, 19, 13, tzinfo=LONDON), 2, (53, 80), 13.32, 15.12),
            _session(datetime(2026, 11, 28, 14, 31, tzinfo=LONDON), 0.45, (31, 72), 20.8, None),
            _session(datetime(2026, 12, 1, 19, 22, tzinfo=LONDON), 1.2, (64, 80), 8.14, 9.01),
        ),
    )
    # Startup logs at the real time: start from an empty log, with a departure missed after a held back charge.
    log = loaded_entry.runtime_data.decisions = DecisionLog(hass, loaded_entry.entry_id)
    held = Draft(kind=Kind.HELD, summary="Held back: car offline", detail="Wanted charger on", data={})
    for minute in (0, 5, 45):
        log.add(held, datetime(2026, 12, 1, 2, minute, tzinfo=LONDON))
    started = Draft(kind=Kind.ACT, summary="Started charging at 31%", detail="Sent: charger on ✓", data={})
    log.add(started, datetime(2026, 12, 1, 2, 47, tzinfo=LONDON))
    departure = Watched(key="dep", label="Departure", ready_by=datetime(2026, 12, 1, 7, 30, tzinfo=LONDON), level=62)
    missed = datetime(2026, 12, 1, 7, 31, tzinfo=LONDON)
    log.add(score([departure], missed, 58, LONDON)[0][0], missed)
    for name, args in (
        ("set_tariff", {"preset": "flat", "price": 0.256}),
        ("add_need", {"at": "2026-12-05T09:00", "km": 172, "label": "Oxford - Gran's"}),
    ):
        error, data = await _call(hass, name, {"car": "Tessi"} | args)
        assert not error, data

    found: dict[str, Any] = {}
    for key, tool in READS.items():
        error, data = await _call(hass, tool, {} if tool == "get_status" else {"car": "Tessi"})
        assert not error, data
        found[key] = data
    # A need's id is random: fix it so the fixture stays the same.
    need = found["needs"]["needs"][0]["id"]
    found = json.loads(json.dumps(found).replace(need, "need-added"))

    if os.environ.get("UPDATE_FIXTURES"):
        FIXTURE.write_text(json.dumps(found, indent=2, ensure_ascii=False) + "\n")
    assert json.loads(FIXTURE.read_text()) == found, "Run UPDATE_FIXTURES=1 pytest tests/test_panel.py to update it."
