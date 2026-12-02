from datetime import UTC, datetime, timedelta

from hypothesis import given, strategies as st
import pytest

from custom_components.chargekeeper.const import Role
from custom_components.chargekeeper.sessions import (
    CHARGING,
    EMPTY,
    HEALTH_SESSIONS,
    ChargeSession,
    Current,
    History,
    Poll,
    is_reading,
    step,
    usable_capacity_kwh,
)

START = datetime(2026, 11, 25, 17, tzinfo=UTC)
POLL = timedelta(minutes=10)


def _replay(*polls: dict[Role, str]) -> History:
    history = EMPTY
    for index, values in enumerate(polls):
        history = step(history, Poll(at=START + index * POLL, values=values))
    return history


def _session(**changes: object) -> ChargeSession:
    fields: dict[str, object] = {
        "started_at": START,
        "ended_at": START + POLL,
        "level_before": 50.0,
        "level_after": 80.0,
        "energy_added_kwh": 15.0,
        "location": "home",
        "charger_type": None,
        "wall_before_kwh": 100.0,
        "wall_after_kwh": 116.0,
    }
    return ChargeSession(**(fields | changes))  # type: ignore[arg-type]


IDLE = {Role.LEVEL: "50", Role.ENERGY_ADDED: "0", Role.CHARGING_STATE: "stopped", Role.LOCATION: "home"}


def test_a_session_away_has_no_wall_energy() -> None:
    history = _replay(
        IDLE | {Role.LOCATION: "Supercharger", Role.WALL_ENERGY: "100"},
        {Role.CHARGING_STATE: CHARGING, Role.FAST_CHARGER: "Supercharger"},
        {Role.CHARGING_STATE: "complete", Role.LEVEL: "80", Role.ENERGY_ADDED: "16"},
        {Role.WALL_ENERGY: "101"},
    )

    [session] = history.sessions
    assert session.current is Current.DC
    assert session.wall_energy_kwh is None
    assert session.efficiency is None
    assert session.capacity_kwh == pytest.approx(16 / 0.3)


def test_the_wall_energy_comes_from_the_first_meter_reading_after_the_session() -> None:
    history = _replay(
        IDLE | {Role.WALL_ENERGY: "100"},
        {Role.CHARGING_STATE: CHARGING, Role.FAST_CHARGER: "<invalid>"},
        {Role.WALL_ENERGY: "110"},
        {Role.CHARGING_STATE: "complete", Role.LEVEL: "80", Role.ENERGY_ADDED: "15"},
        {Role.WALL_ENERGY: "117"},
        {Role.WALL_ENERGY: "118"},
    )

    [session] = history.sessions
    assert session.current is Current.AC
    assert session.wall_energy_kwh == 17
    assert session.efficiency == pytest.approx(15 / 17)


def test_an_energy_count_reset_in_the_first_poll_starts_from_zero() -> None:
    history = _replay(
        IDLE | {Role.ENERGY_ADDED: "12.08"},
        {Role.CHARGING_STATE: CHARGING, Role.ENERGY_ADDED: "0.7"},
        {Role.CHARGING_STATE: "complete", Role.LEVEL: "80", Role.ENERGY_ADDED: "15"},
    )

    assert history.sessions[0].energy_added_kwh == 15


def test_an_energy_count_reset_during_a_session_counts_all_of_it() -> None:
    history = _replay(
        IDLE | {Role.ENERGY_ADDED: "3"},
        {Role.CHARGING_STATE: CHARGING, Role.ENERGY_ADDED: "4"},
        {Role.CHARGING_STATE: "complete", Role.LEVEL: "80", Role.ENERGY_ADDED: "2"},
    )

    assert history.sessions[0].energy_added_kwh == 2


def test_charging_seen_before_the_level_is_known_is_not_a_session() -> None:
    history = _replay(
        {Role.CHARGING_STATE: CHARGING, Role.LEVEL: "60", Role.ENERGY_ADDED: "5"},
        {Role.CHARGING_STATE: "complete", Role.LEVEL: "80", Role.ENERGY_ADDED: "15"},
    )

    assert history.started is None
    assert history.sessions == ()


@pytest.mark.parametrize(("charger_type", "current"), [("Combo", Current.DC), ("Unheard of", None), (None, None)])
def test_current_from_the_fast_charger_type(charger_type: str | None, current: Current | None) -> None:
    assert _session(charger_type=charger_type).current is current


def test_no_efficiency_without_wall_energy() -> None:
    assert _session(wall_after_kwh=100.0).efficiency is None


def test_health_is_the_median_of_the_most_recent_capacities() -> None:
    old = [_session(energy_added_kwh=30.0)] * 5
    recent = [_session(energy_added_kwh=float(energy)) for energy in range(10, 10 + HEALTH_SESSIONS)]
    small_rise = [_session(level_before=75.0)]

    assert usable_capacity_kwh(old + recent + small_rise) == pytest.approx((14.5) / 0.3)
    assert usable_capacity_kwh(small_rise) is None


VALUES = {
    Role.LEVEL: st.integers(0, 100).map(str),
    Role.ENERGY_ADDED: st.decimals(0, 80, places=2).map(str),
    Role.CHARGING_STATE: st.sampled_from([CHARGING, "complete", "stopped", "disconnected"]),
    Role.LOCATION: st.sampled_from(["home", "not_home", "Work"]),
    Role.FAST_CHARGER: st.sampled_from(["<invalid>", "Supercharger", "Tesla"]),
    Role.WALL_ENERGY: st.decimals(1000, 2000, places=3).map(str),
}
POLLS = st.lists(st.fixed_dictionaries({}, optional=VALUES), max_size=40)


@given(POLLS)
def test_sessions_follow_each_other_and_never_lose_energy(polls: list[dict[Role, str]]) -> None:
    history = _replay(*polls)

    ended = START - POLL
    for session in history.sessions:
        assert ended < session.started_at < session.ended_at
        assert session.energy_added_kwh >= 0
        ended = session.ended_at
    if history.started is not None:
        assert ended < history.started.started_at
        assert history.values[Role.CHARGING_STATE] == CHARGING


@given(POLLS)
def test_a_stored_history_reads_back_the_same(polls: list[dict[Role, str]]) -> None:
    history = _replay(*polls)

    assert History.from_json(history.to_json()) == history


@pytest.mark.parametrize(
    ("role", "value", "reading"),
    [
        (Role.LEVEL, "53", True),
        (Role.ENERGY_ADDED, "0.7", True),
        (Role.WALL_ENERGY, "on", False),
        (Role.LOCATION, "home", True),
    ],
)
def test_numeric_roles_need_numbers(role: Role, value: str, reading: bool) -> None:
    assert is_reading(role, value) is reading
