"""Drive Home Assistant's state machine through recorded or made-up polls."""

from collections.abc import Iterable
from datetime import datetime

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.chargekeeper.sessions import POLL_SECONDS


async def poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory, states: dict[str, str]) -> None:
    """One poll: set the states together, then let the poll finish."""
    for entity_id, state in states.items():
        hass.states.async_set(entity_id, state)
    freezer.tick(POLL_SECONDS + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def replay(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, rows: Iterable[tuple[datetime, str, str]]
) -> None:
    """Set each state at its time, then let the last poll finish."""
    for at, entity_id, state in rows:
        freezer.move_to(at)
        async_fire_time_changed(hass, at)
        hass.states.async_set(entity_id, state)
    await poll(hass, freezer, {})
