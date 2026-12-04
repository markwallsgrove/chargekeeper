"""Chargekeeper's LLM tools. Each checks its arguments, then calls the service."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, override

from homeassistant.core import HomeAssistant
from homeassistant.helpers.llm import LLMContext, Tool, ToolAnnotations, ToolInput, ToolResult
from homeassistant.util.json import JsonObjectType
import probatio as p

from . import service
from .active import MIN_LIMIT
from .chemistry import Chemistry
from .const import CHARGER_ROLES, DOMAIN, Mode, Role
from .decisions import Kind
from .tariff import Preset, TariffError, Window, tariff

PROMPT = (
    "Chargekeeper looks after each car's battery. Name a car by its name or car tag, such as #tessi. "
    "Use get_status before changing anything."
)

READ = ToolAnnotations(read_only=True, destructive=False, idempotent=True, open_world=False)
CHANGE = ToolAnnotations(destructive=False, idempotent=True, open_world=False)

type Handler = Callable[[HomeAssistant, dict[str, Any]], JsonObjectType]

CAR = p.All(str, p.Length(min=1))
PRICE = p.All(p.Coerce(float), p.Range(min=0))
PERCENT = p.All(p.Coerce(float), p.Range(min=0, max=100))
CLOCK = p.All(str, p.Match(r"^([01][0-9]|2[0-3]):[0-5][0-9]$"))
WHEN = p.All(str, datetime.fromisoformat)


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


def list_sessions(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """The car's recent charge sessions."""
    return service.list_sessions(hass, service.find_car(hass, data["car"]), data["limit"])


