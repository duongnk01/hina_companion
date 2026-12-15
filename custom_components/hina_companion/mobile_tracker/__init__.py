"""Mobile tracker setup and auth-lifecycle cleanup for Hina Companion."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback

from ..const import (
    DOMAIN,
    EVENT_AUTH_UPDATED,
    MOBILE_TRACKER_HTTP_VIEW_REGISTERED_KEY,
)
from .http_view import HinaMobileTrackerUpdateView
from .store import MobileTrackerStoreManager
from .websocket import MOBILE_TRACKER_WS_COMMANDS, async_register_mobile_tracker_commands

__all__ = [
    "MOBILE_TRACKER_WS_COMMANDS",
    "MobileTrackerStoreManager",
    "async_setup_mobile_tracker",
    "async_unload_mobile_tracker",
]


async def async_setup_mobile_tracker(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Initialize mobile tracker store, HTTP update view, WS commands, and auth cleanup listener."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    manager = MobileTrackerStoreManager(hass, entry)
    await manager.async_load()
    domain_data["mobile_tracker_manager"] = manager

    if not hass.data.get(MOBILE_TRACKER_HTTP_VIEW_REGISTERED_KEY):
        http_component = getattr(hass, "http", None)
        if http_component is not None:
            http_component.register_view(HinaMobileTrackerUpdateView())
            hass.data[MOBILE_TRACKER_HTTP_VIEW_REGISTERED_KEY] = True

    async_register_mobile_tracker_commands(hass)

    @callback
    def _on_auth_updated(event: Event) -> None:
        data = event.data if isinstance(event.data, dict) else {}
        action = str(data.get("action") or "").strip()
        account_id = data.get("account_id")
        session_id = data.get("session_id")
        if action == "account_deleted" and isinstance(account_id, str) and account_id.strip():
            hass.async_create_task(manager.async_unregister_by_account(account_id))
        elif action == "session_revoked" and isinstance(session_id, str) and session_id.strip():
            hass.async_create_task(manager.async_unregister_by_session(session_id))

    unsub = hass.bus.async_listen(EVENT_AUTH_UPDATED, _on_auth_updated)
    domain_data["mobile_tracker_auth_unsub"] = unsub


async def async_unload_mobile_tracker(hass: HomeAssistant) -> None:
    """Unsubscribe auth listeners for mobile tracker."""
    domain_data = hass.data.get(DOMAIN)
    if isinstance(domain_data, dict):
        unsub = domain_data.pop("mobile_tracker_auth_unsub", None)
        if callable(unsub):
            unsub()
