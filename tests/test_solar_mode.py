import logging
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.helpers import entity_registry as er
from homeassistant.util.json import JsonValueType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chargekeeper.const import CONF_ENTITIES, CONF_SOLAR, Role
from custom_components.chargekeeper.mapping import TESLA_DOMAIN, ZAPTEC_DOMAIN

from .conftest import CHARGER_SWITCH, TESSI_VIN, Devices, Tesla
from .test_active_mode import _at, _entry
from .test_llm import _call
from .test_plan_tools import NOW, _plan

EXPORT = "sensor.roof_grid_power"
ZAPTEC_CURRENT = "number.home_available_current"
CAR_CURRENT = "number.driveway_tessi_charge_current"
PLATFORMS = "custom_components.chargekeeper.recorder.async_get_energy_platforms"


@pytest.fixture
async def london(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)


def _current(hass: HomeAssistant, entity_id: str, platform: str, amps: str = "16") -> None:
    domain, object_id = entity_id.split(".")
    er.async_get(hass).async_get_or_create(domain, platform, f"{TESSI_VIN}-{object_id}", suggested_object_id=object_id)
    hass.states.async_set(entity_id, amps, {"max": 32})


async def _solar(
    hass: HomeAssistant, config_entry: MockConfigEntry, *, mode: str, control: str, platform: str
) -> MockConfigEntry:
    """Tessi at 40% under a 60% band, the charger's switch mapped, exporting 3 kW: no charge is due at 20:00."""
    _current(hass, control, platform)
    hass.states.async_set(EXPORT, "3000")
    entities = {**config_entry.data[CONF_ENTITIES], Role.CURRENT_CONTROL.value: control}
    mapped = MockConfigEntry(
        domain=config_entry.domain,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        minor_version=config_entry.minor_version,
        data={**config_entry.data, CONF_ENTITIES: entities},
    )
    entry = await _entry(hass, mapped, charger=True, mode=mode)
    error, data = await _call(hass, "set_solar", {"car": "Tessi", "forecast": [], "grid_export": EXPORT})
    assert not error, data
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def zaptec_solar(
    hass: HomeAssistant, london: None, tesla: Tesla, config_entry: MockConfigEntry, devices: Devices
) -> MockConfigEntry:
    """Tessi in Active mode on the Zaptec charger, whose available current follows export."""
    return await _solar(hass, config_entry, mode="active", control=ZAPTEC_CURRENT, platform=ZAPTEC_DOMAIN)


