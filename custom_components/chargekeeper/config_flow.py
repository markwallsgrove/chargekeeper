"""Add a car: pick its Tesla Fleet device or map its entities, then the charger's, then name the car.

Reconfigure picks the charger's entities again, such as a charger set up after the car.
Each step stays short enough to fit the dialog: Home Assistant does not always scroll a long form.
"""

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import (
    BooleanSelector,
    DeviceSelector,
    DeviceSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
)
import probatio as p

from . import service
from .chemistry import Chemistry, ChemistrySource, detect
from .const import (
    CHARGER_ROLES,
    CONF_CAPACITY,
    CONF_CHEMISTRY,
    CONF_DEVICE,
    CONF_ENABLE,
    CONF_NAME,
    DOMAIN,
    MAX_CAPACITY_KWH,
    MIN_CAPACITY_KWH,
    REQUIRED_ROLES,
    ROLE_DOMAINS,
    Role,
)
from .mapping import TESLA_DOMAIN, tesla_entities, tesla_vin, zaptec_entities

CAR_ROLES = tuple(role for role in Role if role not in CHARGER_ROLES)


def _entity_field(role: Role, suggested: str | None = None) -> tuple[p.Marker, EntitySelector]:
    """A form field that picks the entity for a role."""
    marker = p.Required if role in REQUIRED_ROLES else p.Optional
    return (
        marker(role.value, description={"suggested_value": suggested}),
        EntitySelector(EntitySelectorConfig(domain=ROLE_DOMAINS[role])),
    )


class ChargekeeperConfigFlow(ConfigFlow, domain=DOMAIN):
    """One flow per car."""

    VERSION = 1
    MINOR_VERSION = 3

    def __init__(self) -> None:
        """Start with nothing mapped."""
        self._entities: dict[Role, str] = {}
        self._detected: Chemistry | None = None
        self._name: str | None = None
        self._data: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick how to find the car's entities."""
        return self.async_show_menu(step_id="user", menu_options=["tesla", "manual"])

    async def async_step_tesla(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the car's Tesla Fleet device."""
        errors: dict[str, str] = {}
        if user_input is not None:
            device = dr.async_get(self.hass).async_get(user_input[CONF_DEVICE])
            if not isinstance(device, dr.DeviceEntry) or (vin := tesla_vin(device)) is None:
                errors[CONF_DEVICE] = "not_a_car"
            else:
                entities = tesla_entities(self.hass, vin)
                if entities.keys() >= REQUIRED_ROLES:
                    await self.async_set_unique_id(vin)
                    self._abort_if_unique_id_configured()
                    if service.mapped_level_taken(self.hass, entities):
                        return self.async_abort(reason="already_configured")
                    self._entities = entities
                    self._detected = detect(vin)
                    self._name = device.name_by_user or device.name
                    return await self.async_step_charger()
                errors[CONF_DEVICE] = "missing_entities"
        schema = {p.Required(CONF_DEVICE): DeviceSelector(DeviceSelectorConfig(integration=TESLA_DOMAIN))}
        return self.async_show_form(step_id="tesla", data_schema=p.Schema(schema), errors=errors)

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Map the car's entities by hand."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entities = _picked(user_input, CAR_ROLES)
            if len(set(entities.values())) < len(entities):
                errors["base"] = "entity_reused"
            elif service.mapped_level_taken(self.hass, entities):
                return self.async_abort(reason="already_configured")
            else:
                self._entities = entities
                return await self.async_step_charger()
        schema = dict(_entity_field(role) for role in CAR_ROLES)
        return self.async_show_form(step_id="manual", data_schema=p.Schema(schema), errors=errors)

    async def async_step_charger(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the charger's entities and the home's grid export, if the Owner has them."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entities = self._entities | _picked(user_input, CHARGER_ROLES)
            if len(set(entities.values())) < len(entities):
                errors["base"] = "entity_reused"
            else:
                self._entities = entities
                return await self.async_step_car()
        charger = zaptec_entities(self.hass)
        schema = dict(_entity_field(role, charger.get(role)) for role in CHARGER_ROLES)
        return self.async_show_form(step_id="charger", data_schema=p.Schema(schema), errors=errors)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the charger's entities and the grid export again. Zaptec suggests the roles left empty."""
        car = service.Car.from_entry(self._get_reconfigure_entry())
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                service.set_charger(self.hass, car, _picked(user_input, CHARGER_ROLES))
            except service.ChargekeeperError as err:
                errors["base"] = err.key
            else:
                return self.async_abort(reason="reconfigure_successful")
        suggested = zaptec_entities(self.hass) | {
            role: car.entities[role] for role in CHARGER_ROLES if role in car.entities
        }
        schema = dict(_entity_field(role, suggested.get(role)) for role in CHARGER_ROLES)
        return self.async_show_form(step_id="reconfigure", data_schema=p.Schema(schema), errors=errors)

    async def async_step_car(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Name the car, give its usable capacity and confirm the chemistry."""
        errors: dict[str, str] = {}
        if user_input is not None:
            name: str = user_input[CONF_NAME].strip()
            if not name or not service.gives_tag(name):
                errors[CONF_NAME] = "name_empty"
            elif service.tag_taken(self.hass, name):
                errors[CONF_NAME] = "tag_taken"
            else:
                chemistry = Chemistry(user_input[CONF_CHEMISTRY])
                self._data = service.car_data(
                    name=name,
                    usable_capacity_kwh=float(user_input[CONF_CAPACITY]),
                    chemistry=chemistry,
                    chemistry_source=ChemistrySource.VIN if chemistry is self._detected else ChemistrySource.OWNER,
                    entities=self._entities,
                )
                return await self.async_step_enable()
        chemistry_marker = (
            p.Required(CONF_CHEMISTRY)
            if self._detected is None
            else p.Required(CONF_CHEMISTRY, default=self._detected.value)
        )
        schema = {
            p.Required(CONF_NAME, description={"suggested_value": self._name}): TextSelector(),
            p.Required(CONF_CAPACITY): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_CAPACITY_KWH,
                    max=MAX_CAPACITY_KWH,
                    step=0.1,
                    unit_of_measurement="kWh",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            chemistry_marker: SelectSelector(
                SelectSelectorConfig(options=[c.value for c in Chemistry], translation_key=CONF_CHEMISTRY)
            ),
        }
        return self.async_show_form(step_id="car", data_schema=p.Schema(schema), errors=errors)

    async def async_step_enable(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Offer to enable the entities Home Assistant has disabled, such as the odometer."""
        disabled = service.enableable_entities(self.hass, list(self._entities.values()))
        if not disabled:
            return self._create()
        if user_input is not None:
            if user_input[CONF_ENABLE]:
                for entity_id in disabled:
                    service.enable(self.hass, entity_id)
            return self._create()
        return self.async_show_form(
            step_id="enable",
            data_schema=p.Schema({p.Required(CONF_ENABLE, default=True): BooleanSelector()}),
            description_placeholders={"entities": "\n".join(f"- {entity_id}" for entity_id in disabled)},
        )

    def _create(self) -> ConfigFlowResult:
        return self.async_create_entry(title=self._data[CONF_NAME], data=self._data)


def _picked(user_input: Mapping[str, Any], roles: tuple[Role, ...]) -> dict[Role, str]:
    """The entities the Owner picked for these roles."""
    return {role: user_input[role.value] for role in roles if user_input.get(role.value)}
