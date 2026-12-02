"""The car's selects: its mode, and its chemistry so the Owner can override what the VIN showed."""

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import service
from .chemistry import Chemistry
from .const import DOMAIN, Mode
from .service import Car


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the car's mode and chemistry selects."""
    async_add_entities([ModeSelect(entry), ChemistrySelect(entry)])


class EntrySelect(SelectEntity):
    """A select that shows a value the car's entry holds."""

    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry, key: str, options: list[str]) -> None:
        """Belong to the car's device."""
        self._entry = entry
        self._attr_translation_key = key
        self._attr_options = options
        self._attr_unique_id = f"{entry.entry_id}-{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name=entry.title)

    async def async_added_to_hass(self) -> None:
        """Show changes made anywhere, such as by an LLM tool."""
        self.async_on_remove(self._entry.add_update_listener(self._async_entry_updated))

    async def _async_entry_updated(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.async_write_ha_state()


class ModeSelect(EntrySelect):
    """Passive or Active. Choosing Active here is the Owner's confirmation."""

    def __init__(self, entry: ConfigEntry) -> None:
        """The mode select."""
        super().__init__(entry, "mode", [mode.value for mode in Mode])

    @property
    def current_option(self) -> str:
        """The mode the entry holds now."""
        return Car.from_entry(self._entry).mode.value

    async def async_select_option(self, option: str) -> None:
        """Switch mode."""
        service.set_mode(self.hass, Car.from_entry(self._entry), Mode(option), confirm=True)


class ChemistrySelect(EntrySelect):
    """The car's battery chemistry."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: ConfigEntry) -> None:
        """The chemistry select."""
        super().__init__(entry, "chemistry", [chemistry.value for chemistry in Chemistry])

    @property
    def current_option(self) -> str:
        """The chemistry the entry holds now."""
        return Car.from_entry(self._entry).chemistry.value

    async def async_select_option(self, option: str) -> None:
        """Override the chemistry."""
        service.set_chemistry(self.hass, Car.from_entry(self._entry), Chemistry(option))
