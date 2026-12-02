"""Chargekeeper's tools as their own LLM API, for an assistant or the MCP server."""

from typing import override

from homeassistant.core import HomeAssistant
from homeassistant.helpers.llm import API, APIInstance, LLMContext

from .const import API_ID, API_NAME
from .tools import PROMPT, build_tools


class ChargekeeperAPI(API):
    """Every car's tools. They take the car by name or car tag."""

    def __init__(self, hass: HomeAssistant) -> None:
        """One API for all cars."""
        super().__init__(hass=hass, id=API_ID, name=API_NAME)

    @override
    async def async_get_api_instance(self, llm_context: LLMContext) -> APIInstance:
        """The tools and instructions."""
        return APIInstance(api=self, api_prompt=PROMPT, llm_context=llm_context, tools=build_tools())
