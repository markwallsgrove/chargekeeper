"""Chargekeeper's LLM tools. Each checks its arguments, then calls the service."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from homeassistant.core import HomeAssistant
from homeassistant.helpers.llm import LLMContext, Tool, ToolAnnotations, ToolInput, ToolResult
from homeassistant.util.json import JsonObjectType
import probatio as p

from . import service
from .chemistry import Chemistry
from .const import DOMAIN

PROMPT = (
    "Chargekeeper looks after each car's battery. Name a car by its name or car tag, such as #tessi. "
    "Use get_status before changing anything."
)

READ = ToolAnnotations(read_only=True, destructive=False, idempotent=True, open_world=False)
CHANGE = ToolAnnotations(destructive=False, idempotent=True, open_world=False)

type Handler = Callable[[HomeAssistant, dict[str, Any]], JsonObjectType]

CAR = p.All(str, p.Length(min=1))


def get_status(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """One car's status, or every car's."""
    if "car" in data:
        return {"cars": [service.status(hass, service.find_car(hass, data["car"]))]}
    return {"cars": [service.status(hass, car) for car in service.cars(hass)]}


def enable_entity(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Enable a disabled entity a car uses."""
    return service.enable_mapped_entity(hass, data["entity_id"])


def set_chemistry(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Override the car's chemistry."""
    return service.set_chemistry(hass, service.find_car(hass, data["car"]), Chemistry(data["chemistry"]))


@dataclass(frozen=True, slots=True, kw_only=True)
class Spec:
    """What a tool is called, what it takes and what it does."""

    name: str
    title: str
    description: str
    schema: dict[p.Marker, object]
    annotations: ToolAnnotations
    handler: Handler


SPECS: tuple[Spec, ...] = (
    Spec(
        name="get_status",
        title="Get car status",
        description="Each car's settings and the state of each entity it uses. A disabled entity has no state.",
        schema={p.Optional("car", description="Name or car tag. Leave out for every car"): CAR},
        annotations=READ,
        handler=get_status,
    ),
    Spec(
        name="enable_entity",
        title="Enable an entity",
        description="Enable a disabled entity that a car uses, such as the odometer. Other entities are refused.",
        schema={p.Required("entity_id"): p.All(str, p.Length(min=1))},
        annotations=CHANGE,
        handler=enable_entity,
    ),
    Spec(
        name="set_chemistry",
        title="Set battery chemistry",
        description="Override the battery chemistry the VIN showed. It sets the health band and calibration charges.",
        schema={p.Required("car", description="Name or car tag"): CAR, p.Required("chemistry"): p.In(list(Chemistry))},
        annotations=CHANGE,
        handler=set_chemistry,
    ),
)


class ChargekeeperTool(Tool):
    """A Chargekeeper tool."""

    integration = DOMAIN

    def __init__(self, spec: Spec) -> None:
        """Make the tool from its spec."""
        self.name = f"{DOMAIN}__{spec.name}"
        self.title = spec.title
        self.description = spec.description
        self.parameters = p.Schema(spec.schema)
        self.annotations = spec.annotations
        self._handler = spec.handler

    @override
    async def async_call(self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext) -> ToolResult:
        """Run the tool. Problems come back as error results the assistant can explain."""
        try:
            data: dict[str, Any] = self.parameters(tool_input.tool_args)
        except p.Invalid as err:
            return ToolResult(data={"error": "invalid_input", "message": str(err)}, error=True)
        try:
            return ToolResult(data=self._handler(hass, data))
        except service.ChargekeeperError as err:
            return ToolResult(data={"error": err.key, "message": err.message}, error=True)


def build_tools() -> list[Tool]:
    """Every Chargekeeper tool."""
    return [ChargekeeperTool(spec) for spec in SPECS]
