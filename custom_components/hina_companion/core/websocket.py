"""Core WebSocket commands for Hina Companion."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..const import API_VERSION, DOMAIN, VERSION
from ..ir_db.catalog import IrDbCatalog
from .storage import async_get_home_signature, get_capabilities, get_home_name

WS_TYPE_INFO = f"{DOMAIN}/info"
CORE_WS_COMMANDS = (WS_TYPE_INFO,)


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_INFO})
@websocket_api.async_response
async def ws_hina_companion_info(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return Hina Companion integration metadata, home signature, and capabilities."""
    home_signature = await async_get_home_signature(hass)
    domain_data = hass.data.get(DOMAIN)
    ir_db_catalog = (
        domain_data.get("ir_db_catalog") if isinstance(domain_data, dict) else None
    )
    ir_db_capability = (
        await ir_db_catalog.async_get_capability()
        if isinstance(ir_db_catalog, IrDbCatalog)
        else None
    )
    push_store = domain_data.get("push_store") if isinstance(domain_data, dict) else None
    fcm_configured = bool(getattr(push_store, "is_fcm_configured", False))
    connection.send_result(
        msg["id"],
        {
            "version": VERSION,
            "api_version": API_VERSION,
            "home_signature": home_signature,
            "home_name": get_home_name(hass),
            "capabilities": get_capabilities(
                ir_db_capability=ir_db_capability,
                fcm_configured=fcm_configured,
            ),
        },
    )


def async_register_core_commands(hass: HomeAssistant) -> None:
    """Register core WebSocket commands with Home Assistant."""
    websocket_api.async_register_command(hass, ws_hina_companion_info)