@pytest.mark.usefixtures("zaptec_solar")
async def test_spare_solar_starts_the_charger_and_its_current_follows_export(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    devices.sent.clear()
    await _at(hass, freezer, 5)
    # 3 kW spare, but not yet for 10 minutes.
    assert devices.sent == []
    _, status = await _call(hass, "get_solar", {"car": "Tessi"})
    assert status["surplus_since"] == "2026-12-01T20:00:00+00:00"

    await _at(hass, freezer, 15)
    assert devices.sent == [("turn_on", CHARGER_SWITCH, None), ("set_value", ZAPTEC_CURRENT, 13)]
    error, status = await _call(hass, "get_solar", {"car": "Tessi"})
    assert not error
    assert status["grid_export"] == EXPORT
    assert status["export_w"] == 3000
    # Charging now, so no longer waiting to start.
    assert status["surplus_since"] is None

    # The car now draws 13 A and a cloud leaves 500 W of import: about 10.8 A is spare.
    hass.states.async_set(EXPORT, "-500")
    devices.sent.clear()
    await _at(hass, freezer, 25)
    # The current changed 10 minutes ago.
    assert devices.sent == []
    await _at(hass, freezer, 30)
    assert devices.sent == [("set_value", ZAPTEC_CURRENT, 10)]

    # The sun goes: below 6 A even with 300 W of import, for 10 minutes.
    hass.states.async_set(EXPORT, "-2500")
    devices.sent.clear()
    await _at(hass, freezer, 35)
    assert devices.sent == []
    await _at(hass, freezer, 45)
    assert devices.sent == [("turn_off", CHARGER_SWITCH, None)]
    assert (await _plan(hass))["commands_today"]["used"] == 1


@pytest.mark.usefixtures("zaptec_solar")
async def test_spare_solar_stops_at_the_band(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    hass.states.async_set("sensor.driveway_tessi_battery_level", "60")
    devices.sent.clear()
    await _at(hass, freezer, 5)
    await _at(hass, freezer, 15)

    assert devices.sent == []


@pytest.mark.parametrize("state", ["unavailable", "unknown"])
@pytest.mark.usefixtures("zaptec_solar")
async def test_an_unknown_export_follows_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices, state: str
) -> None:
    hass.states.async_set(EXPORT, state)
    devices.sent.clear()
    await _at(hass, freezer, 5)
    await _at(hass, freezer, 15)

    assert devices.sent == []
    _, status = await _call(hass, "get_solar", {"car": "Tessi"})
    assert status["export_w"] is None


@pytest.mark.usefixtures("london", "tesla")
async def test_the_cars_own_current_is_a_tesla_command(
    hass: HomeAssistant, config_entry: MockConfigEntry, devices: Devices, freezer: FrozenDateTimeFactory
) -> None:
    await _solar(hass, config_entry, mode="active", control=CAR_CURRENT, platform=TESLA_DOMAIN)
    devices.sent.clear()
    await _at(hass, freezer, 5)
    await _at(hass, freezer, 15)

    assert devices.sent == [("turn_on", CHARGER_SWITCH, None), ("set_value", CAR_CURRENT, 13)]
    # The limit at setup, then the current.
    assert (await _plan(hass))["commands_today"]["used"] == 2


@pytest.mark.usefixtures("london", "tesla")
async def test_passive_mode_learns_the_surplus_and_never_writes(
    hass: HomeAssistant, config_entry: MockConfigEntry, devices: Devices, freezer: FrozenDateTimeFactory
) -> None:
    await _solar(hass, config_entry, mode="passive", control=ZAPTEC_CURRENT, platform=ZAPTEC_DOMAIN)
    await _at(hass, freezer, 5)
    await _at(hass, freezer, 65)

    assert devices.sent == []
    _, status = await _call(hass, "get_solar", {"car": "Tessi"})
    assert status["learned_hours"] == 2
    assert status["on"] is True


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"forecast": ["missing"]}, "unknown_forecast"),
        ({"forecast": [], "weather": "sensor.home"}, "unknown_entity"),
        ({"forecast": [], "weather": "weather.missing"}, "unknown_entity"),
        ({"forecast": [], "grid_export": "switch.export"}, "unknown_entity"),
        ({"forecast": [], "grid_export": "sensor.missing"}, "unknown_entity"),
    ],
)
async def test_an_unknown_source_is_refused(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, args: dict[str, Any], code: str
) -> None:
    error, data = await _call(hass, "set_solar", {"car": "Tessi", **args})

    assert error
    assert data["error"] == code


def _faces(hass: HomeAssistant, domain: str = "forecast_solar") -> list[MockConfigEntry]:
    faces = []
    for title in ("SSE", "WSW"):
        face = MockConfigEntry(domain=domain, title=title)
        face.add_to_hass(hass)
        faces.append(face)
    return faces


