"""Home Assistant service registration for Hina Companion push notifications."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall

from ..const import DOMAIN, PUSH_SERVICE_SEND
from .alert_engine import PushAlertEngine

SEND_PUSH_SCHEMA = vol.Schema(
    {
        vol.Optional("alert_group"): str,
        vol.Optional("error_code"): str,
        vol.Optional("error_detail", default=""): str,
        vol.Optional("alert_type"): str,
        vol.Optional("title", default=""): str,
        vol.Optional("body", default=""): str,
        vol.Optional("message", default=""): str,
        vol.Optional("priority"): vol.In(["normal", "high", "critical"]),
        vol.Optional("target"): vol.In(["all_devices", "admins_only"]),
        vol.Optional("scope", default="auto"): vol.In(["auto", "all_users", "room_scoped"]),
        vol.Optional("ha_device_id", default=""): str,
        vol.Optional("entity_id", default=""): str,
        vol.Optional("device_id"): str,
        vol.Optional("ha_user_id"): str,
        vol.Optional("family_account_id"): str,
        vol.Optional("sora_account_id"): str,
    }
)


def async_register_push_service(hass: HomeAssistant, engine: PushAlertEngine) -> None:
    """Register `{DOMAIN}.send_push` service for HA automations and testing."""
    services = getattr(hass, "services", None)
    if services is None:
        return

    async def _handle_send_push(call: ServiceCall) -> None:
        data = call.data or {}
        raw_error_code = data.get("error_code")
        raw_alert_type = data.get("alert_type")
        raw_group = data.get("alert_group")
        priority = data.get("priority")
        body_text = str(data.get("body") or data.get("message") or "")
        if raw_error_code is not None and str(raw_error_code).strip():
            error_code = str(raw_error_code).strip()
        elif raw_alert_type is not None and str(raw_alert_type).strip():
            error_code = str(raw_alert_type).strip()
        elif priority is not None or (data.get("message") and not data.get("body")):
            error_code = "custom"
        else:
            error_code = "safety"
        await engine.async_send_custom_push(
            alert_group=str(raw_group).strip() if raw_group else None,
            error_code=error_code,
            error_detail=str(data.get("error_detail") or ""),
            alert_type=error_code,
            title=str(data.get("title") or ""),
            body=body_text,
            ha_device_id=str(data.get("ha_device_id") or ""),
            entity_id=str(data.get("entity_id") or ""),
            target_device_id=data.get("device_id"),
            ha_user_id=data.get("ha_user_id"),
            sora_account_id=data.get("family_account_id") or data.get("sora_account_id"),
            priority=priority,
            target=data.get("target"),
            scope=data.get("scope", "auto"),
        )

    services.async_register(
        DOMAIN,
        PUSH_SERVICE_SEND,
        _handle_send_push,
        schema=SEND_PUSH_SCHEMA,
    )


def async_unregister_push_service(hass: HomeAssistant) -> None:
    """Unregister `{DOMAIN}.send_push` service on unload."""
    services = getattr(hass, "services", None)
    if services is None:
        return
    remove_fn = getattr(services, "async_remove", None)
    if callable(remove_fn):
        remove_fn(DOMAIN, PUSH_SERVICE_SEND)
