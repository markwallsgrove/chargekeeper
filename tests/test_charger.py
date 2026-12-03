from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chargekeeper.const import CONF_ENTITIES, Role

from .conftest import CHARGER_SWITCH, CURRENT_CONTROL, TESSI_ENTITIES, WALL_ENERGY
from .test_llm import _call

GRID_EXPORT = "sensor.roof_grid_power"


def _suggested(result: Any) -> dict[str, str | None]:
    return {str(key): (key.description or {}).get("suggested_value") for key in result["data_schema"].schema}


async def _reloaded(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return dict(entry.data[CONF_ENTITIES])


@pytest.mark.usefixtures("zaptec")
async def test_reconfigure_maps_a_charger_set_up_after_the_car(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    result = await loaded_entry.start_reconfigure_flow(hass)

    assert result["step_id"] == "reconfigure"
    assert _suggested(result) == {
        Role.WALL_ENERGY.value: WALL_ENERGY,
        Role.CURRENT_CONTROL.value: CURRENT_CONTROL,
        Role.CHARGER_SWITCH.value: CHARGER_SWITCH,
        Role.GRID_EXPORT.value: None,
    }

    picked = {Role.WALL_ENERGY.value: WALL_ENERGY, Role.CURRENT_CONTROL.value: CURRENT_CONTROL}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], picked)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert (
        await _reloaded(hass, loaded_entry)
        == {role.value: entity_id for role, entity_id in TESSI_ENTITIES.items()} | picked
    )


@pytest.mark.usefixtures("zaptec")
async def test_reconfigure_refuses_one_entity_for_two_roles(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    hass.states.async_set(GRID_EXPORT, "0")
    result = await loaded_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {Role.WALL_ENERGY.value: GRID_EXPORT, Role.GRID_EXPORT.value: GRID_EXPORT}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "entity_reused"}
    assert loaded_entry.data[CONF_ENTITIES][Role.WALL_ENERGY.value] == WALL_ENERGY


@pytest.mark.usefixtures("zaptec")
async def test_the_tool_keeps_the_roles_left_out_and_unmaps_null(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    error, data = await _call(hass, "set_charger", {"car": "Tessi", "current_control": CURRENT_CONTROL})

    assert not error, data
    assert data == {
        "car": "Tessi",
        "wall_energy": WALL_ENERGY,
        "current_control": CURRENT_CONTROL,
        # Mapped when the entry migrated, and kept.
        "charger_switch": CHARGER_SWITCH,
        "grid_export": None,
    }
    assert (await _reloaded(hass, loaded_entry))[Role.CURRENT_CONTROL.value] == CURRENT_CONTROL

    error, data = await _call(hass, "set_charger", {"car": "Tessi", "wall_energy": None})

    assert not error, data
    assert data["wall_energy"] is None
    assert Role.WALL_ENERGY.value not in await _reloaded(hass, loaded_entry)


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"current_control": "switch.zaptec_go_charging"}, "unknown_entity"),
        ({"current_control": "number.missing"}, "unknown_entity"),
        ({"charger_switch": TESSI_ENTITIES[Role.CHARGE_SWITCH]}, "entity_reused"),
    ],
)
@pytest.mark.usefixtures("zaptec")
async def test_the_tool_refuses_an_unknown_or_reused_entity(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, args: dict[str, Any], code: str
) -> None:
    error, data = await _call(hass, "set_charger", {"car": "Tessi", **args})

    assert error
    assert data["error"] == code
    assert Role.CURRENT_CONTROL.value not in loaded_entry.data[CONF_ENTITIES]
