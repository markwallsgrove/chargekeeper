from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from hypothesis import given, strategies as st
import pytest

from custom_components.chargekeeper.tariff import (
    Preset,
    Slot,
    Tariff,
    TariffError,
    Window,
    block_cost,
    cheapest_block,
    forecast_slots,
    scheduled_slots,
    tariff,
)

LONDON = ZoneInfo("Europe/London")
GO = tariff(Preset.OCTOPUS_GO, price=0.25, off_peak_price=0.07)
INTELLIGENT_GO = tariff(Preset.INTELLIGENT_OCTOPUS_GO, price=0.25, off_peak_price=0.07, export_price=0.15)


def _at(day: int, hour: int, minute: int = 0, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=LONDON)


def test_a_block_across_the_end_of_off_peak_pays_both_prices() -> None:
    slots = scheduled_slots(GO, _at(1, 20), _at(2, 8), LONDON)

    # Half an hour at 7p and half an hour at 25p, at 7 kW.
    assert block_cost(slots, _at(2, 5), _at(2, 6), 7) == pytest.approx(0.5 * 7 * 0.07 + 0.5 * 7 * 0.25)


def test_a_window_runs_past_midnight() -> None:
    assert scheduled_slots(INTELLIGENT_GO, _at(1, 20), _at(2, 8), LONDON) == [
        Slot(start=_at(1, 20), end=_at(1, 23, 30), price=0.25),
        Slot(start=_at(1, 23, 30), end=_at(2, 5, 30), price=0.07),
        Slot(start=_at(2, 5, 30), end=_at(2, 8), price=0.25),
    ]


def test_off_peak_is_an_hour_shorter_when_the_clocks_go_forward() -> None:
    slots = scheduled_slots(GO, _at(28, 12, month=3), _at(29, 12, month=3), LONDON)

    (off_peak,) = [slot for slot in slots if slot.price == 0.07]
    assert off_peak.end - off_peak.start == timedelta(hours=4)


def test_a_flat_tariff_is_one_slot() -> None:
    flat = tariff(Preset.FLAT, price=0.256)

    assert scheduled_slots(flat, _at(1, 0), _at(3, 0), LONDON) == [Slot(start=_at(1, 0), end=_at(3, 0), price=0.256)]


def test_a_later_window_wins_where_windows_overlap() -> None:
    custom = tariff(
        Preset.CUSTOM,
        price=0.3,
        windows=[Window(start=time(1), end=time(5), price=0.1), Window(start=time(2), end=time(3), price=0.05)],
    )

    assert [slot.price for slot in scheduled_slots(custom, _at(1, 0), _at(1, 6), LONDON)] == [0.3, 0.1, 0.05, 0.1, 0.3]


def test_solar_costs_the_export_it_gives_up() -> None:
    slots = scheduled_slots(INTELLIGENT_GO, _at(1, 12), _at(1, 14), LONDON)

    # 4 kW from the grid at 25p and 3 kW of solar that would have earned 15p.
    cost = block_cost(slots, _at(1, 12), _at(1, 13), 7, solar_kw=3, export_price=0.15)
    assert cost == pytest.approx(4 * 0.25 + 3 * 0.15)
    assert block_cost(slots, _at(1, 12), _at(1, 13), 2, solar_kw=3, export_price=0.15) == pytest.approx(2 * 0.15)


def test_a_block_outside_the_known_prices_has_no_cost() -> None:
    slots = scheduled_slots(GO, _at(1, 12), _at(1, 14), LONDON)

    with pytest.raises(TariffError):
        block_cost(slots, _at(1, 13), _at(1, 15), 7)


def _agile(prices: list[float]) -> list[dict[str, Any]]:
    """Half-hour rates as the Octopus Energy integration lists them."""
    start = _at(1, 16)
    return [
        {
            "start": (start + timedelta(minutes=30 * index)).isoformat(),
            "end": (start + timedelta(minutes=30 * (index + 1))).isoformat(),
            "value_inc_vat": price,
            "is_capped": False,
        }
        for index, price in enumerate(prices)
    ]


def test_the_cheapest_block_on_a_dynamic_tariff() -> None:
    rates = _agile([0.30, 0.35, 0.20, 0.12, 0.10, 0.18, 0.15, 0.09, 0.25, 0.30])
    slots = forecast_slots(rates, _at(1, 16), _at(1, 21), 0.5)

    block = cheapest_block(slots, _at(1, 16), _at(1, 21), timedelta(hours=1), 7)

    # 17:30-18:30 costs 0.12 + 0.10 a half hour; 19:00-20:00 costs 0.15 + 0.09, more.
    assert block is not None
    assert (block.start, block.end) == (_at(1, 17, 30), _at(1, 18, 30))
    assert block.cost == pytest.approx(3.5 * (0.12 + 0.10))


