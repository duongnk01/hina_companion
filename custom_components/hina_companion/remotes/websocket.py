"""WebSocket API commands for Hina Companion virtual IR/RF remotes."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..const import DOMAIN
from .store import RemoteStoreManager, RemoteValidationError

WS_TYPE_REMOTES_CREATE = f"{DOMAIN}/remotes/create"
WS_TYPE_REMOTES_LIST = f"{DOMAIN}/remotes/list"
WS_TYPE_REMOTES_GET = f"{DOMAIN}/remotes/get"
WS_TYPE_REMOTES_DELETE = f"{DOMAIN}/remotes/delete"

REMOTES_WS_COMMANDS = (
    WS_TYPE_REMOTES_CREATE,
    WS_TYPE_REMOTES_LIST,
    WS_TYPE_REMOTES_GET,
    WS_TYPE_REMOTES_DELETE,
)

_require_admin = getattr(websocket_api, "require_admin", lambda fn: fn)


def _get_remotes_manager(hass: HomeAssistant) -> RemoteStoreManager | None:
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict):
        return None
    mgr = domain_data.get("remotes_manager")
    return mgr if isinstance(mgr, RemoteStoreManager) else None


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_REMOTES_CREATE,
        vol.Required("name"): str,
        vol.Required("category"): str,
        vol.Required("signal_type"): str,
        vol.Required("blaster_remote_entity_id"): str,
        vol.Required("commands"): dict,
        vol.Optional("source", default="custom_learn"): str,
        vol.Optional("blaster_device_id"): vol.Any(None, str),
        vol.Optional("blaster_integration"): vol.Any(None, str),
        vol.Optional("area_id"): vol.Any(None, str),
        vol.Optional("brand_id"): vol.Any(None, str),
        vol.Optional("brand"): vol.Any(None, str),
        vol.Optional("profile_id"): vol.Any(None, str),
        vol.Optional("climate"): vol.Any(None, dict),
        vol.Optional("buttons"): vol.Any(None, list),
    }
)
@websocket_api.async_response
async def ws_remotes_create(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Create a persistent virtual IR/RF remote device and entities."""
    manager = _get_remotes_manager(hass)
    if manager is None:
        connection.send_error(
            msg["id"], "not_loaded", "Hina Companion remotes module is not loaded."
        )
        return

    try:
        summary = await manager.async_create_remote(msg)
    except RemoteValidationError as err:
        connection.send_error(msg["id"], "invalid_format", str(err))
        return

    connection.send_result(msg["id"], summary)


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_REMOTES_LIST})
@websocket_api.async_response
async def ws_remotes_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List all virtual IR/RF remote devices managed by Hina Companion."""
    manager = _get_remotes_manager(hass)
    if manager is None:
        connection.send_error(
            msg["id"], "not_loaded", "Hina Companion remotes module is not loaded."
        )
        return

    remotes = [manager.to_summary(record) for record in manager.list_remotes()]
    connection.send_result(msg["id"], {"remotes": remotes})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_REMOTES_GET,
        vol.Required("remote_id"): str,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_remotes_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return full stored details for a single virtual IR/RF remote."""
    manager = _get_remotes_manager(hass)
    if manager is None:
        connection.send_error(
            msg["id"], "not_loaded", "Hina Companion remotes module is not loaded."
        )
        return

    remote_id = msg["remote_id"].strip()
    record = manager.get_remote(remote_id)
    if record is None:
        connection.send_error(
            msg["id"], "not_found", f"Remote '{remote_id}' not found."
        )
        return

    summary = manager.to_summary(record)
    connection.send_result(
        msg["id"],
        {
            **record,
            "ha_device_id": summary.get("ha_device_id"),
            "entity_ids": summary.get("entity_ids", []),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_REMOTES_DELETE,
        vol.Required("remote_id"): str,
    }
)
@websocket_api.async_response
async def ws_remotes_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete a virtual IR/RF remote device and remove its entities."""
    manager = _get_remotes_manager(hass)
    if manager is None:
        connection.send_error(
            msg["id"], "not_loaded", "Hina Companion remotes module is not loaded."
        )
        return

    try:
        deleted = await manager.async_delete_remote(msg["remote_id"])
    except RemoteValidationError as err:
        connection.send_error(msg["id"], "invalid_remote_id", str(err))
        return

    connection.send_result(
        msg["id"],
        {"deleted": deleted, "remote_id": msg["remote_id"].strip()},
    )


def async_register_remotes_commands(hass: HomeAssistant) -> None:
    """Register Hina Companion virtual remotes WebSocket commands."""
    websocket_api.async_register_command(hass, ws_remotes_create)
    websocket_api.async_register_command(hass, ws_remotes_list)
    websocket_api.async_register_command(hass, ws_remotes_get)
    websocket_api.async_register_command(hass, ws_remotes_delete)
