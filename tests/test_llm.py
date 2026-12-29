from typing import Any

from homeassistant.components import llm as llm_component
from homeassistant.components.mcp_server.server import _format_tool
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er, llm
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chargekeeper.const import API_ID, DOMAIN, Role
from custom_components.chargekeeper.tools import PROMPT, SPECS

from .conftest import TESSI_ENTITIES, WALL_ENERGY

ODOMETER = TESSI_ENTITIES[Role.ODOMETER]


def _context() -> llm.LLMContext:
    return llm.LLMContext(
        platform="mcp_server", context=Context(), language="en", assistant="conversation", device_id=None
    )


async def _call(hass: HomeAssistant, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
    api = await llm.async_get_api(hass, API_ID, _context())
    tool = next(tool for tool in api.tools if tool.name == f"{DOMAIN}__{name}")
    result = await tool.async_call(hass, llm.ToolInput(tool_name=tool.name, tool_args=args), _context())
    assert isinstance(result, llm.ToolResult)
    return result.error, result.data


async def test_the_api_lists_every_tool_over_mcp(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    api = await llm.async_get_api(hass, API_ID, _context())

    assert sorted(tool.name for tool in api.tools) == sorted(f"{DOMAIN}__{spec.name}" for spec in SPECS)
    assert api.api_prompt == PROMPT
    for tool in api.tools:
        listed = _format_tool(tool, api.custom_serializer)
        assert listed.description
        assert listed.inputSchema["type"] == "object"


async def test_the_llm_integration_finds_no_tools_platform(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    # The llm integration loads any <integration>.llm module as a tools platform.
    platforms = await hass.data[llm_component.DATA_PLATFORMS].async_get_platforms()

    assert DOMAIN not in platforms


async def test_status_of_every_car(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    error, data = await _call(hass, "get_status", {})

    assert not error
    [tessi] = data["cars"]
    assert tessi["tag"] == "#tessi"
    assert tessi["chemistry"] == "lfp"
    assert tessi["chemistry_source"] == "vin"
    assert tessi["usable_capacity_kwh"] == 52.5
    assert tessi["entities"]["level"] == {"entity_id": TESSI_ENTITIES[Role.LEVEL], "state": "on", "enabled": True}
    assert tessi["entities"]["odometer"] == {"entity_id": ODOMETER, "state": None, "enabled": False}


async def test_status_of_one_car_by_tag(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    error, data = await _call(hass, "get_status", {"car": "#Tessi"})

    assert not error
    assert [car["name"] for car in data["cars"]] == ["Tessi"]


async def test_an_unknown_car_is_an_error(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    assert await _call(hass, "get_status", {"car": "Leaf"}) == (
        True,
        {"error": "unknown_car", "message": "No car is called Leaf."},
    )


async def test_bad_arguments_are_an_error(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    error, data = await _call(hass, "get_status", {"car": ""})

    assert error
    assert data["error"] == "invalid_input"


async def test_enable_a_mapped_entity(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    error, data = await _call(hass, "enable_entity", {"entity_id": ODOMETER})

    assert not error
    assert data["changed"] is True
    entry = er.async_get(hass).async_get(ODOMETER)
    assert entry is not None
    assert entry.disabled_by is None

    error, data = await _call(hass, "enable_entity", {"entity_id": ODOMETER})

    assert data["changed"] is False
    assert data["message"] == "It was already enabled."


async def test_only_mapped_entities_are_enabled(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    error, data = await _call(hass, "enable_entity", {"entity_id": "sensor.anything"})

    assert error
    assert data["error"] == "not_mapped"


async def test_a_mapped_entity_missing_from_the_registry(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    error, data = await _call(hass, "enable_entity", {"entity_id": WALL_ENERGY})

    assert error
    assert data["error"] == "unknown_entity"


async def test_set_chemistry(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    error, data = await _call(hass, "set_chemistry", {"car": "tessi", "chemistry": "nmc_nca"})

    assert not error
    assert data["chemistry"] == "nmc_nca"
    assert data["chemistry_source"] == "owner"
    await hass.async_block_till_done()
    state = hass.states.get("select.tessi_battery_chemistry")
    assert state is not None
    assert state.state == "nmc_nca"


async def test_an_entity_disabled_with_its_device_is_not_enabled(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    er.async_get(hass).async_update_entity(ODOMETER, disabled_by=er.RegistryEntryDisabler.DEVICE)

    error, data = await _call(hass, "enable_entity", {"entity_id": ODOMETER})

    assert error
    assert data["error"] == "disabled_by_parent"


async def test_setting_the_same_chemistry_keeps_the_vin_as_source(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    error, data = await _call(hass, "set_chemistry", {"car": "tessi", "chemistry": "lfp"})

    assert not error
    assert data["chemistry_source"] == "vin"