def get_health(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """The car's usable capacity and state of health."""
    return service.health(hass, service.find_car(hass, data["car"]))


def export_csv(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """The car's charge sessions or trips, as CSV."""
    car = service.find_car(hass, data["car"])
    name = car.tag.removeprefix("#")
    if data["records"] == "trips":
        return {"filename": f"{name}-trips.csv", "csv": service.trips_csv(hass, car)}
    if data["records"] == "decisions":
        return {"filename": f"{name}-decisions.csv", "csv": service.decisions_csv(hass, car)}
    return {"filename": f"{name}-charge-sessions.csv", "csv": service.sessions_csv(hass, car)}


def list_decisions(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """The car's decision log."""
    return service.list_decisions(
        hass,
        service.find_car(hass, data["car"]),
        since=data.get("since"),
        until=data.get("until"),
        kind=None if "kind" not in data else Kind(data["kind"]),
        limit=data["limit"],
    )


def review_decisions(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """How the car's decisions turned out."""
    return service.review_decisions(hass, service.find_car(hass, data["car"]), data["days"])


def get_plan(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """The car's plan for the next week."""
    return service.plan(hass, service.find_car(hass, data["car"]))


def explain_plan(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Why the car's plan is what it is."""
    return service.explain_plan(hass, service.find_car(hass, data["car"]))


def set_settings(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Change the car's planner settings."""
    changes = {key: value for key, value in data.items() if key not in ("car", "reset")}
    return service.set_settings(hass, service.find_car(hass, data["car"]), changes, reset=data["reset"])


def get_solar(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """The car's solar forecast and what following export does now."""
    return service.solar_status(hass, service.find_car(hass, data["car"]))


def set_solar(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Choose where the solar forecast comes from."""
    car = service.find_car(hass, data["car"])
    return service.set_solar(hass, car, data["forecast"], data.get("weather"), grid_export=data.get("grid_export"))


def set_charger(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Map the charger's entities and the grid export. A role left out keeps its entity; null unmaps it."""
    car = service.find_car(hass, data["car"])
    given = {Role(key): entity_id for key, entity_id in data.items() if key != "car"}
    chosen = {role: car.entities.get(role) for role in CHARGER_ROLES} | given
    return service.set_charger(hass, car, {role: entity_id for role, entity_id in chosen.items() if entity_id})


def list_needs(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """The car's needs from the calendar and the Owner."""
    return service.list_needs(hass, service.find_car(hass, data["car"]))


def set_calendars(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Watch calendars for the car's events."""
    return service.set_calendars(hass, service.find_car(hass, data["car"]), data["calendars"])


def add_need(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Add a need by hand."""
    car = service.find_car(hass, data["car"])
    return service.add_need(hass, car, data["at"], level=data.get("level"), km=data.get("km"), label=data.get("label"))


def remove_need(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Remove a need added by hand."""
    return service.remove_need(hass, service.find_car(hass, data["car"]), data["id"])


def set_mode(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Switch the car between Passive and Active."""
    return service.set_mode(hass, service.find_car(hass, data["car"]), Mode(data["mode"]), confirm=data["confirm"])


def charge_now(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Charge now, or stop charging now."""
    car = service.find_car(hass, data["car"])
    return service.charge_now(hass, car, data.get("level"), cancel=data["cancel"])


def set_notify(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Choose the notify service that tells the Owner, or stop notifications."""
    return service.set_notify(hass, service.find_car(hass, data["car"]), data.get("service"))


def snooze_notice(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Send a notice again in an hour."""
    return service.snooze(hass, service.find_car(hass, data["car"]), data["notice"])


def skip_need(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Leave a need out of the plan, or put it back."""
    return service.skip_need(hass, service.find_car(hass, data["car"]), data["need"], undo=data["undo"])


def get_usage(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """How the car is used."""
    return service.usage(hass, service.find_car(hass, data["car"]))


def set_tariff(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """Set the tariff the car charges on."""
    car = service.find_car(hass, data["car"])
    try:
        chosen = tariff(
            Preset(data["preset"]),
            price=data["price"],
            off_peak_price=data.get("off_peak_price"),
            windows=[
                Window(
                    start=time.fromisoformat(window["start"]),
                    end=time.fromisoformat(window["end"]),
                    price=window["price"],
                )
                for window in data["windows"]
            ],
            price_entities=data["price_entities"],
            export_price=data["export_price"],
        )
    except TariffError as error:
        raise service.ChargekeeperError("bad_tariff", str(error)) from error
    return service.set_tariff(hass, car, chosen)


def get_prices(hass: HomeAssistant, data: dict[str, Any]) -> JsonObjectType:
    """The car's tariff and the prices of the next day."""
    return service.prices(hass, service.find_car(hass, data["car"]))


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
    Spec(
        name="list_sessions",
        title="List charge sessions",
        description=(
            "The car's recent charge sessions, newest first, and the one in progress. Wall energy and efficiency "
            "are only known at home, once the charger's meter reports after the session. A capacity needs a rise "
            "of at least 10%."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Optional("limit", default=service.DEFAULT_SESSIONS, description="How many sessions"): p.All(
                int, p.Range(min=1)
            ),
        },
        annotations=READ,
        handler=list_sessions,
    ),
    Spec(
        name="get_health",
        title="Get battery health",
        description=(
            "The usable capacity recent charge sessions show (their median), and the state of health: "
            "that capacity as a share of the capacity when new."
        ),
        schema={p.Required("car", description="Name or car tag"): CAR},
        annotations=READ,
        handler=get_health,
    ),
    Spec(
        name="export_csv",
        title="Export records as CSV",
        description=(
            "The car's records as CSV text with a file name to save it as, oldest first: every charge session, "
            "the trips of the last four weeks, or the decision log of the last year."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Optional("records", default="sessions", description="Which records"): p.In(
                ["sessions", "trips", "decisions"]
            ),
        },
        annotations=READ,
        handler=export_csv,
    ),
    Spec(
        name="list_decisions",
        title="List decisions",
        description=(
            "The car's decision log, newest first, kept for a year. Each entry has a number in the order it "
            "happened: a plan, a command Active mode sent (act) or held back (held), or an outcome that scores "
            "them: a need met or missed when its time came, and each day's charging. Runs that decided the same "
            "fold into one entry: repeats counts them and last_at is the time of the last."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Optional("since", description="From this time, ISO 8601"): WHEN,
            p.Optional("until", description="Before this time, ISO 8601"): WHEN,
            p.Optional("kind", description="Only this kind"): p.In(list(Kind)),
            p.Optional("limit", default=service.DEFAULT_DECISIONS, description="How many entries"): p.All(
                int, p.Range(min=1)
            ),
        },
        annotations=READ,
        handler=list_decisions,
    ),
    Spec(
        name="review_decisions",
        title="Review decisions",
        description=(
            "How the car's decisions over the last days turned out: needs met and missed, home charging and its "
            "cost against the plan, hours above the band and below the reserve floor, and Tesla commands. Each "
            "missed need lists the numbers of the plans and actions in the 12 hours before it."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Optional("days", default=7, description="How many days back"): p.All(int, p.Range(min=1, max=366)),
        },
        annotations=READ,
        handler=review_decisions,
    ),
    Spec(
        name="set_tariff",
        title="Set tariff",
        description=(
            "Set the electricity tariff the car charges on. Prices are per kWh in the Owner's currency. Presets: "
            "octopus_go (off-peak 00:30-05:30), intelligent_octopus_go (off-peak 23:30-05:30), flat, custom "
            "(daily windows, local HH:MM, a window may run past midnight) and price_entities (Home Assistant "
            "entities with a price state or a rates forecast, such as the Octopus Energy rate events). price is "
            "the price outside every window, or where price entities say nothing. Solar is valued at export_price."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Required("preset", description="Where the prices come from"): p.In([preset.value for preset in Preset]),
            p.Required("price", description="Price per kWh at other times"): PRICE,
            p.Optional("off_peak_price", description="Off-peak price per kWh for the Octopus presets"): PRICE,
            p.Optional("windows", default=[], description="Daily windows for custom"): [
                {p.Required("start"): CLOCK, p.Required("end"): CLOCK, p.Required("price"): PRICE}
            ],
            p.Optional("price_entities", default=[], description="Entity ids for price_entities"): [
                p.All(str, p.Length(min=1))
            ],
            p.Optional("export_price", default=0.0, description="What a kWh exported earns"): PRICE,
        },
        annotations=CHANGE,
        handler=set_tariff,
    ),
    Spec(
        name="get_prices",
        title="Get prices",
        description="The car's tariff and the price of each period in the next 24 hours, in local time.",
        schema={p.Required("car", description="Name or car tag"): CAR},
        annotations=READ,
        handler=get_prices,
    ),
    Spec(
        name="get_usage",
        title="Get car usage",
        description=(
            "What the last four complete weeks show: days learned, the p90 day's use, energy per km (needs the "
            "odometer), usual departure times by weekday, and whether the car is used like a commuter's or "
            "irregularly. Learning until 21 days are complete."
        ),
        schema={p.Required("car", description="Name or car tag"): CAR},
        annotations=READ,
        handler=get_usage,
    ),
    Spec(
        name="get_plan",
        title="Get charge plan",
        description=(
            "The car's charges for the next week, its forecast charge level and the hard limits behind them. "
            "In Passive mode Chargekeeper only plans: shadow compares each day's planned charges with what the car "
            "did at home, and readiness says how the plan would have done over the logged days. In Active mode it "
            "also charges the car to the plan; commands_today counts the Tesla commands against the daily budget. "
            "Times are local; costs are in the tariff's currency."
        ),
        schema={p.Required("car", description="Name or car tag"): CAR},
        annotations=READ,
        handler=get_plan,
    ),
    Spec(
        name="explain_plan",
        title="Explain charge plan",
        description="Why the car's plan is what it is, step by step. The same text the dashboard shows.",
        schema={p.Required("car", description="Name or car tag"): CAR},
        annotations=READ,
        handler=explain_plan,
    ),
    Spec(
        name="set_settings",
        title="Set planner settings",
        description=(
            "Change the hard limits the plan keeps. Each setting left out keeps its value; reset first returns "
            "every setting to the chemistry's defaults. Keep reserve floor <= band low < band high. The readiness "
            "margin is the day of use the car stays ready for: a p75, p90 or p95 day."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Optional("reset", default=False, description="Return to the defaults first"): bool,
            p.Optional("reserve_floor", description="The level never planned below, in %"): PERCENT,
            p.Optional("band_low", description="Bottom of the health band, in %"): PERCENT,
            p.Optional("band_high", description="Top of the health band, in %"): PERCENT,
            p.Optional("readiness_percentile", description="75, 90 or 95"): p.All(p.Coerce(int), p.In([75, 90, 95])),
            p.Optional("calibration", description="A weekly full charge, for LFP"): bool,
            p.Optional("ready_before_minutes", description="How long before a need the car is ready"): p.All(
                p.Coerce(int), p.Range(min=0, max=240)
            ),
            p.Optional("solar", description="Charge from spare solar"): bool,
            p.Optional("solar_start_w", description="Spare solar that starts a charge, in W"): p.All(
                p.Coerce(float), p.Range(min=0, max=10000)
            ),
            p.Optional("solar_start_minutes", description="How long spare solar stays above it first"): p.All(
                p.Coerce(int), p.Range(min=0, max=60)
            ),
            p.Optional("solar_import_w", description="Grid import allowed at the lowest current, in W"): p.All(
                p.Coerce(float), p.Range(min=0, max=2000)
            ),
            p.Optional("solar_margin", description="How far the forecast must beat a need to wait for sun, in %"): (
                p.All(p.Coerce(float), p.Range(min=0, max=100))
            ),
        },
        annotations=CHANGE,
        handler=set_settings,
    ),
    Spec(
        name="get_solar",
        title="Get solar",
        description=(
            "Where the car's solar forecast comes from, the surplus it gives each hour (production less what the "
            "house uses), the grid export now, and since when spare solar has been high enough to start or too low."
        ),
        schema={p.Required("car", description="Name or car tag"): CAR},
        annotations=READ,
        handler=get_solar,
    ),
    Spec(
        name="set_charger",
        title="Set charger entities",
        description=(
            "Map the charger's entities and the home's grid export after the car was added, such as a Zaptec "
            "installation's available current that appeared later. A role left out keeps its entity; null unmaps it. "
            "The car reloads; its own entities and its data stay."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Optional("wall_energy", description="The charger's energy meter sensor, in kWh"): p.Any(None, str),
            p.Optional("current_control", description="A number that sets the charging current in A"): p.Any(None, str),
            p.Optional("charger_switch", description="The charger's charging switch"): p.Any(None, str),
            p.Optional(
                "grid_export", description="A sensor of power to the grid in W, positive while exporting"
            ): p.Any(None, str),
        },
        annotations=CHANGE,
        handler=set_charger,
    ),
    Spec(
        name="set_solar",
        title="Set solar forecast",
        description=(
            "Take the solar forecast from production forecast integration entries, such as one Forecast.Solar entry "
            "per roof face, added up. Without them, a weather entity's cloud cover scales the surplus seen on clear "
            "days. Spare solar is only followed once a grid export sensor is mapped, here or when the car is added."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Required("forecast", description="Config entry ids of solar forecast integrations"): [str],
            p.Optional("weather", description="A weather entity, such as weather.home"): p.Any(None, str),
            p.Optional("grid_export", description="A sensor of power to the grid in W, positive while exporting"): str,
        },
        annotations=CHANGE,
        handler=set_solar,
    ),
    Spec(
        name="list_needs",
        title="List needs",
        description=(
            "The levels the car must reach for the next two weeks: from events with the car tag in the watched "
            "calendars, and the needs added with add_need. Each says why its level. Tagged events that give no need "
            "come back as ignored."
        ),
        schema={p.Required("car", description="Name or car tag"): CAR},
        annotations=READ,
        handler=list_needs,
    ),
    Spec(
        name="set_calendars",
        title="Set watched calendars",
        description=(
            "The calendars whose events with the car tag (#tessi, #tessi 80%, #tessi 250km) are needs. "
            "Replaces the list; an empty list watches none."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Required("calendars", description="Calendar entity ids, such as calendar.family"): [str],
        },
        annotations=CHANGE,
        handler=set_calendars,
    ),
    Spec(
        name="add_need",
        title="Add a need",
        description=(
            "The car must reach a level by a time: give the level, or the trip in km, or neither for a full battery. "
            "The car is ready the ready-before time earlier. Says if it replaces this week's calibration charge."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Required("at", description="When the car leaves, ISO 8601, local time if no offset"): WHEN,
            p.Optional("level", description="Level in percent"): PERCENT,
            p.Optional("km", description="The whole trip in km"): p.All(p.Coerce(float), p.Range(min=0, max=2000)),
            p.Optional("label", description="What the need is for"): p.All(str, p.Length(min=1, max=100)),
        },
        annotations=ToolAnnotations(destructive=False, idempotent=False, open_world=False),
        handler=add_need,
    ),
    Spec(
        name="remove_need",
        title="Remove a need",
        description=(
            "Remove a need added with add_need, by its id from list_needs. Calendar needs change in the calendar."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Required("id", description="The need's id"): p.All(str, p.Length(min=1)),
        },
        annotations=ToolAnnotations(destructive=True, idempotent=True, open_world=False),
        handler=remove_need,
    ),
)


SPECS += (
    Spec(
        name="set_mode",
        title="Set mode",
        description=(
            "Switch the car between passive (Chargekeeper only plans) and active (it sets the charge limit and "
            "starts and stops charging to the plan, never waking the car). Switching to active first returns "
            "confirm_needed with a question: ask the Owner it word for word, and call again with confirm only "
            "when they agree. Switching to passive lets the car charge again if Active mode paused it."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Required("mode"): p.In([mode.value for mode in Mode]),
            p.Optional("confirm", default=False, description="The Owner agreed to the question"): bool,
        },
        annotations=CHANGE,
        handler=set_mode,
    ),
    Spec(
        name="charge_now",
        title="Charge now",
        description=(
            "Active mode only: charge now to a level, by default the top of the health band. It ends when the car "
            "reaches the level or is unplugged, then the plan takes over. cancel stops it early."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Optional("level", description="Level in percent"): p.All(
                p.Coerce(float), p.Range(min=MIN_LIMIT, max=100)
            ),
            p.Optional("cancel", default=False, description="Stop charging now and follow the plan"): bool,
        },
        annotations=ToolAnnotations(destructive=False, idempotent=False, open_world=False),
        handler=charge_now,
    ),
    Spec(
        name="set_notify",
        title="Set notifications",
        description=(
            "Tell the Owner through a notify service, such as notify.mobile_app_pixel: a reminder to plug in 3 hours "
            "before a charge, an ambiguous calendar tag, two cars on one charger, and when the car is ready for "
            "Active mode. Leave out service to stop notifications."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Optional("service", description="The notify service"): p.All(str, p.Length(min=1)),
        },
        annotations=CHANGE,
        handler=set_notify,
    ),
    Spec(
        name="snooze_notice",
        title="Snooze a notice",
        description="Send a notice again in an hour, if it still holds then. The notice is its key, such as plug-x.",
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Required("notice", description="The notice's key"): p.All(str, p.Length(min=1)),
        },
        annotations=ToolAnnotations(destructive=False, idempotent=True, open_world=False),
        handler=snooze_notice,
    ),
    Spec(
        name="skip_need",
        title="Not driving",
        description=(
            "The car will not drive for one need, so the plan leaves out its charge. The need is its key from "
            "get_plan's needs, such as departure-2026-12-07. undo puts a skipped need back."
        ),
        schema={
            p.Required("car", description="Name or car tag"): CAR,
            p.Required("need", description="The need's key"): p.All(str, p.Length(min=1)),
            p.Optional("undo", default=False, description="Put the need back"): bool,
        },
        annotations=ToolAnnotations(destructive=False, idempotent=False, open_world=False),
        handler=skip_need,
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
