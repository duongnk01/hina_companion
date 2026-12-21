"""The Hina Companion integration."""

from __future__ import annotations

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .auth import AUTH_WS_COMMANDS, async_setup_auth, async_unload_auth
from .cloud_sync import CLOUD_SYNC_WS_COMMANDS, async_setup_cloud_sync
from .const import DOMAIN, PLATFORMS
from .core.websocket import CORE_WS_COMMANDS, async_register_core_commands
from .ir_db import (
    IR_DB_WS_COMMANDS,
    IrDbCatalog,
    async_register_ir_db_commands,
    async_register_ir_db_http_views,
)
from .kiosk3d import KIOSK3D_WS_COMMANDS, async_setup_kiosk3d, async_unload_kiosk3d
from .mobile_tracker import (
    MOBILE_TRACKER_WS_COMMANDS,
    MobileTrackerStoreManager,
    async_setup_mobile_tracker,
    async_unload_mobile_tracker,
)
from .panel import async_register_companion_panel, async_unregister_companion_panel
from .push import PUSH_WS_COMMANDS, async_setup_push, async_unload_push
from .remotes import REMOTES_WS_COMMANDS, RemoteStoreManager, async_setup_remotes


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Hina Companion from a config entry."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    domain_data["ir_db_catalog"] = IrDbCatalog(hass)

    async_register_core_commands(hass)
    await async_setup_cloud_sync(hass, entry)
    async_register_ir_db_commands(hass)
    await async_register_ir_db_http_views(hass)
    await async_setup_remotes(hass, entry, forward_platforms=False)
    await async_setup_auth(hass, entry)
    await async_setup_kiosk3d(hass, entry)
    await async_setup_push(hass, entry)
    await async_setup_mobile_tracker(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_register_companion_panel(hass)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload Hina Companion config entry and unregister platforms & WebSocket commands."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await async_unregister_companion_panel(hass)
        await async_unload_mobile_tracker(hass)
        await async_unload_push(hass)
        await async_unload_kiosk3d(hass)
        await async_unload_auth(hass)
        hass.data.pop(DOMAIN, None)

        ws_handlers = hass.data.get(websocket_api.DOMAIN)
        if isinstance(ws_handlers, dict):
            for cmd in (
                *CORE_WS_COMMANDS,
                *CLOUD_SYNC_WS_COMMANDS,
                *IR_DB_WS_COMMANDS,
                *REMOTES_WS_COMMANDS,
                *AUTH_WS_COMMANDS,
                *KIOSK3D_WS_COMMANDS,
                *PUSH_WS_COMMANDS,
                *MOBILE_TRACKER_WS_COMMANDS,
            ):
                ws_handlers.pop(cmd, None)

    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    device_entry: DeviceEntry,
) -> bool:
    """Allow users to delete Hina Companion virtual remote or mobile tracker devices from HA UI."""
    domain_data = hass.data.get(DOMAIN)
    manager = (
        domain_data.get("remotes_manager") if isinstance(domain_data, dict) else None
    )
    if isinstance(manager, RemoteStoreManager):
        await manager.async_remove_by_device_id(device_entry.id)
    tracker_manager = (
        domain_data.get("mobile_tracker_manager") if isinstance(domain_data, dict) else None
    )
    if isinstance(tracker_manager, MobileTrackerStoreManager):
        await tracker_manager.async_remove_by_device_id(device_entry.id)
    return True
