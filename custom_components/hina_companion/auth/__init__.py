"""Sora Family internal authentication & permission module."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from ..const import AUTH_OTP_HTTP_VIEW_REGISTERED_KEY, DOMAIN
from .http_view import HinaAuthExchangeOtpView
from .scope_analyzer import ScopeAnalyzer
from .store import SoraAuthStoreManager
from .websocket import AUTH_WS_COMMANDS, async_register_auth_commands

__all__ = [
    "AUTH_WS_COMMANDS",
    "async_setup_auth",
    "async_unload_auth",
]


async def async_setup_auth(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Initialize Sora Family auth store, HTTP OTP view, and WS commands."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    auth_manager = SoraAuthStoreManager(hass)
    await auth_manager.async_load()
    domain_data["auth_manager"] = auth_manager
    domain_data["scope_analyzer"] = ScopeAnalyzer(hass)

    if not hass.data.get(AUTH_OTP_HTTP_VIEW_REGISTERED_KEY):
        http_component = getattr(hass, "http", None)
        if http_component is not None:
            http_component.register_view(HinaAuthExchangeOtpView())
            hass.data[AUTH_OTP_HTTP_VIEW_REGISTERED_KEY] = True

    async_register_auth_commands(hass)


async def async_unload_auth(hass: HomeAssistant) -> None:
    """Unload auth module resources."""
    return None