def test_the_cheapest_block_may_start_inside_a_slot() -> None:
    slots = forecast_slots(_agile([0.30, 0.05, 0.30, 0.30]), _at(1, 16), _at(1, 18), 0.5)

    block = cheapest_block(slots, _at(1, 16), _at(1, 18), timedelta(minutes=20), 7)

    # The whole cheap slot fits; of the equal starts, the latest.
    assert block is not None
    assert (block.start, block.end) == (_at(1, 16, 40), _at(1, 17))


def test_of_equal_blocks_the_latest() -> None:
    slots = scheduled_slots(GO, _at(1, 20), _at(2, 8), LONDON)

    block = cheapest_block(slots, _at(1, 20), _at(2, 7), timedelta(hours=2), 7)

    assert block is not None
    assert (block.start, block.end) == (_at(2, 3, 30), _at(2, 5, 30))


def test_no_block_when_it_does_not_fit() -> None:
    slots = scheduled_slots(GO, _at(1, 20), _at(1, 22), LONDON)

    assert cheapest_block(slots, _at(1, 20), _at(1, 23), timedelta(hours=3), 7) is None


def test_forecast_rates_that_are_not_rates_are_left_out() -> None:
    start = _at(1, 16)
    rates: list[dict[str, Any]] = [
        {"start": start, "end": start + timedelta(hours=1), "value_inc_vat": "0.1"},
        {"start": "2026-12-01T17:00:00", "end": "2026-12-01T18:00:00", "value_inc_vat": 0.2},
        {"start": "soon", "end": "later", "value_inc_vat": 0.2},
        {"start": start.isoformat(), "end": start.isoformat(), "value": 0.2},
        {"start": start.isoformat(), "end": (start + timedelta(hours=3)).isoformat(), "value_inc_vat": None},
    ]

    assert forecast_slots(rates, start, start + timedelta(hours=2), 0.3) == [
        Slot(start=start, end=start + timedelta(hours=1), price=0.1),
        Slot(start=start + timedelta(hours=1), end=start + timedelta(hours=2), price=0.3),
    ]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"preset": Preset.FLAT, "price": -0.1}, "negative"),
        ({"preset": Preset.FLAT, "price": 0.1, "export_price": -1}, "negative"),
        ({"preset": Preset.OCTOPUS_GO, "price": 0.25}, "off-peak"),
        ({"preset": Preset.CUSTOM, "price": 0.25}, "window"),
        ({"preset": Preset.PRICE_ENTITIES, "price": 0.25}, "entity"),
        (
            {"preset": Preset.CUSTOM, "price": 0.25, "windows": [Window(start=time(1), end=time(1), price=0.1)]},
            "different times",
        ),
    ],
)
def test_tariffs_that_cannot_be_set_up(arguments: dict[str, Any], message: str) -> None:
    preset = arguments.pop("preset")

    with pytest.raises(TariffError, match=message):
        tariff(preset, **arguments)


def test_a_preset_keeps_only_what_it_uses() -> None:
    flat = tariff(
        Preset.FLAT,
        price=0.25,
        windows=[Window(start=time(1), end=time(2), price=0.1)],
        price_entities=["sensor.price"],
    )
    entities = tariff(
        Preset.PRICE_ENTITIES,
        price=0.25,
        windows=[Window(start=time(1), end=time(2), price=0.1)],
        price_entities=["sensor.price"],
    )

    assert (flat.windows, flat.price_entities) == ((), ())
    assert (entities.windows, entities.price_entities) == ((), ("sensor.price",))


def test_stored_tariffs_read_back_the_same() -> None:
    assert Tariff.from_json(GO.to_json()) == GO
    assert GO.to_json()["windows"] == [{"start": "00:30", "end": "05:30", "price": 0.07}]


PRICES = st.lists(st.integers(min_value=0, max_value=60), min_size=2, max_size=12)


@given(prices=PRICES, minutes=st.integers(min_value=5, max_value=180), power=st.floats(min_value=1, max_value=22))
def test_no_start_on_a_five_minute_grid_is_cheaper(prices: list[int], minutes: int, power: float) -> None:
    slots = forecast_slots(_agile([price / 100 for price in prices]), _at(1, 16), _at(1, 16) + timedelta(hours=6), 0.5)
    duration = timedelta(minutes=minutes)

    block = cheapest_block(slots, _at(1, 16), _at(1, 22), duration, power)

    assert block is not None
    for offset in range(0, 360 - minutes + 1, 5):
        start = _at(1, 16) + timedelta(minutes=offset)
        assert block.cost <= block_cost(slots, start, start + duration, power) + 1e-9


def test_rates_in_utc_meet_local_schedules() -> None:
    start = datetime(2026, 12, 1, 16, tzinfo=UTC)

    assert forecast_slots(_agile([0.1]), start, start + timedelta(minutes=30), 0.3)[0].price == 0.1
