"""What Chargekeeper learns about the car: its health from charge sessions, and its use."""

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfEnergyDistance, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import service
from .active import COMMAND_BUDGET
from .const import DOMAIN
from .recorder import Recorder
from .service import Car
from .sessions import usable_capacity_kwh
from .usage import WEEKDAYS, Pattern, Profile


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[Recorder], async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the car's health and usage sensors."""
    async_add_entities(
        [
            UsableCapacitySensor(entry),
            StateOfHealthSensor(entry),
            DaysLearnedSensor(entry),
            DailyUseSensor(entry),
            EnergyPerDistanceSensor(entry),
            UsagePatternSensor(entry),
            NextDepartureSensor(entry),
            CommandsTodaySensor(entry),
        ]
    )


class RecorderSensor(SensorEntity):
    """A sensor that changes after each poll the recorder steps, and each hour."""

    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry[Recorder], key: str) -> None:
        """Belong to the car's device."""
        self._entry = entry
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}-{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name=entry.title)

    async def async_added_to_hass(self) -> None:
        """Follow the recorder."""
        self.async_on_remove(self._entry.runtime_data.add_listener(self.async_write_ha_state))


class HealthSensor(RecorderSensor):
    """A sensor from the car's charge sessions."""

    _attr_state_class = SensorStateClass.MEASUREMENT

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


class UsageSensor(RecorderSensor):
    """A sensor from the car's use in the last four complete weeks."""

    @property
    def _profile(self) -> Profile:
        return service.usage_profile(self.hass, Car.from_entry(self._entry))


class DaysLearnedSensor(UsageSensor):
    """How many of the last 28 days Chargekeeper has seen in full."""

    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, entry: ConfigEntry[Recorder]) -> None:
        """The days learned sensor."""
        super().__init__(entry, "days_learned")

    @property
    def native_value(self) -> int:
        """Zero on the first day."""
        return self._profile.days_learned


class DailyUseSensor(UsageSensor):
    """The level a p90 day uses: nine days in ten use less."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0

    def __init__(self, entry: ConfigEntry[Recorder]) -> None:
        """The p90 daily use sensor."""
        super().__init__(entry, "daily_use")

    @property
    def native_value(self) -> float | None:
        """Unknown until a day is complete."""
        return self._profile.daily_use_p90_percent

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The same use in kWh."""
        kwh = self._profile.daily_use_p90_kwh
        return {"energy_kwh": None if kwh is None else round(kwh, 1)}


class EnergyPerDistanceSensor(UsageSensor):
    """Energy the car uses per distance on trips, from the odometer."""

    _attr_device_class = SensorDeviceClass.ENERGY_DISTANCE
    _attr_native_unit_of_measurement = UnitOfEnergyDistance.KILO_WATT_HOUR_PER_100_KM
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, entry: ConfigEntry[Recorder]) -> None:
        """The energy per distance sensor."""
        super().__init__(entry, "energy_per_distance")

    @property
    def native_value(self) -> float | None:
        """Unknown until a trip with the odometer enabled ends."""
        kwh_per_km = self._profile.kwh_per_km
        return None if kwh_per_km is None else kwh_per_km * 100


class UsagePatternSensor(UsageSensor):
    """Whether the car leaves at regular times, like a commuter's, or irregularly."""

    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(self, entry: ConfigEntry[Recorder]) -> None:
        """The usage pattern sensor."""
        super().__init__(entry, "usage_pattern")
        self._attr_options = list(Pattern)

    @property
    def native_value(self) -> str:
        """Learning until 21 days are complete."""
        return self._profile.pattern.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The usual departure time of each weekday, or None when the car does not leave regularly then."""
        return {
            name: None if not weekday.regular or weekday.usual is None else weekday.usual.strftime("%H:%M")
            for name, weekday in zip(WEEKDAYS, self._profile.weekdays, strict=True)
        }


class NextDepartureSensor(UsageSensor):
    """When a commuter's car usually leaves next."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, entry: ConfigEntry[Recorder]) -> None:
        """The next departure sensor."""
        super().__init__(entry, "next_departure")

    @property
    def native_value(self) -> datetime | None:
        """Unknown unless the car is used like a commuter's."""
        return self._profile.next_departure


class CommandsTodaySensor(RecorderSensor):
    """The Tesla commands Active mode sent today. The count starts again each local day."""

    _attr_native_unit_of_measurement = "commands"

    def __init__(self, entry: ConfigEntry[Recorder]) -> None:
        """The commands sensor."""
        super().__init__(entry, "commands_today")
        self._attr_extra_state_attributes = {"budget": COMMAND_BUDGET}

    async def async_added_to_hass(self) -> None:
        """Follow the recorder, and each round of commands."""
        await super().async_added_to_hass()
        self.async_on_remove(self._entry.runtime_data.add_command_listener(self.async_write_ha_state))

    @property
    def native_value(self) -> int:
        """Commands sent today."""
        return self._entry.runtime_data.budget.used(dt_util.now().date())
