"""Chargekeeper: learn how a car is used and plan its charging for battery health."""

from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.llm import async_register_api
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from . import notify, panel, service
from .chemistry import parse_vin
from .const import CONF_ENTITIES, DOMAIN, Mode, Role
from .decision_log import DecisionLog
from .llm_api import ChargekeeperAPI
from .mapping import tesla_entities, zaptec_entities
from .recorder import STORAGE_VERSION, STORES, Recorder, store_key
from .service import Car

# Calendar events change without a state change, so they are read again this often.
CALENDAR_REFRESH = timedelta(minutes=15)
# The solar forecast changes without a state change, so it is read again this often.
SUN_REFRESH = timedelta(minutes=15)
# Active mode checks the plan this often, so a charge starts and stops within minutes of its time.
FOLLOW_PLAN = timedelta(minutes=5)
# The Companion app fires this when the Owner presses a button on a notification.
NOTIFICATION_ACTION = "mobile_app_notification_action"
# Active mode acts again when these change: the car coming online can take the commands that waited.
CONTROL_ROLES = (Role.ONLINE, Role.CHARGER_SWITCH, Role.CHARGE_SWITCH, Role.CHARGE_LIMIT, Role.CURRENT_CONTROL)

PLATFORMS: list[Platform] = [Platform.SELECT, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type ChargekeeperConfigEntry = ConfigEntry[Recorder]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register one LLM API and the dashboard panel for every car."""
    async_register_api(hass, ChargekeeperAPI(hass))
    await panel.async_register(hass)

    @callback
    def pressed(event: Event[dict[str, Any]]) -> None:
        if (action := notify.parse_action(str(event.data.get("action", "")))) is not None:
            service.press(hass, action)

    hass.bus.async_listen(NOTIFICATION_ACTION, pressed)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ChargekeeperConfigEntry) -> bool:
    """Set up one car and start recording its charge sessions."""
    recorder = Recorder(hass, entry.entry_id, Car.from_entry(entry).entities)
    await recorder.async_start()
    entry.runtime_data = recorder

    @callback
    def follow_plan(*_args: object) -> None:
        service.sample_surplus(hass, Car.from_entry(entry))
        service.score_decisions(hass, Car.from_entry(entry))
        if Car.from_entry(entry).mode is Mode.ACTIVE:
            entry.async_create_background_task(hass, service.drive(hass, Car.from_entry(entry)), "chargekeeper active")
        # Notices go in both modes: a car must be plugged in before either can charge it.
        entry.async_create_background_task(
            hass, service.send_notices(hass, Car.from_entry(entry)), "chargekeeper notify"
        )

    @callback
    def replan() -> None:
        # Passive mode plans again with each change and records the shadow plan. Active mode also acts on it.
        car = Car.from_entry(entry)
        if car.mode is Mode.PASSIVE:
            service.record_shadow_plan(hass, car)
        follow_plan()

    entities = Car.from_entry(entry).entities
    entry.async_on_unload(recorder.add_listener(replan))
    entry.async_on_unload(
        async_track_state_change_event(
            hass, [entities[role] for role in CONTROL_ROLES if role in entities], follow_plan
        )
    )
    entry.async_on_unload(async_track_time_interval(hass, follow_plan, FOLLOW_PLAN))

    @callback
    def refresh_calendars(_now: datetime | None = None) -> None:
        entry.async_create_background_task(
            hass, recorder.async_refresh_calendars(Car.from_entry(entry).calendars), "chargekeeper calendars"
        )

    refresh_calendars()
    entry.async_on_unload(async_track_time_interval(hass, refresh_calendars, CALENDAR_REFRESH))

    @callback
    def refresh_sun(_now: datetime | None = None) -> None:
        car = Car.from_entry(entry)
        entry.async_create_background_task(
            hass, recorder.async_refresh_sun(car.forecast, car.weather), "chargekeeper sun"
        )

    refresh_sun()
    entry.async_on_unload(async_track_time_interval(hass, refresh_sun, SUN_REFRESH))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ChargekeeperConfigEntry) -> bool:
    """Unload one car and save its history."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ChargekeeperConfigEntry) -> None:
    """Forget the car's history and use with the car."""
    for name in STORES:
        await Store[dict[str, Any]](hass, STORAGE_VERSION, store_key(entry.entry_id, name)).async_remove()
    log = DecisionLog(hass, entry.entry_id)
    await log.async_start(dt_util.now())
    await log.async_remove()


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Bring an older car's entry up to date. Home Assistant refuses a newer entry before it calls this."""
    # 1.2 records charge sessions: map a Tesla's charging state, energy added and fast charger type.
    # 1.3 has Active mode: map a Tesla's online state, and the Zaptec charger's switch when its meter is mapped.
    vin = parse_vin(entry.unique_id or "")
    found = {} if vin is None else {role.value: entity_id for role, entity_id in tesla_entities(hass, vin).items()}
    charger = zaptec_entities(hass)
    if Role.CHARGER_SWITCH in charger and charger.get(Role.WALL_ENERGY) in entry.data[CONF_ENTITIES].values():
        found[Role.CHARGER_SWITCH.value] = charger[Role.CHARGER_SWITCH]
    entities = found | entry.data[CONF_ENTITIES]
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_ENTITIES: entities}, minor_version=3)
    return True
