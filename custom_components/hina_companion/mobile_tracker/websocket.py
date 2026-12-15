"""WebSocket API commands for Hina Companion mobile trackers."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..auth.store import AccountDisabledError, FamilyAuthStoreManager, InvalidFamilyTokenError
from ..const import DOMAIN
from .models import MobileTrackerValidationError
from .store import MobileTrackerStoreManager

WS_TYPE_TRACKER_REGISTER = f"{DOMAIN}/tracker/register"
WS_TYPE_TRACKER_UPDATE = f"{DOMAIN}/tracker/update"
WS_TYPE_TRACKER_UNREGISTER = f"{DOMAIN}/tracker/unregister"
WS_TYPE_TRACKER_LIST = f"{DOMAIN}/tracker/list"

MOBILE_TRACKER_WS_COMMANDS = (
    WS_TYPE_TRACKER_REGISTER,
    WS_TYPE_TRACKER_UPDATE,
    WS_TYPE_TRACKER_UNREGISTER,
    WS_TYPE_TRACKER_LIST,
)


def _get_tracker_manager(hass: HomeAssistant) -> MobileTrackerStoreManager | None:
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict):
        return None
    mgr = domain_data.get("mobile_tracker_manager")
    return mgr if isinstance(mgr, MobileTrackerStoreManager) else None


def _get_auth_manager(hass: HomeAssistant) -> FamilyAuthStoreManager | None:
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict):
        return None
    mgr = domain_data.get("auth_manager")
    return mgr if isinstance(mgr, FamilyAuthStoreManager) else None


def _extract_family_token(msg: dict[str, Any]) -> str | None:
    for key in ("family_token", "sora_token"):
        val = msg.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


async def resolve_tracker_caller(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection | None,
    family_token: str | None,
) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    """Resolve caller identity `(ha_user_id, sora_account_id, sora_session_id, owner_name, is_admin)`."""
    if isinstance(family_token, str) and family_token.strip():
        auth_mgr = _get_auth_manager(hass)
        if auth_mgr is None:
            return None, ("not_loaded", "Family auth module is not loaded.")
        try:
            me = await auth_mgr.async_get_me(family_token.strip())
        except (InvalidFamilyTokenError, AccountDisabledError) as err:
            return None, ("invalid_sora_token", str(err))
        acc = me.get("account") or {}
        account_id = acc.get("account_id")
        owner_name = acc.get("display_name") or acc.get("username")
        return (
            {
                "ha_user_id": None,
                "sora_account_id": str(account_id) if account_id else None,
                "sora_session_id": me.get("session_id"),
                "owner_name": str(owner_name) if owner_name else None,
                "is_admin": False,
            },
            None,
        )

    user = getattr(connection, "user", None) if connection is not None else None
    ha_user_id = getattr(user, "id", None) if user is not None else None
    owner_name = getattr(user, "name", None) if user is not None else None
    is_admin = bool(getattr(user, "is_admin", True)) if user is not None else True
    return (
        {
            "ha_user_id": str(ha_user_id) if ha_user_id else None,
            "sora_account_id": None,
            "sora_session_id": None,
            "owner_name": str(owner_name) if owner_name else None,
            "is_admin": is_admin,
        },
        None,
    )


def _caller_owns_device(caller: dict[str, Any], dev: Any) -> bool:
    if caller.get("is_admin"):
        return True
    caller_acc = caller.get("sora_account_id")
    if caller_acc and getattr(dev, "sora_account_id", None) == caller_acc:
        return True
    caller_ha = caller.get("ha_user_id")
    if caller_ha and getattr(dev, "ha_user_id", None) == caller_ha and getattr(dev, "sora_account_id", None) is None:
        return True
    return False


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_TRACKER_REGISTER,
        vol.Required("device_id"): str,
        vol.Optional("device_name"): vol.Any(str, None),
        vol.Optional("manufacturer"): vol.Any(str, None),
        vol.Optional("model"): vol.Any(str, None),
        vol.Optional("platform", default="android"): str,
        vol.Optional("app_version", default=""): str,
        vol.Optional("latitude"): vol.Any(int, float, None),
        vol.Optional("longitude"): vol.Any(int, float, None),
        vol.Optional("gps_accuracy"): vol.Any(int, float, None),
        vol.Optional("battery_level"): vol.Any(int, float, None),
        vol.Optional("is_charging"): vol.Any(bool, None),
        vol.Optional("wifi_ssid"): vol.Any(str, None),
        vol.Optional("location_name"): vol.Any(str, None),
        vol.Optional("speed"): vol.Any(int, float, None),
        vol.Optional("course"): vol.Any(int, float, None),
        vol.Optional("altitude"): vol.Any(int, float, None),
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_tracker_register(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Register or refresh a phone/tablet tracker in Home Assistant."""
    mgr = _get_tracker_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_loaded", "Mobile tracker module is not loaded.")
        return

    caller, err = await resolve_tracker_caller(hass, connection, _extract_family_token(msg))
    if err is not None or caller is None:
        code, message = err or ("unauthorized", "Unauthorized")
        connection.send_error(msg["id"], code, message)
        return

    try:
        summary = await mgr.async_register_or_update(
            device_id=msg["device_id"],
            device_name=msg.get("device_name"),
            manufacturer=msg.get("manufacturer"),
            model=msg.get("model"),
            platform=msg.get("platform", "android"),
            app_version=msg.get("app_version", ""),
            ha_user_id=caller.get("ha_user_id"),
            sora_account_id=caller.get("sora_account_id"),
            sora_session_id=caller.get("sora_session_id"),
            owner_name=caller.get("owner_name"),
            latitude=msg.get("latitude"),
            longitude=msg.get("longitude"),
            gps_accuracy=msg.get("gps_accuracy"),
            battery_level=msg.get("battery_level"),
            is_charging=msg.get("is_charging"),
            wifi_ssid=msg.get("wifi_ssid"),
            location_name=msg.get("location_name"),
            speed=msg.get("speed"),
            course=msg.get("course"),
            altitude=msg.get("altitude"),
        )
    except MobileTrackerValidationError as val_err:
        connection.send_error(msg["id"], "invalid_payload", str(val_err))
        return

    connection.send_result(
        msg["id"],
        {
            "registered": True,
            "device_id": summary["device_id"],
            "ha_device_id": summary.get("ha_device_id"),
            "entity_id": summary.get("entity_id"),
            "entity_ids": summary.get("entity_ids", []),
            "updated_at": summary.get("updated_at", 0),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_TRACKER_UPDATE,
        vol.Required("device_id"): str,
        vol.Optional("device_name"): vol.Any(str, None),
        vol.Optional("app_version"): vol.Any(str, None),
        vol.Optional("latitude"): vol.Any(int, float, None),
        vol.Optional("longitude"): vol.Any(int, float, None),
        vol.Optional("gps_accuracy"): vol.Any(int, float, None),
        vol.Optional("battery_level"): vol.Any(int, float, None),
        vol.Optional("is_charging"): vol.Any(bool, None),
        vol.Optional("wifi_ssid"): vol.Any(str, None),
        vol.Optional("location_name"): vol.Any(str, None),
        vol.Optional("speed"): vol.Any(int, float, None),
        vol.Optional("course"): vol.Any(int, float, None),
        vol.Optional("altitude"): vol.Any(int, float, None),
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_tracker_update(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update live GPS location, battery, and Wi-Fi state for a registered mobile tracker."""
    mgr = _get_tracker_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_loaded", "Mobile tracker module is not loaded.")
        return

    caller, err = await resolve_tracker_caller(hass, connection, _extract_family_token(msg))
    if err is not None or caller is None:
        code, message = err or ("unauthorized", "Unauthorized")
        connection.send_error(msg["id"], code, message)
        return

    existing = mgr.get_device(msg["device_id"])
    if existing is not None and not _caller_owns_device(caller, existing):
        connection.send_error(msg["id"], "forbidden", "Cannot update another user's tracker.")
        return

    try:
        summary = await mgr.async_update_location(
            device_id=msg["device_id"],
            latitude=msg.get("latitude"),
            longitude=msg.get("longitude"),
            gps_accuracy=msg.get("gps_accuracy"),
            battery_level=msg.get("battery_level"),
            is_charging=msg.get("is_charging"),
            wifi_ssid=msg.get("wifi_ssid"),
            location_name=msg.get("location_name"),
            speed=msg.get("speed"),
            course=msg.get("course"),
            altitude=msg.get("altitude"),
            device_name=msg.get("device_name"),
            app_version=msg.get("app_version"),
        )
    except MobileTrackerValidationError as val_err:
        connection.send_error(msg["id"], "invalid_payload", str(val_err))
        return

    connection.send_result(
        msg["id"],
        {
            "updated": True,
            "device_id": summary["device_id"],
            "ha_device_id": summary.get("ha_device_id"),
            "entity_id": summary.get("entity_id"),
            "updated_at": summary.get("updated_at", 0),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_TRACKER_UNREGISTER,
        vol.Required("device_id"): str,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_tracker_unregister(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Unregister a mobile tracker and remove its HA device/entities."""
    mgr = _get_tracker_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_loaded", "Mobile tracker module is not loaded.")
        return

    caller, err = await resolve_tracker_caller(hass, connection, _extract_family_token(msg))
    if err is not None or caller is None:
        code, message = err or ("unauthorized", "Unauthorized")
        connection.send_error(msg["id"], code, message)
        return

    existing = mgr.get_device(msg["device_id"])
    if existing is not None and not _caller_owns_device(caller, existing):
        connection.send_error(msg["id"], "forbidden", "Cannot remove another user's tracker.")
        return

    try:
        removed = await mgr.async_unregister_device(msg["device_id"])
    except MobileTrackerValidationError as val_err:
        connection.send_error(msg["id"], "invalid_payload", str(val_err))
        return

    connection.send_result(msg["id"], {"unregistered": removed})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_TRACKER_LIST,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_tracker_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List mobile trackers visible to the caller."""
    mgr = _get_tracker_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_loaded", "Mobile tracker module is not loaded.")
        return

    caller, err = await resolve_tracker_caller(hass, connection, _extract_family_token(msg))
    if err is not None or caller is None:
        code, message = err or ("unauthorized", "Unauthorized")
        connection.send_error(msg["id"], code, message)
        return

    if caller.get("is_admin"):
        devices = mgr.list_devices()
    else:
        devices = [dev for dev in mgr.list_devices() if _caller_owns_device(caller, dev)]

    connection.send_result(
        msg["id"],
        {"trackers": [mgr.to_summary(dev) for dev in devices]},
    )


def async_register_mobile_tracker_commands(hass: HomeAssistant) -> None:
    """Register mobile tracker WebSocket commands."""
    websocket_api.async_register_command(hass, ws_tracker_register)
    websocket_api.async_register_command(hass, ws_tracker_update)
    websocket_api.async_register_command(hass, ws_tracker_unregister)
    websocket_api.async_register_command(hass, ws_tracker_list)
