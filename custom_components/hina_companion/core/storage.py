"""Core identity and capability helpers for Hina Companion."""

from __future__ import annotations

import hashlib
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import instance_id as ha_instance_id

from ..const import (
    AUTH_SCHEMA_VERSION,
    CLOUD_SYNC_SCHEMA_VERSION,
    IR_DB_SCHEMA_VERSION,
    MAX_HOME_CONFIG_BYTES,
    MAX_USER_PROFILE_BYTES,
    MOBILE_TRACKER_SCHEMA_VERSION,
    PUSH_ALERT_GROUPS,
    PUSH_MANDATORY_ALERT_TYPES,
    PUSH_MANDATORY_GROUPS,
    PUSH_SCHEMA_VERSION,
    PUSH_VALID_ALERT_TYPES,
    PUSH_VALID_ERROR_CODES,
    REMOTES_SCHEMA_VERSION,
)


async def async_get_home_signature(hass: HomeAssistant) -> str:
    """Return a stable SHA-256 signature derived from the HA instance ID."""
    instance_id = await ha_instance_id.async_get(hass)
    digest = hashlib.sha256(instance_id.encode("utf-8")).hexdigest()
    return f"ha_instance:{digest}"


def get_home_name(hass: HomeAssistant) -> str:
    """Return the configured Home Assistant location name."""
    return hass.config.location_name or "Home"


def get_capabilities(
    ir_db_capability: dict[str, Any] | None = None,
    *,
    fcm_configured: bool = False,
) -> dict[str, dict[str, Any]]:
    """Return advertised companion capabilities for Hina Companion."""
    resolved_ir_db = ir_db_capability or {
        "enabled": True,
        "schema_version": IR_DB_SCHEMA_VERSION,
        "available": False,
        "brand_count": 0,
        "profile_count": 0,
        "generated_at_utc": None,
    }
    return {
        "cloud_sync": {
            "enabled": True,
            "schema_version": CLOUD_SYNC_SCHEMA_VERSION,
            "max_user_profile_bytes": MAX_USER_PROFILE_BYTES,
            "max_home_config_bytes": MAX_HOME_CONFIG_BYTES,
            "app_id_namespacing": True,
        },
        "ir_db": resolved_ir_db,
        "remotes": {
            "enabled": True,
            "schema_version": REMOTES_SCHEMA_VERSION,
        },
        "auth": {
            "enabled": True,
            "schema_version": AUTH_SCHEMA_VERSION,
        },
        "push": {
            "enabled": True,
            "schema_version": PUSH_SCHEMA_VERSION,
            "fcm_configured": fcm_configured,
            "alert_groups": list(PUSH_ALERT_GROUPS),
            "mandatory_groups": list(PUSH_MANDATORY_GROUPS),
            "supported_error_codes": list(PUSH_VALID_ERROR_CODES),
            "supported_alert_types": list(PUSH_VALID_ALERT_TYPES),
            "mandatory_alert_types": list(PUSH_MANDATORY_ALERT_TYPES),
            "shared_thresholds": True,
            "user_push_prefs": True,
            "history": True,
            "control_failure": True,
            "apns_supported": True,
        },
        "mobile_tracker": {
            "enabled": True,
            "schema_version": MOBILE_TRACKER_SCHEMA_VERSION,
            "http_update": True,
        },
    }
