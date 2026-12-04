from csv import DictReader
from dataclasses import replace
from datetime import timedelta
import io
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.chargekeeper.decision_log import EVENT, decisions_key
from custom_components.chargekeeper.decisions import Draft, Kind
from custom_components.chargekeeper.sessions import ChargeSession

from .conftest import Devices, Tesla
from .test_active_mode import CHARGE_STARTS, LEVEL, ONLINE, _at, _entry
from .test_llm import _call
from .test_plan_tools import NOW
from .test_tariff_tools import RATES


@pytest.fixture
async def london(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)


@pytest.fixture
async def active(
    hass: HomeAssistant, london: None, tesla: Tesla, config_entry: MockConfigEntry, devices: Devices
) -> MockConfigEntry:
    """Tessi in Active mode, with the Zaptec charger's switch mapped."""
    return await _entry(hass, config_entry, charger=True, mode="active")


@pytest.fixture
async def passive(
    hass: HomeAssistant, london: None, tesla: Tesla, config_entry: MockConfigEntry, devices: Devices
) -> MockConfigEntry:
    """Tessi in Passive mode, with the Zaptec charger's switch mapped."""
    return await _entry(hass, config_entry, charger=True, mode="passive")


async def _log(hass: HomeAssistant, **args: Any) -> list[tuple[int, str, str, str]]:
    error, data = await _call(hass, "list_decisions", {"car": "Tessi", **args})
    assert not error
    return [(entry["seq"], entry["kind"], entry["summary"], entry["detail"]) for entry in data["decisions"]]


