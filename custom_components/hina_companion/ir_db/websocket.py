"""WebSocket commands for Hina Companion IR database."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..const import DOMAIN
from .catalog import IrDbCatalog

WS_TYPE_IR_DB_INDEX = f"{DOMAIN}/ir_db/index"
WS_TYPE_IR_DB_MATCH = f"{DOMAIN}/ir_db/match"
IR_DB_WS_COMMANDS = (WS_TYPE_IR_DB_INDEX, WS_TYPE_IR_DB_MATCH)


def _get_ir_db_catalog(hass: HomeAssistant) -> IrDbCatalog | None:
    """Return the active IrDbCatalog from hass.data if loaded."""
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict):
        return None
    catalog = domain_data.get("ir_db_catalog")
    return catalog if isinstance(catalog, IrDbCatalog) else None


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_IR_DB_INDEX})
@websocket_api.async_response
async def ws_ir_db_index(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the current IR database index metadata and RF-capable model list."""
    catalog = _get_ir_db_catalog(hass)
    if catalog is None:
        connection.send_error(msg["id"], "not_loaded", "Hina Companion is not loaded.")
        return

    payload = await catalog.async_get_index_payload()
    connection.send_result(msg["id"], payload)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_IR_DB_MATCH,
        vol.Optional("blaster_remote_entity_id"): vol.Any(None, str),
        vol.Optional("blaster_integration"): vol.Any(None, str),
        vol.Optional("device_key"): vol.Any(None, str),
        vol.Optional("commands", default=[]): list,
        vol.Optional("raw_codes", default=[]): list,
        vol.Optional("category"): vol.Any(None, str),
        vol.Optional("limit", default=5): int,
    }
)
@websocket_api.async_response
async def ws_ir_db_match(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Match learned IR commands against precomputed Hina Companion IR DB fingerprints."""
    catalog = _get_ir_db_catalog(hass)
    if catalog is None:
        connection.send_error(msg["id"], "not_loaded", "Hina Companion is not loaded.")
        return

    payload = await catalog.async_match_learned_ir(
        blaster_remote_entity_id=msg.get("blaster_remote_entity_id"),
        blaster_integration=msg.get("blaster_integration"),
        device_key=msg.get("device_key"),
        commands=msg.get("commands"),
        raw_codes=msg.get("raw_codes"),
        category=msg.get("category"),
        limit=msg.get("limit", 5),
    )
    connection.send_result(msg["id"], payload)


def async_register_ir_db_commands(hass: HomeAssistant) -> None:
    """Register IR database WebSocket commands with Home Assistant."""
    websocket_api.async_register_command(hass, ws_ir_db_index)
    websocket_api.async_register_command(hass, ws_ir_db_match)
