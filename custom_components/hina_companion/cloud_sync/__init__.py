"""Hina Companion 2-tier realtime Cloud Sync module."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from ..const import DOMAIN
from .store import CloudSyncStoreManager
from .websocket import CLOUD_SYNC_WS_COMMANDS, async_register_cloud_sync_commands

__all__ = [
    "CLOUD_SYNC_WS_COMMANDS",
    "CloudSyncStoreManager",
    "async_setup_cloud_sync",
]


async def async_setup_cloud_sync(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Initialize Cloud Sync storage manager and register WebSocket commands."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    domain_data["cloud_sync_manager"] = CloudSyncStoreManager(hass)
    async_register_cloud_sync_commands(hass)
