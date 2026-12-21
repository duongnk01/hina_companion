"""Kiosk 3D module initialization and neonplan3d dispatcher relay."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from ..const import DOMAIN, EVENT_KIOSK3D_UPDATED
from .filter import NEONPLAN3D_SIGNAL_BUILDING_UPDATED
from .store import Kiosk3dStoreManager
from .websocket import KIOSK3D_WS_COMMANDS, async_register_kiosk3d_commands

__all__ = [
    "KIOSK3D_WS_COMMANDS",
    "Kiosk3dStoreManager",
    "async_setup_kiosk3d",
    "async_unload_kiosk3d",
]


async def async_setup_kiosk3d(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Initialize Kiosk 3D store, WebSocket commands, and neonplan3d update relay."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    manager = Kiosk3dStoreManager(hass)
    await manager.async_load()
    domain_data["kiosk3d_manager"] = manager

    async_register_kiosk3d_commands(hass)

    def _on_building_updated(*args: Any) -> None:
        # neonplan3d emits (revision,) or (revision, plan_id) depending on version.
        revision = 0
        plan_id = "main"
        if len(args) >= 1:
            try:
                revision = int(args[0] or 0)
            except (TypeError, ValueError):
                revision = 0
        if len(args) >= 2 and args[1]:
            plan_id = str(args[1]).strip().lower() or "main"
        bus = getattr(hass, "bus", None)
        if bus is not None and hasattr(bus, "async_fire"):
            bus.async_fire(
                EVENT_KIOSK3D_UPDATED,
                {
                    "action": "building_updated",
                    "plan_id": plan_id,
                    "revision": revision,
                },
            )

    unsub = async_dispatcher_connect(
        hass, NEONPLAN3D_SIGNAL_BUILDING_UPDATED, _on_building_updated
    )
    domain_data["kiosk3d_unsub"] = unsub


async def async_unload_kiosk3d(hass: HomeAssistant) -> None:
    """Clean up Kiosk 3D dispatcher subscriptions."""
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict):
        return
    unsub = domain_data.pop("kiosk3d_unsub", None)
    if callable(unsub):
        unsub()
    domain_data.pop("kiosk3d_manager", None)
