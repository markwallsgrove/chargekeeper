from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chargekeeper.const import CONF_TARIFF

from .test_llm import _call

LONDON = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 1, 20, tzinfo=LONDON)
RATES = "event.octopus_energy_electricity_21e0000000_1000000000000_current_day_rates"


@pytest.fixture
async def london(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)


async def _prices(hass: HomeAssistant) -> list[dict[str, Any]]:
    error, data = await _call(hass, "get_prices", {"car": "Tessi"})
    assert not error
    prices: list[dict[str, Any]] = data["prices"]
    return prices


async def test_octopus_go_prices_the_next_day(hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry) -> None:
    error, data = await _call(
        hass, "set_tariff", {"car": "#tessi", "preset": "octopus_go", "price": "0.25", "off_peak_price": 0.07}
    )

    assert not error
    assert data["tariff"] == {
        "preset": "octopus_go",
        "price": 0.25,
        "windows": [{"start": "00:30", "end": "05:30", "price": 0.07}],
        "price_entities": [],
        "export_price": 0.0,
    }
    assert data["prices"] == [
        {"start": "2026-12-01T20:00:00+00:00", "end": "2026-12-02T00:30:00+00:00", "price": 0.25},
        {"start": "2026-12-02T00:30:00+00:00", "end": "2026-12-02T05:30:00+00:00", "price": 0.07},
        {"start": "2026-12-02T05:30:00+00:00", "end": "2026-12-02T20:00:00+00:00", "price": 0.25},
    ]
    assert loaded_entry.data[CONF_TARIFF]["preset"] == "octopus_go"
    error, status = await _call(hass, "get_status", {"car": "Tessi"})
    assert status["cars"][0]["tariff"] == data["tariff"]


async def test_a_custom_tariff(hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry) -> None:
    error, _ = await _call(
        hass,
        "set_tariff",
        {
            "car": "Tessi",
            "preset": "custom",
            "price": 0.3,
            "windows": [{"start": "02:00", "end": "04:00", "price": 0.1}],
            "export_price": 0.15,
        },
    )

    assert not error
    assert [slot["price"] for slot in await _prices(hass)] == [0.3, 0.1, 0.3]


async def test_octopus_rate_events_give_a_forecast(
    hass: HomeAssistant, london: None, loaded_entry: MockConfigEntry
) -> None:
    rates = [
        {
            "start": NOW + timedelta(minutes=30 * half),
            "end": NOW + timedelta(minutes=30 * (half + 1)),
            "value_inc_vat": 0.2,
        }
        for half in range(4)
    ]
    hass.states.async_set(RATES, "2026-12-01T00:00:00+00:00", {"rates": rates, "tariff_code": "E-1R-AGILE"})
    hass.states.async_set("sensor.driveway_glow_statistics_electricity_unit_rate", "0.256")
    hass.states.async_set("sensor.broken_price", "unavailable")

    error, _ = await _call(
        hass,
        "set_tariff",
        {
            "car": "Tessi",
            "preset": "price_entities",
            "price": 0.3,
            "price_entities": [RATES, "sensor.driveway_glow_statistics_electricity_unit_rate", "sensor.broken_price"],
        },
    )

    assert not error
    # The forecast covers two hours; the unit rate sensor's price holds after it.
    assert [(slot["end"], slot["price"]) for slot in await _prices(hass)] == [
        ("2026-12-01T22:00:00+00:00", 0.2),
        ("2026-12-02T20:00:00+00:00", 0.256),
    ]

    hass.states.async_remove("sensor.driveway_glow_statistics_electricity_unit_rate")
    hass.states.async_remove(RATES)
    assert [slot["price"] for slot in await _prices(hass)] == [0.3]


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (
            {"preset": "octopus_go", "price": 0.25},
            {"error": "bad_tariff", "message": "octopus_go needs the off-peak price."},
        ),
        (
            {"preset": "price_entities", "price": 0.25, "price_entities": ["sensor.nothing"]},
            {"error": "unknown_entity", "message": "Home Assistant has no entity sensor.nothing."},
        ),
    ],
)
async def test_a_tariff_that_cannot_be_set(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, arguments: dict[str, Any], expected: dict[str, str]
) -> None:
    error, data = await _call(hass, "set_tariff", {"car": "Tessi"} | arguments)

    assert error
    assert data == expected
    assert CONF_TARIFF not in loaded_entry.data


async def test_no_prices_before_a_tariff(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    error, data = await _call(hass, "get_prices", {"car": "Tessi"})

    assert error
    assert data["error"] == "no_tariff"
