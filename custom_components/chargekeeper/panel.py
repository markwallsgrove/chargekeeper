"""The dashboard panel. It calls the LLM tools over the websocket, so the UI and MCP share one service layer."""

from pathlib import Path
from typing import Any

from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http.server import StaticPathConfig
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.decorators import require_admin, websocket_command
from homeassistant.core import HomeAssistant, callback
import probatio as p

from . import service
from .const import DOMAIN, VERSION
from .tools import SPECS

URL_BASE = f"/{DOMAIN}_static"
FRONTEND = Path(__file__).parent / "frontend"
WEBCOMPONENT = "chargekeeper-panel"
TOOLS = {spec.name: spec for spec in SPECS}


async def async_register(hass: HomeAssistant) -> None:
    """Serve the panel's files, add it to the sidebar for admins and register the websocket command."""
    await hass.http.async_register_static_paths([StaticPathConfig(URL_BASE, str(FRONTEND), cache_headers=False)])
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=DOMAIN,
        webcomponent_name=WEBCOMPONENT,
        sidebar_title="Chargekeeper",
        sidebar_icon="mdi:car-electric",
        # The version busts the browser's cache after an update.
        module_url=f"{URL_BASE}/{WEBCOMPONENT}.js?v={VERSION}",
        require_admin=True,
    )
    websocket_api.async_register_command(hass, ws_tool)


@websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/tool",
        p.Required("tool"): p.In(list(TOOLS)),
        p.Optional("args", default={}): dict,
    }
)
@require_admin
@callback
def ws_tool(hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]) -> None:
    """Run one tool, with the same checks as over MCP."""
    spec = TOOLS[msg["tool"]]
    try:
        data = p.Schema(spec.schema)(msg["args"])
    except p.Invalid as err:
        connection.send_error(msg["id"], "invalid_input", str(err))
        return
    try:
        connection.send_result(msg["id"], spec.handler(hass, data))
    except service.ChargekeeperError as err:
        connection.send_error(msg["id"], err.key, err.message)
