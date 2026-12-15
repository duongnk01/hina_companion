"""Virtual IR/RF remotes management for Hina Companion."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from ..const import DOMAIN, PLATFORMS
from .store import RemoteStoreManager
from .websocket import REMOTES_WS_COMMANDS, async_register_remotes_commands

__all__ = [
    "REMOTES_WS_COMMANDS",
    "RemoteStoreManager",
    "async_register_remotes_commands",
    "async_setup_remotes",
]


async def async_setup_remotes(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    forward_platforms: bool = True,
) -> None:
    """Set up persistent virtual IR/RF remotes manager, WS commands, and entity platforms."""
    manager = RemoteStoreManager(hass, entry)
    await manager.async_load()
    hass.data.setdefault(DOMAIN, {})["remotes_manager"] = manager

    async_register_remotes_commands(hass)
    if forward_platforms:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