@pytest.mark.usefixtures("active")
async def test_active_mode_logs_each_plan_and_what_it_sent(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    events = async_capture_events(hass, EVENT)

    await _at(hass, freezer, 6.5 * 60)

    started = (
        7,
        "act",
        "Started charging at 40%, aiming for 100%",
        (
            "For plan charge Wed 02:30-07:00 to 100% (grid) for Weekly calibration charge · "
            "Sent: limit 100% ✓, charger on ✓"
        ),
    )
    assert (await _log(hass, limit=1)) == [started]
    assert (await _log(hass, kind="act")) == [
        started,
        (3, "act", "Stopped charging at 40%", "For no charge due · Sent: limit 60% ✓, charger off ✓"),
    ]
    plans = await _log(hass, kind="plan", until=CHARGE_STARTS.isoformat())
    assert plans[-1] == (
        2,
        "plan",
        "New plan: 1 charge",
        "Wed 02:30-07:00 to 100% (grid) for Weekly calibration charge",
    )
    # Replans that change nothing fold into one entry that points at the plan they repeat.
    assert plans[0][2:] == ("Replanned: unchanged", "Same as #2")
    _, data = await _call(hass, "list_decisions", {"car": "Tessi", "kind": "plan", "until": "2026-12-02T00:00"})
    assert data["decisions"][0]["repeats"] > 1
    assert data["total"] == len(plans)
    assert await _log(hass, since=(CHARGE_STARTS + timedelta(minutes=1)).isoformat()) == []
    # A folded entry is announced again with its number, so a listener sees each run.
    assert [event.data["summary"] for event in events if event.data["seq"] == 7] == [started[2]]


@pytest.mark.usefixtures("active")
async def test_commands_held_back_are_logged_with_why(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    hass.states.async_set(ONLINE, "off")

    await _at(hass, freezer, 6.5 * 60)

    assert (await _log(hass, kind="act", limit=1))[0][2:] == (
        "Started charging at 40%, aiming for 100%",
        "For plan charge Wed 02:30-07:00 to 100% (grid) for Weekly calibration charge · Sent: charger on ✓ · "
        "Held: limit 100% (car offline)",
    )
    # The same level again replans to the same charge: the car is still offline, so the limit waits again.
    hass.states.async_set(LEVEL, "40.0")
    await hass.async_block_till_done()
    hass.states.async_set(LEVEL, "40")
    await hass.async_block_till_done()

    _, data = await _call(hass, "list_decisions", {"car": "Tessi", "kind": "held"})
    assert [(entry["summary"], entry["repeats"]) for entry in data["decisions"]] == [("Held back: car offline", 3)]
    assert data["decisions"][0]["detail"] == (
        "Wanted limit 100% (car offline) for plan charge Wed 02:30-07:00 to 100% (grid) for Weekly calibration charge"
    )
    assert data["decisions"][0]["last_at"] is not None


@pytest.mark.usefixtures("active")
async def test_handing_back_and_an_assumed_level_are_logged(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    await _at(hass, freezer, 60)
    hass.states.async_set(LEVEL, "unavailable")

    await _at(hass, freezer, 70)

    assert (await _log(hass, limit=1))[0][1:3] == ("held", "Held back: level assumed")
    error, _ = await _call(hass, "set_mode", {"car": "Tessi", "mode": "passive"})
    await hass.async_block_till_done()
    assert not error
    assert (await _log(hass, kind="act", limit=1))[0][2:] == (
        "Handed back to the car",
        "Passive mode · Sent: charger on ✓",
    )


@pytest.mark.usefixtures("passive")
async def test_passive_mode_logs_plans_but_no_actions(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    await _at(hass, freezer, 6.5 * 60)

    assert {kind for _, kind, _, _ in await _log(hass)} == {"plan", "outcome"}


@pytest.mark.usefixtures("active")
async def test_needs_and_days_are_scored_and_reviewed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: Devices
) -> None:
    await _at(hass, freezer, 6.5 * 60)
    for hour in range(7, 31):
        await _at(hass, freezer, hour * 60)

    outcomes = await _log(hass, kind="outcome")
    assert [summary for _, _, summary, _ in outcomes] == [
        "Day Wed 02 Dec",
        "Ready Wednesday morning Wed 07:00: met",
        "Weekly calibration charge Wed 07:00: missed",
        "Day Tue 01 Dec",
        "Day Mon 30 Nov",
    ]
    assert outcomes[2][3] == "Needed 100%, had 40%. Short by 60%"
    error, review = await _call(hass, "review_decisions", {"car": "Tessi", "days": 7})
    assert not error
    assert review["needs"] == {"met": 1, "missed": 1, "unknown": 0}
    assert (review["days"], review["days_scored"], review["band_high"], review["budget"]) == (7, 3, 60, 30)
    # The miss points back at the plans and actions in the 12 hours before it, newest first.
    lead = review["misses"][0]["lead"]
    assert 6 in lead
    assert lead == sorted(lead, reverse=True)
    error, csv = await _call(hass, "export_csv", {"car": "Tessi", "records": "decisions"})
    assert csv["filename"] == "tessi-decisions.csv"
    lines = csv["csv"].splitlines()
    assert lines[0] == "seq,at,last_at,repeats,kind,summary,detail"
    assert lines[1].startswith("1,2026-12-01T20:00:00+00:00,,1,outcome,Day Mon 30 Nov,")


async def test_the_log_survives_a_restart_and_keeps_a_year(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    active: MockConfigEntry,
    devices: Devices,
) -> None:
    before = await _log(hass)
    state = decisions_key(active.entry_id, "state")
    old = decisions_key(active.entry_id, "2025-11")

    assert await hass.config_entries.async_unload(active.entry_id)
    assert hass_storage[state]["data"]["months"] == ["2026-12"]
    hass_storage[state]["data"]["months"].insert(0, "2025-11")
    hass_storage[old] = {"version": 1, "key": old, "data": {"entries": []}}
    # A month listed whose store is gone loads as empty.
    hass_storage[state]["data"]["months"].insert(1, "2026-10")
    assert await hass.config_entries.async_setup(active.entry_id)
    await hass.async_block_till_done()

    assert (await _log(hass))[-len(before) :] == before
    assert old not in hass_storage
    await _at(hass, freezer, 6.5 * 60)
    assert (await _log(hass, kind="act", limit=1))[0][0] > before[0][0]

    await hass.config_entries.async_remove(active.entry_id)
    await hass.async_block_till_done()
    assert not {key for key in hass_storage if ".decisions." in key}


async def test_a_new_month_is_stored_on_its_own(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    active: MockConfigEntry,
    devices: Devices,
) -> None:
    await _at(hass, freezer, 31 * 24 * 60)
    assert await hass.config_entries.async_unload(active.entry_id)

    assert hass_storage[decisions_key(active.entry_id, "state")]["data"]["months"] == ["2026-12", "2027-01"]
    assert hass_storage[decisions_key(active.entry_id, "2027-01")]["data"]["entries"]
    assert NOW.year == 2026


def _session(ended_hours: float, wall_kwh: float | None) -> ChargeSession:
    ended = NOW + timedelta(hours=ended_hours)
    return ChargeSession(
        started_at=ended - timedelta(hours=2),
        ended_at=ended,
        level_before=40,
        level_after=60,
        energy_added_kwh=9,
        location="home",
        charger_type=None,
        wall_before_kwh=None if wall_kwh is None else 100,
        wall_after_kwh=None if wall_kwh is None else 100 + wall_kwh,
    )


async def test_a_day_costs_its_home_charging_at_the_tariff(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, active: MockConfigEntry, devices: Devices
) -> None:
    error, data = await _call(
        hass, "set_tariff", {"car": "Tessi", "preset": "octopus_go", "price": 0.25, "off_peak_price": 0.07}
    )
    assert not error, data
    recorder = active.runtime_data
    recorder.history = replace(recorder.history, sessions=(_session(2, 10), _session(26, None)))

    await _at(hass, freezer, 4 * 60 + 5)
    await _at(hass, freezer, 28 * 60 + 5)

    days = [detail for _, _, summary, detail in await _log(hass, kind="outcome") if summary.startswith("Day")]
    assert days[:2] == [
        "9.0 kWh at home (planned 27.0), 0 h above 60%, 0 h below 20%, 0 Tesla commands",
        "9.0 kWh at home, cost 2.50, 0 h above 60%, 0 h below 20%, 1 Tesla command",
    ]


@pytest.mark.parametrize(("rates_from", "cost"), [(0, "cost 2.00"), (1, None)])
async def test_a_day_costs_entity_prices_only_where_the_rates_reach(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    active: MockConfigEntry,
    rates_from: int,
    cost: str | None,
) -> None:
    # Scored after midnight, a price sensor states the price then, not the price while the car charged.
    rates = [{"start": NOW + timedelta(hours=rates_from), "end": NOW + timedelta(hours=4), "value_inc_vat": 0.2}]
    hass.states.async_set(RATES, "2026-12-01T00:00:00+00:00", {"rates": rates})
    hass.states.async_set("sensor.unit_rate", "0.5")
    error, data = await _call(
        hass,
        "set_tariff",
        {"car": "Tessi", "preset": "price_entities", "price": 0.3, "price_entities": [RATES, "sensor.unit_rate"]},
    )
    assert not error, data
    recorder = active.runtime_data
    recorder.history = replace(recorder.history, sessions=(_session(2, 10),))

    await _at(hass, freezer, 4 * 60 + 5)

    detail = next(detail for _, _, summary, detail in await _log(hass, kind="outcome") if summary.startswith("Day"))
    assert (cost in detail) if cost else ("cost" not in detail.replace("planned", ""))


async def test_a_run_after_midnight_starts_a_new_entry(hass: HomeAssistant, passive: MockConfigEntry) -> None:
    # Each day counts the commands it sent, and a day is scored once, just after it ends.
    log = passive.runtime_data.decisions
    sent = {"sent": [{"role": "charge_limit", "value": 80, "error": "Car is offline"}]}
    act = Draft(kind=Kind.ACT, summary="Changed limit 80%", detail="Sent: limit 80% ✗", data=sent)
    midnight = NOW.replace(hour=0) + timedelta(days=1)

    runs = [log.add(act, midnight + timedelta(minutes=minutes)) for minutes in (-10, -5, 0, 5)]

    assert [(run.seq - runs[0].seq, run.repeats) for run in runs] == [(0, 1), (0, 2), (1, 1), (1, 2)]


async def test_text_that_a_spreadsheet_would_run_is_exported_as_text(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, passive: MockConfigEntry
) -> None:
    # Need labels come from calendar events, which other people can write.
    for summary in ("=HYPERLINK(1)", "+1", "-1", "@SUM(1)", "\tA", "\rA"):
        passive.runtime_data.decisions.add(Draft(kind=Kind.HELD, summary=summary, detail="ok", data={}), NOW)

    error, csv = await _call(hass, "export_csv", {"car": "Tessi", "records": "decisions"})
    assert not error
    summaries = [row["summary"] for row in DictReader(io.StringIO(csv["csv"])) if row["kind"] == "held"]
    assert summaries == ["'=HYPERLINK(1)", "'+1", "'-1", "'@SUM(1)", "'\tA", "'\rA"]
