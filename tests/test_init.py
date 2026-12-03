import json
from pathlib import Path

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, ATTR_OPTION
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from PIL import Image
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chargekeeper.const import CONF_CHEMISTRY, CONF_CHEMISTRY_SOURCE, VERSION

CHEMISTRY = "select.tessi_battery_chemistry"


async def test_a_car_loads_and_unloads(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    assert loaded_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)

    assert hass.config_entries.async_get_known_entry(loaded_entry.entry_id).state is ConfigEntryState.NOT_LOADED


async def test_removing_a_car_removes_its_entities(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    assert er.async_get(hass).async_get(CHEMISTRY) is not None

    await hass.config_entries.async_remove(loaded_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(loaded_entry.entry_id) is None
    assert er.async_get(hass).async_get(CHEMISTRY) is None


async def test_the_chemistry_select_overrides_the_vin(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    state = hass.states.get(CHEMISTRY)
    assert state is not None
    assert state.state == "lfp"

    await hass.services.async_call(
        "select", "select_option", {ATTR_ENTITY_ID: CHEMISTRY, ATTR_OPTION: "nmc_nca"}, blocking=True
    )

    state = hass.states.get(CHEMISTRY)
    assert state is not None
    assert state.state == "nmc_nca"
    assert loaded_entry.data[CONF_CHEMISTRY] == "nmc_nca"
    assert loaded_entry.data[CONF_CHEMISTRY_SOURCE] == "owner"


def test_the_user_agent_names_the_released_version() -> None:
    manifest = Path(__file__).parent.parent / "custom_components" / "chargekeeper" / "manifest.json"

    assert json.loads(manifest.read_text())["version"] == VERSION


def test_brand_icons_have_the_expected_sizes() -> None:
    brand = Path(__file__).parent.parent / "custom_components" / "chargekeeper" / "brand"

    for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
        with Image.open(brand / name) as image:
            assert image.size == (size, size)
            assert image.mode == "RGBA"
