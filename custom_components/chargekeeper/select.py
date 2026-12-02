"""The chemistry select, so the Owner can override what the VIN showed."""

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import service
from .chemistry import Chemistry
from .const import DOMAIN
from .service import Car


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the car's chemistry select."""
    async_add_entities([ChemistrySelect(entry)])


class ChemistrySelect(SelectEntity):
    """The car's battery chemistry."""

    _attr_has_entity_name = True
    _attr_translation_key = "chemistry"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: ConfigEntry) -> None:
        """Belong to the car's device."""
        self._entry = entry
        self._attr_options = [chemistry.value for chemistry in Chemistry]
        self._attr_unique_id = f"{entry.entry_id}-chemistry"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name=entry.title)

    async def async_added_to_hass(self) -> None:
        """Show changes made anywhere, such as by an LLM tool."""
        self.async_on_remove(self._entry.add_update_listener(self._async_entry_updated))

    async def _async_entry_updated(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.async_write_ha_state()

    @property
    def current_option(self) -> str:
        """The chemistry the entry holds now."""
        return Car.from_entry(self._entry).chemistry.value

    async def async_select_option(self, option: str) -> None:
        """Override the chemistry."""
        service.set_chemistry(self.hass, Car.from_entry(self._entry), Chemistry(option))