async def test_production_forecasts_from_each_face_add_up(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    sse, wsw = _faces(hass)
    wh = {sse.entry_id: {"2026-12-02T11:00:00+00:00": 1400.0}, wsw.entry_id: {"2026-12-02T11:00:00+00:00": 600.0}}

    async def forecast(_hass: HomeAssistant, entry_id: str) -> dict[str, Any] | None:
        return {"wh_hours": wh[entry_id]}

    with patch(PLATFORMS, return_value={"forecast_solar": forecast}):
        error, _ = await _call(hass, "set_solar", {"car": "Tessi", "forecast": [sse.entry_id, wsw.entry_id]})
        await hass.async_block_till_done()

    assert not error
    _, status = await _call(hass, "get_solar", {"car": "Tessi"})
    assert status["forecast"] == [
        {"entry_id": sse.entry_id, "title": "SSE"},
        {"entry_id": wsw.entry_id, "title": "WSW"},
    ]
    assert status["sun"] == [{"start": "2026-12-02T11:00:00+00:00", "kwh": 1.6}]
    assert loaded_entry.data[CONF_SOLAR] == {"forecast": [sse.entry_id, wsw.entry_id], "weather": None}


@pytest.mark.parametrize("found", [None, {}])
async def test_a_missing_production_forecast_keeps_the_last_one(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture, found: Any
) -> None:
    sse, _ = _faces(hass)

    async def forecast(_hass: HomeAssistant, _entry_id: str) -> dict[str, Any] | None:
        return {"wh_hours": {"2026-12-02T11:00:00+00:00": 1400.0}}

    async def gone(_hass: HomeAssistant, _entry_id: str) -> dict[str, Any] | None:
        return None

    platforms: dict[str, Any] = {"forecast_solar": forecast}
    with patch(PLATFORMS, return_value=platforms) as read:
        await _call(hass, "set_solar", {"car": "Tessi", "forecast": [sse.entry_id]})
        await hass.async_block_till_done()
        # Forecast.Solar unloads, or has no forecast yet.
        platforms.clear()
        platforms.update({} if found == {} else {"forecast_solar": gone})
        with caplog.at_level(logging.WARNING):
            await _call(hass, "set_solar", {"car": "Tessi", "forecast": [sse.entry_id]})
            await hass.async_block_till_done()

    # Read once, as each read adds a listener.
    read.assert_called_once()

    _, status = await _call(hass, "get_solar", {"car": "Tessi"})
    assert status["sun"] == [{"start": "2026-12-02T11:00:00+00:00", "kwh": 1.0}]
    assert "Could not read the solar forecast" in caplog.text


async def test_a_removed_forecast_entry_shows_no_title(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    # A core integration, so Home Assistant can remove its entry.
    sse, _ = _faces(hass, "sun")
    with patch(PLATFORMS, return_value={}):
        await _call(hass, "set_solar", {"car": "Tessi", "forecast": [sse.entry_id]})
        await hass.async_block_till_done()
        await hass.config_entries.async_remove(sse.entry_id)
        await hass.async_block_till_done()

    _, status = await _call(hass, "get_solar", {"car": "Tessi"})
    assert status["forecast"] == [{"entry_id": sse.entry_id, "title": None}]


@pytest.mark.usefixtures("london", "tesla")
async def test_the_weather_scales_the_surplus_learned(
    hass: HomeAssistant, config_entry: MockConfigEntry, devices: Devices, freezer: FrozenDateTimeFactory
) -> None:
    await _solar(hass, config_entry, mode="passive", control=ZAPTEC_CURRENT, platform=ZAPTEC_DOMAIN)
    # At 20:00 the charger drew 16 A on top of 3 kW of export. From now on it is off, so all the surplus is export.
    hass.states.async_set(CHARGER_SWITCH, "off")
    hass.states.async_set("weather.home", "sunny")

    async def forecasts(call: ServiceCall) -> ServiceResponse:
        hours: list[JsonValueType] = [
            {"datetime": "2026-12-02T20:00:00+00:00", "cloud_coverage": 0},
            {"datetime": "2026-12-02T21:00:00+00:00", "cloud_coverage": 100},
            {"datetime": "2026-12-02T22:00:00+00:00"},
        ]
        return {call.data["entity_id"]: {"forecast": hours}}

    hass.services.async_register("weather", "get_forecasts", forecasts, supports_response=SupportsResponse.ONLY)
    await _at(hass, freezer, 5)
    hass.states.async_set(EXPORT, "2000")
    await _at(hass, freezer, 65)
    error, status = await _call(hass, "set_solar", {"car": "Tessi", "forecast": [], "weather": "weather.home"})
    await hass.async_block_till_done()

    assert not error
    _, status = await _call(hass, "get_solar", {"car": "Tessi"})
    assert status["weather"] == "weather.home"
    assert status["sun"] == [
        {"start": "2026-12-02T20:00:00+00:00", "kwh": 6.68},
        {"start": "2026-12-02T21:00:00+00:00", "kwh": 0.5},
    ]

    await _call(hass, "set_solar", {"car": "Tessi", "forecast": []})
    await hass.async_block_till_done()
    _, status = await _call(hass, "get_solar", {"car": "Tessi"})
    assert status["sun"] == []
