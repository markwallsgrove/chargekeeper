"""The car's usable capacity and state of health, from its recent charge sessions."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .recorder import Recorder
from .service import Car
from .sessions import usable_capacity_kwh


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[Recorder], async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the car's health sensors."""
    async_add_entities([UsableCapacitySensor(entry), StateOfHealthSensor(entry)])


class HealthSensor(SensorEntity):
    """A sensor that changes when a charge session ends."""

    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, entry: ConfigEntry[Recorder], key: str) -> None:
        """Belong to the car's device."""
        self._entry = entry
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}-{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name=entry.title)

    async def async_added_to_hass(self) -> None:
        """Follow the recorder."""
        self.async_on_remove(self._entry.runtime_data.add_listener(self.async_write_ha_state))

    @property
    def _capacity_kwh(self) -> float | None:
        return usable_capacity_kwh(self._entry.runtime_data.history.sessions)


class UsableCapacitySensor(HealthSensor):
    """The median usable capacity recent sessions show."""

    _attr_device_class = SensorDeviceClass.ENERGY_STORAGE
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 1

    def __init__(self, entry: ConfigEntry[Recorder]) -> None:
        """The usable capacity sensor."""
        super().__init__(entry, "usable_capacity")

    @property
    def native_value(self) -> float | None:
        """Unknown until a session rises far enough to show it."""
        return self._capacity_kwh


class StateOfHealthSensor(HealthSensor):
    """Usable capacity now as a share of usable capacity when new."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_suggested_display_precision = 0

    def __init__(self, entry: ConfigEntry[Recorder]) -> None:
        """The state of health sensor."""
        super().__init__(entry, "state_of_health")

    @property
    def native_value(self) -> float | None:
        """Unknown until a session rises far enough to show it."""
        capacity = self._capacity_kwh
        if capacity is None:
            return None
        return capacity / Car.from_entry(self._entry).usable_capacity_kwh * 100
