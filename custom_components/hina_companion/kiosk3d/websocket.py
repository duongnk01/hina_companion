"""WebSocket commands for Kiosk 3D config, direct 6-digit PIN login, building filter, and service proxy."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..auth.models import AuthValidationError
from ..auth.scope_analyzer import ScopeAnalyzer
from ..auth.store import (
    _UNSET,
    AccountDisabledError,
    DuplicateKioskPinError,
    FamilyAuthStoreManager,
    InvalidFamilyTokenError,
)
from ..auth.websocket import _extract_family_token
from ..const import (
    DOMAIN,
    KIOSK_STANDBY_LOCKED,
    KIOSK_STANDBY_ROOMS,
    KIOSK_STANDBY_VIEW_ONLY_HOUSE,
)
from .filter import (
    filter_building_for_scope,
    get_neonplan3d_plan,
    is_neonplan3d_available,
    validate_service_call,
)
from .models import Kiosk3dValidationError
from .store import Kiosk3dStoreManager, KioskPinRateLimitedError

WS_TYPE_KIOSK3D_CONFIG_GET = f"{DOMAIN}/kiosk3d/config_get"
WS_TYPE_KIOSK3D_CONFIG_SET = f"{DOMAIN}/kiosk3d/config_set"
WS_TYPE_KIOSK3D_PIN_LOGIN = f"{DOMAIN}/kiosk3d/pin_login"
WS_TYPE_KIOSK3D_BUILDING = f"{DOMAIN}/kiosk3d/building"
WS_TYPE_KIOSK3D_CALL_SERVICE = f"{DOMAIN}/kiosk3d/call_service"

_require_admin = getattr(websocket_api, "require_admin", lambda fn: fn)

KIOSK3D_WS_COMMANDS = (
    WS_TYPE_KIOSK3D_CONFIG_GET,
    WS_TYPE_KIOSK3D_CONFIG_SET,
    WS_TYPE_KIOSK3D_PIN_LOGIN,
    WS_TYPE_KIOSK3D_BUILDING,
    WS_TYPE_KIOSK3D_CALL_SERVICE,
)


def _get_kiosk_manager(hass: HomeAssistant) -> Kiosk3dStoreManager | None:
    domain_data = hass.data.get(DOMAIN)
    manager = domain_data.get("kiosk3d_manager") if isinstance(domain_data, dict) else None
    return manager if isinstance(manager, Kiosk3dStoreManager) else None


def _get_auth_manager(hass: HomeAssistant) -> FamilyAuthStoreManager | None:
    domain_data = hass.data.get(DOMAIN)
    manager = domain_data.get("auth_manager") if isinstance(domain_data, dict) else None
    return manager if isinstance(manager, FamilyAuthStoreManager) else None


def _get_scope_analyzer(hass: HomeAssistant) -> ScopeAnalyzer:
    domain_data = hass.data.get(DOMAIN)
    analyzer = domain_data.get("scope_analyzer") if isinstance(domain_data, dict) else None
    if isinstance(analyzer, ScopeAnalyzer):
        return analyzer
    return ScopeAnalyzer(hass)


def _rate_limit_key(connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> str:
    device_id = str(msg.get("device_id") or "").strip()
    if device_id:
        return f"dev:{device_id}"
    user = getattr(connection, "user", None)
    user_id = getattr(user, "id", None) if user is not None else None
    if user_id:
        return f"user:{user_id}"
    return "global_kiosk"


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_KIOSK3D_CONFIG_GET})
@websocket_api.async_response
async def ws_kiosk3d_config_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    kiosk_mgr = _get_kiosk_manager(hass)
    if kiosk_mgr is None:
        connection.send_error(msg["id"], "not_ready", "Kiosk 3D manager is not initialized.")
        return
    cfg = await kiosk_mgr.async_get_config()
    connection.send_result(
        msg["id"],
        cfg.to_public_dict(neonplan3d_available=is_neonplan3d_available(hass)),
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_KIOSK3D_CONFIG_SET,
        vol.Optional("standby_mode"): str,
        vol.Optional("standby_area_ids"): [str],
        vol.Optional("default_plan_id"): str,
        vol.Optional("idle_timeout_seconds"): int,
        vol.Optional("admin_pin"): vol.Any(None, str),
    }
)
@_require_admin
@websocket_api.async_response
async def ws_kiosk3d_config_set(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    kiosk_mgr = _get_kiosk_manager(hass)
    if kiosk_mgr is None:
        connection.send_error(msg["id"], "not_ready", "Kiosk 3D manager is not initialized.")
        return
    auth_mgr = _get_auth_manager(hass)
    family_pin_hashes = (
        await auth_mgr.async_get_all_kiosk_pin_hashes() if auth_mgr is not None else None
    )
    try:
        updated = await kiosk_mgr.async_update_config(
            standby_mode=msg["standby_mode"] if "standby_mode" in msg else _UNSET,
            standby_area_ids=msg["standby_area_ids"] if "standby_area_ids" in msg else _UNSET,
            default_plan_id=msg["default_plan_id"] if "default_plan_id" in msg else _UNSET,
            idle_timeout_seconds=msg["idle_timeout_seconds"] if "idle_timeout_seconds" in msg else _UNSET,
            admin_pin=msg["admin_pin"] if "admin_pin" in msg else _UNSET,
            existing_family_pin_hashes=family_pin_hashes,
        )
    except DuplicateKioskPinError as err:
        connection.send_error(msg["id"], "duplicate_kiosk_pin", str(err))
        return
    except (AuthValidationError, Kiosk3dValidationError) as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return

    connection.send_result(
        msg["id"],
        updated.to_public_dict(neonplan3d_available=is_neonplan3d_available(hass)),
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_KIOSK3D_PIN_LOGIN,
        vol.Required("pin"): str,
        vol.Optional("device_name", default="Sora Kiosk"): str,
        vol.Optional("app_version", default=""): str,
        vol.Optional("device_id"): vol.Any(None, str),
    }
)
@websocket_api.async_response
async def ws_kiosk3d_pin_login(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    kiosk_mgr = _get_kiosk_manager(hass)
    auth_mgr = _get_auth_manager(hass)
    if kiosk_mgr is None or auth_mgr is None:
        connection.send_error(msg["id"], "not_ready", "Kiosk 3D or Auth manager is not initialized.")
        return

    source_key = _rate_limit_key(connection, msg)
    try:
        kiosk_mgr.check_pin_rate_limit(source_key)
    except KioskPinRateLimitedError as err:
        connection.send_error(
            msg["id"],
            "rate_limited",
            str(err),
        )
        return

    raw_pin = str(msg.get("pin") or "").strip()
    if len(raw_pin) != 6 or not raw_pin.isdigit():
        remaining, lockout = kiosk_mgr.record_pin_failure(source_key)
        if lockout is not None:
            connection.send_error(
                msg["id"],
                "rate_limited",
                f"Too many failed PIN attempts. Try again in {lockout}s.",
            )
            return
        connection.send_error(
            msg["id"],
            "invalid_pin",
            f"PIN must be 6 digits. {remaining} attempts remaining.",
        )
        return

    # Always check both Family accounts and Admin PIN (off-event-loop) to minimize timing cues.
    matched_account = await auth_mgr.async_match_kiosk_pin(raw_pin)
    matched_admin = await kiosk_mgr.async_verify_admin_pin(raw_pin)

    if matched_admin:
        kiosk_mgr.clear_pin_failures(source_key)
        user = getattr(connection, "user", None)
        if user is not None and not getattr(user, "is_admin", False):
            connection.send_error(
                msg["id"],
                "forbidden",
                "Underlying Home Assistant connection is not an admin user.",
            )
            return
        connection.send_result(
            msg["id"],
            {
                "mode": "admin",
                "verified": True,
            },
        )
        return

    if matched_account is not None:
        if not matched_account.enabled:
            connection.send_error(msg["id"], "account_disabled", "This Family account has been disabled.")
            return
        kiosk_mgr.clear_pin_failures(source_key)
        session_payload = await auth_mgr.async_create_session_for_account(
            matched_account.account_id,
            device_name=msg.get("device_name", "Sora Kiosk"),
            app_version=msg.get("app_version", ""),
        )
        scope_metadata = {
            "entity_referenced_areas": _get_scope_analyzer(hass).analyze_entity_referenced_areas()
        }
        connection.send_result(
            msg["id"],
            {
                "mode": "family",
                "verified": True,
                **session_payload,
                "scope_metadata": scope_metadata,
            },
        )
        return

    remaining, lockout = kiosk_mgr.record_pin_failure(source_key)
    if lockout is not None:
        connection.send_error(
            msg["id"],
            "rate_limited",
            f"Too many failed PIN attempts. Try again in {lockout}s.",
        )
        return
    connection.send_error(
        msg["id"],
        "invalid_pin",
        f"Invalid PIN. {remaining} attempts remaining.",
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_KIOSK3D_BUILDING,
        vol.Optional("plan_id"): vol.Any(None, str),
        vol.Optional("family_token"): vol.Any(None, str),
        vol.Optional("sora_token"): vol.Any(None, str),
        vol.Optional("mode"): vol.Any(None, str),
        vol.Optional("admin_pin"): vol.Any(None, str),
    }
)
@websocket_api.async_response
async def ws_kiosk3d_building(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    kiosk_mgr = _get_kiosk_manager(hass)
    auth_mgr = _get_auth_manager(hass)
    if kiosk_mgr is None:
        connection.send_error(msg["id"], "not_ready", "Kiosk 3D manager is not initialized.")
        return

    cfg = await kiosk_mgr.async_get_config()
    plan_id = str(msg.get("plan_id") or cfg.default_plan_id or "main").strip().lower() or "main"

    if not is_neonplan3d_available(hass):
        connection.send_error(
            msg["id"],
            "neonplan3d_not_installed",
            "NeonPlan 3D integration is not installed or not loaded.",
        )
        return

    plan_result = get_neonplan3d_plan(hass, plan_id)
    if plan_result is None:
        connection.send_error(msg["id"], "not_found", f"Floor plan '{plan_id}' was not found.")
        return
    building, revision = plan_result

    token = _extract_family_token(msg)
    requested_mode = str(msg.get("mode") or "").strip().lower()

    if token or requested_mode == "family":
        if auth_mgr is None:
            connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
            return
        try:
            me = await auth_mgr.async_get_me(token)
        except InvalidFamilyTokenError as err:
            connection.send_error(msg["id"], "invalid_sora_token", str(err))
            return
        except AccountDisabledError as err:
            connection.send_error(msg["id"], "account_disabled", str(err))
            return
        perms = (me.get("account") or {}).get("permissions") or {}
        all_rooms = bool(perms.get("all_rooms", False))
        allowed_areas = set(perms.get("allowed_area_ids") or [])
        filtered = filter_building_for_scope(
            hass,
            building,
            all_rooms=all_rooms,
            allowed_area_ids=allowed_areas,
            view_only=False,
        )
    elif requested_mode == "admin":
        user = getattr(connection, "user", None)
        if user is None or not getattr(user, "is_admin", False):
            connection.send_error(msg["id"], "forbidden", "Admin privileges required.")
            return
        if kiosk_mgr.admin_pin_hash:
            admin_pin = str(msg.get("admin_pin") or "").strip()
            if admin_pin and not await kiosk_mgr.async_verify_admin_pin(admin_pin):
                connection.send_error(msg["id"], "invalid_pin", "Invalid Admin PIN.")
                return
        filtered = filter_building_for_scope(
            hass,
            building,
            all_rooms=True,
            allowed_area_ids=set(),
            view_only=False,
        )
    else:
        # Standby mode (defaults to view_only_house)
        if cfg.standby_mode == KIOSK_STANDBY_LOCKED:
            filtered = {
                "has_access": False,
                "all_rooms": False,
                "view_only": True,
                "allowed_room_ids": [],
                "allowed_entity_ids": [],
                "building": None,
            }
        elif cfg.standby_mode == KIOSK_STANDBY_ROOMS:
            filtered = filter_building_for_scope(
                hass,
                building,
                all_rooms=False,
                allowed_area_ids=set(cfg.standby_area_ids),
                view_only=False,
            )
        else:
            # KIOSK_STANDBY_VIEW_ONLY_HOUSE
            filtered = filter_building_for_scope(
                hass,
                building,
                all_rooms=True,
                allowed_area_ids=set(),
                view_only=True,
            )

    connection.send_result(
        msg["id"],
        {
            "plan_id": plan_id,
            "revision": revision,
            **filtered,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_KIOSK3D_CALL_SERVICE,
        vol.Required("domain"): str,
        vol.Required("service"): str,
        vol.Optional("service_data", default={}): dict,
        vol.Optional("family_token"): vol.Any(None, str),
        vol.Optional("sora_token"): vol.Any(None, str),
        vol.Optional("mode"): vol.Any(None, str),
    }
)
@websocket_api.async_response
async def ws_kiosk3d_call_service(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    kiosk_mgr = _get_kiosk_manager(hass)
    auth_mgr = _get_auth_manager(hass)
    if kiosk_mgr is None:
        connection.send_error(msg["id"], "not_ready", "Kiosk 3D manager is not initialized.")
        return

    cfg = await kiosk_mgr.async_get_config()
    token = _extract_family_token(msg)
    requested_mode = str(msg.get("mode") or "").strip().lower()

    all_rooms = False
    allowed_areas: set[str] = set()

    if token or requested_mode == "family":
        if auth_mgr is None:
            connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
            return
        try:
            me = await auth_mgr.async_get_me(token)
        except InvalidFamilyTokenError as err:
            connection.send_error(msg["id"], "invalid_sora_token", str(err))
            return
        except AccountDisabledError as err:
            connection.send_error(msg["id"], "account_disabled", str(err))
            return
        perms = (me.get("account") or {}).get("permissions") or {}
        all_rooms = bool(perms.get("all_rooms", False))
        allowed_areas = set(perms.get("allowed_area_ids") or [])
    elif requested_mode == "admin":
        user = getattr(connection, "user", None)
        if user is None or not getattr(user, "is_admin", False):
            connection.send_error(msg["id"], "forbidden", "Admin privileges required.")
            return
        all_rooms = True
    else:
        if cfg.standby_mode != KIOSK_STANDBY_ROOMS:
            connection.send_error(
                msg["id"],
                "forbidden",
                "Device control is locked in Standby mode. Unlock with your PIN.",
            )
            return
        all_rooms = False
        allowed_areas = set(cfg.standby_area_ids)

    domain = str(msg["domain"]).strip().lower()
    service = str(msg["service"]).strip().lower()
    service_data = msg.get("service_data") or {}

    allowed, reason = validate_service_call(
        hass,
        domain,
        service,
        service_data,
        all_rooms=all_rooms,
        allowed_area_ids=allowed_areas,
    )
    if not allowed:
        connection.send_error(msg["id"], "forbidden", reason)
        return

    try:
        await hass.services.async_call(domain, service, dict(service_data), blocking=True)
    except Exception as err:
        connection.send_error(msg["id"], "service_error", str(err))
        return

    connection.send_result(msg["id"], {"ok": True})


def async_register_kiosk3d_commands(hass: HomeAssistant) -> None:
    """Register all Kiosk 3D WebSocket commands."""
    for handler in (
        ws_kiosk3d_config_get,
        ws_kiosk3d_config_set,
        ws_kiosk3d_pin_login,
        ws_kiosk3d_building,
        ws_kiosk3d_call_service,
    ):
        websocket_api.async_register_command(hass, handler)
