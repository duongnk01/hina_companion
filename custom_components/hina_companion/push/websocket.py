"""WebSocket API commands for Hina Companion FCM push notifications."""

from __future__ import annotations

import time
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from ..auth.store import AccountDisabledError, FamilyAuthStoreManager, InvalidFamilyTokenError
from ..const import (
    DOMAIN,
    EVENT_THRESHOLDS_UPDATED,
    EVENT_USER_PUSH_PREFS_UPDATED,
    PUSH_CONTROL_FAILURE_VALID_KINDS,
    PUSH_CONTROL_FAILURE_VALID_REASONS,
    PUSH_DEFAULT_COOLDOWN_SECONDS,
    PUSH_THRESHOLD_CATEGORIES,
    PUSH_VALID_ERROR_CODES,
    UNASSIGNED_AREA_ID,
)
from .alert_engine import PushAlertEngine
from .control_failure_monitor import ControlFailureMonitor
from .fcm_client import FcmHttpV1Client
from .history_store import PushHistoryStoreManager
from .models import (
    FcmServiceAccountConfig,
    PushThresholds,
    PushValidationError,
    UserPushPreferences,
    build_push_user_key,
    canonicalize_error_code,
    validate_device_id,
)
from .store import PushStoreManager

WS_TYPE_PUSH_REGISTER = f"{DOMAIN}/push/register"
WS_TYPE_PUSH_UNREGISTER = f"{DOMAIN}/push/unregister"
WS_TYPE_PUSH_STATUS = f"{DOMAIN}/push/status"
WS_TYPE_PUSH_TEST = f"{DOMAIN}/push/test"
WS_TYPE_PUSH_THRESHOLDS_GET = f"{DOMAIN}/push/thresholds_get"
WS_TYPE_PUSH_THRESHOLDS_SET = f"{DOMAIN}/push/thresholds_set"
WS_TYPE_PUSH_USER_PREFS_GET = f"{DOMAIN}/push/user_prefs_get"
WS_TYPE_PUSH_USER_PREFS_SET = f"{DOMAIN}/push/user_prefs_set"
WS_TYPE_PUSH_HISTORY_LIST = f"{DOMAIN}/push/history/list"
WS_TYPE_PUSH_HISTORY_MARK_READ = f"{DOMAIN}/push/history/mark_read"
WS_TYPE_PUSH_HISTORY_DELETE = f"{DOMAIN}/push/history/delete"
WS_TYPE_PUSH_ADMIN_CONFIG_GET = f"{DOMAIN}/push/admin/config_get"
WS_TYPE_PUSH_ADMIN_CONFIG_SET = f"{DOMAIN}/push/admin/config_set"
WS_TYPE_PUSH_ADMIN_CONFIG_CLEAR = f"{DOMAIN}/push/admin/config_clear"
WS_TYPE_PUSH_ADMIN_DEVICES_LIST = f"{DOMAIN}/push/admin/devices_list"
WS_TYPE_PUSH_ADMIN_DEVICE_DELETE = f"{DOMAIN}/push/admin/device_delete"
WS_TYPE_PUSH_ADMIN_POLICY_GET = f"{DOMAIN}/push/admin/policy_get"
WS_TYPE_PUSH_ADMIN_POLICY_SET = f"{DOMAIN}/push/admin/policy_set"
WS_TYPE_PUSH_REPORT_CONTROL_FAILURE = f"{DOMAIN}/push/report_control_failure"
WS_TYPE_PUSH_REGISTER_MANUAL_INTENT = f"{DOMAIN}/push/register_manual_intent"

PUSH_WS_COMMANDS = (
    WS_TYPE_PUSH_REGISTER,
    WS_TYPE_PUSH_UNREGISTER,
    WS_TYPE_PUSH_STATUS,
    WS_TYPE_PUSH_TEST,
    WS_TYPE_PUSH_THRESHOLDS_GET,
    WS_TYPE_PUSH_THRESHOLDS_SET,
    WS_TYPE_PUSH_USER_PREFS_GET,
    WS_TYPE_PUSH_USER_PREFS_SET,
    WS_TYPE_PUSH_HISTORY_LIST,
    WS_TYPE_PUSH_HISTORY_MARK_READ,
    WS_TYPE_PUSH_HISTORY_DELETE,
    WS_TYPE_PUSH_ADMIN_CONFIG_GET,
    WS_TYPE_PUSH_ADMIN_CONFIG_SET,
    WS_TYPE_PUSH_ADMIN_CONFIG_CLEAR,
    WS_TYPE_PUSH_ADMIN_DEVICES_LIST,
    WS_TYPE_PUSH_ADMIN_DEVICE_DELETE,
    WS_TYPE_PUSH_ADMIN_POLICY_GET,
    WS_TYPE_PUSH_ADMIN_POLICY_SET,
    WS_TYPE_PUSH_REPORT_CONTROL_FAILURE,
    WS_TYPE_PUSH_REGISTER_MANUAL_INTENT,
)

_require_admin = getattr(websocket_api, "require_admin", lambda fn: fn)


def _get_push_deps(
    hass: HomeAssistant,
) -> tuple[PushStoreManager | None, FcmHttpV1Client | None, PushAlertEngine | None]:
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict):
        return None, None, None
    store = domain_data.get("push_store")
    client = domain_data.get("push_fcm_client")
    engine = domain_data.get("push_engine")
    return (
        store if isinstance(store, PushStoreManager) else None,
        client if isinstance(client, FcmHttpV1Client) else None,
        engine if isinstance(engine, PushAlertEngine) else None,
    )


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


def _get_history_store(hass: HomeAssistant) -> PushHistoryStoreManager | None:
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict):
        return None
    hs = domain_data.get("push_history_store")
    return hs if isinstance(hs, PushHistoryStoreManager) else None


def _get_control_failure_monitor(hass: HomeAssistant) -> ControlFailureMonitor | None:
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict):
        return None
    mon = domain_data.get("push_control_failure_monitor")
    return mon if isinstance(mon, ControlFailureMonitor) else None


async def _resolve_history_caller_context(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    family_token: Any,
) -> tuple[str | None, bool, bool, set[str], tuple[str, str] | None]:
    """Return `(user_key, is_admin, all_rooms, allowed_area_ids, error_tuple)`."""
    if isinstance(family_token, str) and family_token.strip():
        auth_mgr = _get_auth_manager(hass)
        if auth_mgr is None:
            return None, False, False, set(), ("not_loaded", "Family auth module is not loaded.")
        try:
            me = await auth_mgr.async_get_me(family_token.strip())
        except (InvalidFamilyTokenError, AccountDisabledError) as err:
            return None, False, False, set(), ("invalid_sora_token", str(err))
        acc = me.get("account") or {}
        account_id = acc.get("account_id")
        perms = acc.get("permissions") or {}
        all_rooms = bool(perms.get("all_rooms", True))
        allowed_area_ids = {
            str(a) for a in (perms.get("allowed_area_ids") or ()) if isinstance(a, str)
        }
        return (
            build_push_user_key(None, str(account_id) if account_id else None),
            False,
            all_rooms,
            allowed_area_ids,
            None,
        )

    user = getattr(connection, "user", None)
    ha_user_id = getattr(user, "id", None) if user is not None else None
    is_admin = bool(getattr(user, "is_admin", True)) if user is not None else True
    return (
        build_push_user_key(str(ha_user_id) if ha_user_id else None, None),
        is_admin,
        True,
        set(),
        None,
    )


async def _resolve_request_user_key(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    family_token: Any,
) -> tuple[str | None, str | None]:
    """Resolve canonical user_key (`sora:<id>` or `ha:<id>`); returns `(user_key, error)`."""
    if isinstance(family_token, str) and family_token.strip():
        auth_mgr = _get_auth_manager(hass)
        if auth_mgr is None:
            return None, "Family auth module is not loaded."
        try:
            me = await auth_mgr.async_get_me(family_token.strip())
        except (InvalidFamilyTokenError, AccountDisabledError) as err:
            return None, str(err)
        account_id = (me.get("account") or {}).get("account_id")
        return build_push_user_key(None, str(account_id) if account_id else None), None
    user = getattr(connection, "user", None)
    ha_user_id = getattr(user, "id", None) if user is not None else None
    return build_push_user_key(str(ha_user_id) if ha_user_id else None, None), None


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_REGISTER,
        vol.Required("device_id"): str,
        vol.Optional("device_name"): vol.Any(str, None),
        vol.Optional("app_version", default=""): str,
        vol.Optional("platform", default="android"): str,
        vol.Optional("fcm_token", default=""): str,
        vol.Optional("enabled", default=True): bool,
        vol.Optional("alert_groups"): [str],
        vol.Optional("alert_types"): [str],
        vol.Optional("cooldown_seconds", default=PUSH_DEFAULT_COOLDOWN_SECONDS): int,
        vol.Optional("locale", default="vi"): str,
        vol.Optional("thresholds"): dict,
        vol.Optional("group_muted_until"): dict,
        vol.Optional("alert_type_muted_until"): dict,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_register(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Register or update a client device's push token, preferences, and scope."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    user = getattr(connection, "user", None)
    ha_user_id = getattr(user, "id", None) if user is not None else None
    family_account_id: str | None = None
    family_session_id: str | None = None
    all_rooms = True
    allowed_area_ids: list[str] = []

    family_token = _extract_family_token(msg)
    if family_token:
        auth_mgr = _get_auth_manager(hass)
        if auth_mgr is not None:
            try:
                me = await auth_mgr.async_get_me(family_token)
                acc = me.get("account") or {}
                family_account_id = acc.get("account_id")
                family_session_id = me.get("session_id")
                perms = acc.get("permissions") or {}
                all_rooms = bool(perms.get("all_rooms", True))
                allowed_area_ids = [
                    str(a) for a in (perms.get("allowed_area_ids") or []) if isinstance(a, str)
                ]
            except (InvalidFamilyTokenError, AccountDisabledError) as err:
                connection.send_error(msg["id"], "invalid_sora_token", str(err))
                return

    try:
        reg = await store.async_register_device(
            device_id=msg["device_id"],
            device_name=msg.get("device_name") or "",
            app_version=msg.get("app_version", ""),
            platform=msg.get("platform", "android"),
            fcm_token=msg.get("fcm_token", ""),
            enabled=msg.get("enabled", True),
            alert_groups=msg.get("alert_groups"),
            alert_types=msg.get("alert_types"),
            cooldown_seconds=msg.get("cooldown_seconds", PUSH_DEFAULT_COOLDOWN_SECONDS),
            locale=msg.get("locale", "vi"),
            ha_user_id=ha_user_id,
            sora_account_id=family_account_id,
            sora_session_id=family_session_id,
            all_rooms=all_rooms,
            allowed_area_ids=allowed_area_ids,
            thresholds=PushThresholds.from_dict(msg.get("thresholds")),
            group_muted_until=msg.get("group_muted_until"),
            alert_type_muted_until=msg.get("alert_type_muted_until"),
        )
    except PushValidationError as err:
        connection.send_error(msg["id"], "invalid_payload", str(err))
        return

    connection.send_result(
        msg["id"],
        {
            "registered": reg.enabled and bool(reg.fcm_token),
            "device_id": reg.device_id,
            "fcm_configured": store.is_fcm_configured,
            "updated_at": reg.updated_at,
            "home_policy": store.get_policy().to_dict(),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_UNREGISTER,
        vol.Required("device_id"): str,
    }
)
@websocket_api.async_response
async def ws_push_unregister(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Unregister a client device from push notifications."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    try:
        removed = await store.async_unregister_device(msg["device_id"])
    except PushValidationError as err:
        connection.send_error(msg["id"], "invalid_payload", str(err))
        return

    connection.send_result(msg["id"], {"unregistered": removed})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_STATUS,
        vol.Required("device_id"): str,
    }
)
@websocket_api.async_response
async def ws_push_status(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return current push registration status for one client device."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    try:
        clean_id = validate_device_id(msg["device_id"])
    except PushValidationError as err:
        connection.send_error(msg["id"], "invalid_payload", str(err))
        return

    dev = store.get_device(clean_id)
    cfg = store.get_config()
    connection.send_result(
        msg["id"],
        {
            "registered": dev is not None and bool(dev.fcm_token),
            "enabled": dev.enabled if dev is not None else False,
            "fcm_configured": cfg is not None,
            "project_id": cfg.project_id if cfg is not None else None,
            "alert_groups": list(dev.alert_groups) if dev is not None else [],
            "alert_types": list(dev.alert_types) if dev is not None else [],
            "cooldown_seconds": dev.cooldown_seconds if dev is not None else PUSH_DEFAULT_COOLDOWN_SECONDS,
            "last_push_at": dev.last_push_at if dev is not None else None,
            "last_error": dev.last_error if dev is not None else None,
            "group_muted_until": dict(dev.group_muted_until) if dev is not None else {},
            "alert_type_muted_until": dict(dev.group_muted_until) if dev is not None else {},
            "home_policy": store.get_policy().to_dict(),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_TEST,
        vol.Optional("device_id"): vol.Any(str, None),
        vol.Optional("alert_group"): vol.Any(str, None),
        vol.Optional("error_code"): vol.Any(str, None),
        vol.Optional("alert_type"): vol.Any(str, None),
        vol.Optional("locale"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_test(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Trigger an immediate FCM test push (generic or specific error_code/alert_type)."""
    store, _, engine = _get_push_deps(hass)
    if store is None or engine is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    raw_device_id = msg.get("device_id")
    if isinstance(raw_device_id, str):
        raw_device_id = raw_device_id.strip() or None
    elif raw_device_id is not None:
        connection.send_error(msg["id"], "invalid_payload", "device_id must be a string.")
        return

    raw_error_code = msg.get("error_code") if msg.get("error_code") is not None else msg.get("alert_type")
    if isinstance(raw_error_code, str):
        raw_error_code = raw_error_code.strip().lower() or None
    elif raw_error_code is not None:
        connection.send_error(msg["id"], "invalid_payload", "error_code must be a string.")
        return

    if raw_error_code is not None:
        canonical = canonicalize_error_code(raw_error_code)
        if canonical is None or canonical not in PUSH_VALID_ERROR_CODES:
            connection.send_error(
                msg["id"],
                "invalid_payload",
                f"Invalid error_code '{raw_error_code}'.",
            )
            return

        clean_id: str | None = None
        if raw_device_id is not None:
            try:
                clean_id = validate_device_id(raw_device_id)
            except PushValidationError as err:
                connection.send_error(msg["id"], "invalid_payload", str(err))
                return
        else:
            user = getattr(connection, "user", None)
            if user is not None and hasattr(user, "is_admin") and not bool(user.is_admin):
                connection.send_error(msg["id"], "forbidden", "Admin privileges required.")
                return

        res = await engine.async_send_test_alert(
            canonical,
            device_id=clean_id,
            locale=msg.get("locale"),
        )
        connection.send_result(msg["id"], res)
        return

    if raw_device_id is None:
        connection.send_error(msg["id"], "invalid_payload", "device_id is required.")
        return

    try:
        clean_id = validate_device_id(raw_device_id)
    except PushValidationError as err:
        connection.send_error(msg["id"], "invalid_payload", str(err))
        return

    res = await engine.async_send_test_push(clean_id, locale=msg.get("locale"))
    connection.send_result(
        msg["id"],
        {
            "sent": res.success,
            "fcm_message_id": res.message_id,
            "error_code": res.error_code,
            "error_message": res.error_message,
        },
    )


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_PUSH_ADMIN_CONFIG_GET})
@_require_admin
@websocket_api.async_response
async def ws_push_admin_config_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return masked FCM config metadata for the admin panel."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return
    connection.send_result(msg["id"], store.get_public_config())


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_ADMIN_CONFIG_SET,
        vol.Required("service_account_json"): str,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_push_admin_config_set(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Validate, verify against Google OAuth2, and persist Firebase Service Account JSON."""
    store, client, _ = _get_push_deps(hass)
    if store is None or client is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    now_ms = int(time.time() * 1000)
    try:
        cfg = FcmServiceAccountConfig.from_service_account_json(
            msg["service_account_json"],
            now_ms=now_ms,
        )
    except PushValidationError as err:
        connection.send_error(msg["id"], "invalid_service_account", str(err))
        return

    try:
        await client.async_verify_credentials(cfg)
    except Exception as err:
        connection.send_error(
            msg["id"],
            "fcm_verification_failed",
            f"Unable to authenticate with Firebase: {err}",
        )
        return

    public_cfg = await store.async_set_config(cfg, verified_at=now_ms)
    connection.send_result(msg["id"], public_cfg)


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_PUSH_ADMIN_CONFIG_CLEAR})
@_require_admin
@websocket_api.async_response
async def ws_push_admin_config_clear(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Clear stored Firebase Service Account credentials."""
    store, client, _ = _get_push_deps(hass)
    if store is None or client is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return
    client.invalidate_token_cache()
    await store.async_clear_config()
    connection.send_result(msg["id"], {"cleared": True})


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_PUSH_ADMIN_DEVICES_LIST})
@_require_admin
@websocket_api.async_response
async def ws_push_admin_devices_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List all registered push devices for the HA admin panel."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return
    devices = [dev.to_public_summary() for dev in store.list_devices()]
    connection.send_result(msg["id"], {"devices": devices})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_ADMIN_DEVICE_DELETE,
        vol.Required("device_id"): str,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_push_admin_device_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete a registered push device from the HA admin panel."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return
    try:
        deleted = await store.async_unregister_device(msg["device_id"])
    except PushValidationError as err:
        connection.send_error(msg["id"], "invalid_payload", str(err))
        return
    connection.send_result(msg["id"], {"deleted": deleted})


def _resolve_device_key_area_id(hass: HomeAssistant, device_key: str) -> str | None:
    try:
        dev_reg = dr.async_get(hass)
        ent_reg = er.async_get(hass)
        if dev_reg is not None:
            dev_entry = dev_reg.async_get(device_key)
            if dev_entry is not None:
                return str(dev_entry.area_id) if getattr(dev_entry, "area_id", None) else UNASSIGNED_AREA_ID
        if ent_reg is not None:
            ent_entry = ent_reg.async_get(device_key)
            if ent_entry is not None:
                if getattr(ent_entry, "area_id", None):
                    return str(ent_entry.area_id)
                dev_id = getattr(ent_entry, "device_id", None)
                if dev_id and dev_reg is not None:
                    dev_entry = dev_reg.async_get(dev_id)
                    if dev_entry is not None and getattr(dev_entry, "area_id", None):
                        return str(dev_entry.area_id)
                return UNASSIGNED_AREA_ID
    except Exception:
        pass
    return None


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_THRESHOLDS_GET,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_thresholds_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return home-shared device thresholds (filtered by allowed areas for Family tokens)."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    all_rooms = True
    allowed_area_ids: set[str] = set()
    family_token = _extract_family_token(msg)
    if family_token:
        auth_mgr = _get_auth_manager(hass)
        if auth_mgr is not None:
            try:
                me = await auth_mgr.async_get_me(family_token)
                perms = (me.get("account") or {}).get("permissions") or {}
                all_rooms = bool(perms.get("all_rooms", True))
                allowed_area_ids = {
                    str(a) for a in (perms.get("allowed_area_ids") or []) if isinstance(a, str)
                }
            except (InvalidFamilyTokenError, AccountDisabledError) as err:
                connection.send_error(msg["id"], "invalid_sora_token", str(err))
                return

    data = store.get_shared_thresholds().to_dict()
    if not all_rooms:
        for cat in PUSH_THRESHOLD_CATEGORIES:
            filtered: dict[str, Any] = {}
            for dev_key, cfg in data.get(cat, {}).items():
                area_id = _resolve_device_key_area_id(hass, dev_key)
                if area_id is not None and area_id in allowed_area_ids:
                    filtered[dev_key] = cfg
            data[cat] = filtered
    connection.send_result(msg["id"], data)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_THRESHOLDS_SET,
        vol.Optional("thresholds", default=dict): dict,
        vol.Optional("seed_only", default=False): bool,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_thresholds_set(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update shared device thresholds on HA (enforces admin or Family modify_devices)."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    partial = msg.get("thresholds") or {}
    if not isinstance(partial, dict):
        connection.send_error(msg["id"], "invalid_payload", "thresholds must be an object.")
        return

    family_token = _extract_family_token(msg)
    all_rooms = True
    allowed_area_ids: set[str] = set()
    if family_token:
        auth_mgr = _get_auth_manager(hass)
        if auth_mgr is not None:
            try:
                me = await auth_mgr.async_get_me(family_token)
            except (InvalidFamilyTokenError, AccountDisabledError) as err:
                connection.send_error(msg["id"], "invalid_sora_token", str(err))
                return
            perms = (me.get("account") or {}).get("permissions") or {}
            if not bool(perms.get("modify_devices", False)):
                connection.send_error(msg["id"], "forbidden", "modify_devices permission is required.")
                return
            all_rooms = bool(perms.get("all_rooms", False))
            allowed_area_ids = {
                str(a) for a in (perms.get("allowed_area_ids") or []) if isinstance(a, str)
            }
    else:
        user = getattr(connection, "user", None)
        if user is not None and hasattr(user, "is_admin") and not bool(user.is_admin):
            connection.send_error(msg["id"], "forbidden", "Admin privileges required.")
            return

    if not all_rooms:
        for cat in PUSH_THRESHOLD_CATEGORIES:
            cat_map = partial.get(cat)
            if not isinstance(cat_map, dict):
                continue
            for dev_key in cat_map.keys():
                area_id = _resolve_device_key_area_id(hass, str(dev_key))
                if area_id is None or area_id not in allowed_area_ids:
                    connection.send_error(
                        msg["id"],
                        "forbidden",
                        f"Device '{dev_key}' is outside allowed rooms.",
                    )
                    return

    shared, changed = await store.async_update_shared_thresholds(
        partial,
        seed_only=bool(msg.get("seed_only", False)),
    )
    out = shared.to_dict()
    if changed:
        bus = getattr(hass, "bus", None)
        if bus is not None and hasattr(bus, "async_fire"):
            bus.async_fire(EVENT_THRESHOLDS_UPDATED, out)
    connection.send_result(msg["id"], out)


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_PUSH_ADMIN_POLICY_GET})
@_require_admin
@websocket_api.async_response
async def ws_push_admin_policy_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return home-wide push scope and mandatory alert policy."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return
    connection.send_result(msg["id"], store.get_policy().to_dict())


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_ADMIN_POLICY_SET,
        vol.Optional("group_scopes"): dict,
        vol.Optional("home_mandatory_groups"): dict,
        vol.Optional("home_mandatory_muted_until"): dict,
        vol.Optional("offline_delay_minutes"): int,
        vol.Optional("alert_scopes"): dict,
        vol.Optional("home_mandatory_enabled"): dict,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_push_admin_policy_set(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update home-wide push group scopes, mandatory alarm settings, and offline delay."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return
    policy = await store.async_update_policy(
        group_scopes=msg.get("group_scopes"),
        home_mandatory_groups=msg.get("home_mandatory_groups"),
        home_mandatory_muted_until=msg.get("home_mandatory_muted_until"),
        offline_delay_minutes=msg.get("offline_delay_minutes"),
        alert_scopes=msg.get("alert_scopes"),
        home_mandatory_enabled=msg.get("home_mandatory_enabled"),
    )
    connection.send_result(msg["id"], policy.to_dict())


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_USER_PREFS_GET,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_user_prefs_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return per-user push notification toggles stored on Hina Companion."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    user_key, auth_err = await _resolve_request_user_key(
        hass, connection, _extract_family_token(msg)
    )
    if auth_err is not None or user_key is None:
        connection.send_error(
            msg["id"], "invalid_sora_token", auth_err or "Invalid token."
        )
        return

    prefs = store.get_user_prefs(user_key)
    out = {
        "user_key": user_key,
        "exists": prefs is not None and prefs.updated_at > 0,
        **(prefs if prefs is not None else UserPushPreferences()).to_dict(),
    }
    connection.send_result(msg["id"], out)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_USER_PREFS_SET,
        vol.Optional("alert_groups"): [str],
        vol.Optional("alert_types"): [str],
        vol.Optional("cooldown_seconds"): int,
        vol.Optional("device_muted_error_codes"): dict,
        vol.Optional("device_muted_alert_types"): dict,
        vol.Optional("device_enabled_error_codes"): dict,
        vol.Optional("group_muted_until"): dict,
        vol.Optional("alert_type_muted_until"): dict,
        vol.Optional("seed_only", default=False): bool,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_user_prefs_set(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Persist per-user push notification preferences on Hina Companion and broadcast updates."""
    store, _, _ = _get_push_deps(hass)
    if store is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    user_key, auth_err = await _resolve_request_user_key(
        hass, connection, _extract_family_token(msg)
    )
    if auth_err is not None or user_key is None:
        connection.send_error(
            msg["id"], "invalid_sora_token", auth_err or "Invalid token."
        )
        return

    muted_arg = (
        msg.get("device_muted_error_codes")
        if "device_muted_error_codes" in msg
        else msg.get("device_muted_alert_types")
    )
    if muted_arg is not None and not isinstance(muted_arg, dict):
        connection.send_error(
            msg["id"],
            "invalid_payload",
            "device_muted_error_codes must be an object.",
        )
        return

    enabled_arg = msg.get("device_enabled_error_codes")
    if enabled_arg is not None and not isinstance(enabled_arg, dict):
        connection.send_error(
            msg["id"],
            "invalid_payload",
            "device_enabled_error_codes must be an object.",
        )
        return

    muted_until_arg = (
        msg.get("group_muted_until")
        if "group_muted_until" in msg
        else msg.get("alert_type_muted_until")
    )
    if muted_until_arg is not None and not isinstance(muted_until_arg, dict):
        connection.send_error(
            msg["id"],
            "invalid_payload",
            "group_muted_until must be an object.",
        )
        return

    prefs, changed = await store.async_set_user_prefs(
        user_key,
        alert_groups=msg.get("alert_groups"),
        alert_types=msg.get("alert_types"),
        cooldown_seconds=msg.get("cooldown_seconds"),
        device_muted_error_codes=muted_arg,
        device_enabled_error_codes=enabled_arg,
        group_muted_until=muted_until_arg,
        seed_only=bool(msg.get("seed_only", False)),
    )
    out = {
        "user_key": user_key,
        "exists": prefs.updated_at > 0,
        **prefs.to_dict(),
    }
    if changed:
        bus = getattr(hass, "bus", None)
        if bus is not None and hasattr(bus, "async_fire"):
            bus.async_fire(EVENT_USER_PUSH_PREFS_UPDATED, out)
    connection.send_result(msg["id"], out)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_HISTORY_LIST,
        vol.Optional("limit", default=50): int,
        vol.Optional("before_epoch_ms"): vol.Any(int, None),
        vol.Optional("alert_group"): vol.Any(str, None),
        vol.Optional("alert_type"): vol.Any(str, None),
        vol.Optional("unread_only", default=False): bool,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_history_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return scoped notification history for the caller."""
    store, _, _ = _get_push_deps(hass)
    history_store = _get_history_store(hass)
    if store is None or history_store is None:
        connection.send_error(msg["id"], "not_loaded", "Push history module is not loaded.")
        return

    user_key, is_admin, all_rooms, allowed_areas, auth_err = await _resolve_history_caller_context(
        hass, connection, _extract_family_token(msg)
    )
    if auth_err is not None or user_key is None:
        code, message = auth_err or ("invalid_sora_token", "Invalid credentials.")
        connection.send_error(msg["id"], code, message)
        return

    result = history_store.list_for_caller(
        user_key=user_key,
        is_admin=is_admin,
        all_rooms=all_rooms,
        allowed_area_ids=allowed_areas,
        policy=store.get_policy(),
        limit=msg.get("limit", 50),
        before_epoch_ms=msg.get("before_epoch_ms"),
        alert_group=msg.get("alert_group"),
        alert_type=msg.get("alert_type"),
        unread_only=bool(msg.get("unread_only", False)),
    )
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_HISTORY_MARK_READ,
        vol.Optional("event_ids", default=list): [str],
        vol.Optional("mark_all", default=False): bool,
        vol.Optional("is_read", default=True): bool,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_history_mark_read(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Mark one, many, or all visible notifications read/unread for the caller."""
    store, _, _ = _get_push_deps(hass)
    history_store = _get_history_store(hass)
    if store is None or history_store is None:
        connection.send_error(msg["id"], "not_loaded", "Push history module is not loaded.")
        return

    user_key, is_admin, all_rooms, allowed_areas, auth_err = await _resolve_history_caller_context(
        hass, connection, _extract_family_token(msg)
    )
    if auth_err is not None or user_key is None:
        code, message = auth_err or ("invalid_sora_token", "Invalid credentials.")
        connection.send_error(msg["id"], code, message)
        return

    visible_ids = history_store.list_visible_ids(
        user_key=user_key,
        is_admin=is_admin,
        all_rooms=all_rooms,
        allowed_area_ids=allowed_areas,
        policy=store.get_policy(),
    )
    updated_count = await history_store.async_mark_read(
        user_key,
        event_ids=msg.get("event_ids"),
        mark_all=bool(msg.get("mark_all", False)),
        is_read=bool(msg.get("is_read", True)),
        visible_ids=visible_ids,
    )
    connection.send_result(msg["id"], {"updated_count": updated_count})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_HISTORY_DELETE,
        vol.Optional("event_ids", default=list): [str],
        vol.Optional("clear_read", default=False): bool,
        vol.Optional("clear_all", default=False): bool,
        vol.Optional("dismiss_persistent", default=False): bool,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_history_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Dismiss one, many, read, or all visible notifications for the caller."""
    store, _, _ = _get_push_deps(hass)
    history_store = _get_history_store(hass)
    if store is None or history_store is None:
        connection.send_error(msg["id"], "not_loaded", "Push history module is not loaded.")
        return

    user_key, is_admin, all_rooms, allowed_areas, auth_err = await _resolve_history_caller_context(
        hass, connection, _extract_family_token(msg)
    )
    if auth_err is not None or user_key is None:
        code, message = auth_err or ("invalid_sora_token", "Invalid credentials.")
        connection.send_error(msg["id"], code, message)
        return

    visible_ids = history_store.list_visible_ids(
        user_key=user_key,
        is_admin=is_admin,
        all_rooms=all_rooms,
        allowed_area_ids=allowed_areas,
        policy=store.get_policy(),
    )
    deleted_count = await history_store.async_delete(
        user_key,
        event_ids=msg.get("event_ids"),
        clear_read=bool(msg.get("clear_read", False)),
        clear_all=bool(msg.get("clear_all", False)),
        is_admin=is_admin,
        dismiss_persistent=bool(msg.get("dismiss_persistent", False)),
        visible_ids=visible_ids,
    )
    connection.send_result(msg["id"], {"deleted_count": deleted_count})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_REPORT_CONTROL_FAILURE,
        vol.Required("failure_kind"): vol.In(PUSH_CONTROL_FAILURE_VALID_KINDS),
        vol.Required("reason_code"): vol.In(PUSH_CONTROL_FAILURE_VALID_REASONS),
        vol.Optional("ha_device_id", default=""): str,
        vol.Optional("entity_id", default=""): str,
        vol.Optional("device_name", default=""): str,
        vol.Optional("room_name", default=""): str,
        vol.Optional("failed_items"): list,
        vol.Optional("source_device_id"): vol.Any(str, None),
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_report_control_failure(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Report a manual control failure from client app and push to the calling user."""
    store, _, engine = _get_push_deps(hass)
    if store is None or engine is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    family_token = _extract_family_token(msg)
    user_key, auth_err = await _resolve_request_user_key(
        hass, connection, family_token
    )
    if auth_err is not None or user_key is None:
        code = "invalid_sora_token" if family_token else "unauthorized"
        connection.send_error(msg["id"], code, auth_err or "Invalid credentials.")
        return

    sanitized_items: list[dict[str, Any]] = []
    raw_items = msg.get("failed_items")
    if isinstance(raw_items, list):
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            sanitized_items.append(
                {
                    "ha_device_id": str(item.get("ha_device_id") or "").strip(),
                    "entity_id": str(item.get("entity_id") or "").strip(),
                    "device_name": str(item.get("device_name") or "").strip(),
                    "reason_code": str(item.get("reason_code") or msg["reason_code"]).strip(),
                }
            )

    result = await engine.async_dispatch_control_failure(
        failure_kind=str(msg["failure_kind"]),
        reason_code=str(msg["reason_code"]),
        target_entity_id=str(msg.get("entity_id") or ""),
        ha_device_id=str(msg.get("ha_device_id") or ""),
        target_name=str(msg.get("device_name") or ""),
        room_name=str(msg.get("room_name") or ""),
        failed_items=sanitized_items or None,
        is_manual=True,
        initiator_user_key=user_key,
        source_device_id=msg.get("source_device_id"),
    )
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PUSH_REGISTER_MANUAL_INTENT,
        vol.Required("entity_id"): str,
        vol.Optional("device_id"): vol.Any(str, None),
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_push_register_manual_intent(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Register short-lived intent linking a manual script/scene/automation run to caller."""
    monitor = _get_control_failure_monitor(hass)
    if monitor is None:
        connection.send_error(msg["id"], "not_loaded", "Push module is not loaded.")
        return

    entity_id = str(msg.get("entity_id") or "").strip()
    if not entity_id:
        connection.send_error(msg["id"], "invalid_payload", "entity_id must not be empty.")
        return

    family_token = _extract_family_token(msg)
    user_key, auth_err = await _resolve_request_user_key(
        hass, connection, family_token
    )
    if auth_err is not None or user_key is None:
        code = "invalid_sora_token" if family_token else "unauthorized"
        connection.send_error(msg["id"], code, auth_err or "Invalid credentials.")
        return

    monitor.register_manual_intent(
        entity_id=entity_id,
        user_key=user_key,
        device_id=msg.get("device_id"),
    )
    connection.send_result(msg["id"], {"registered": True})


def async_register_push_commands(hass: HomeAssistant) -> None:
    """Register push WebSocket API commands."""
    websocket_api.async_register_command(hass, ws_push_register)
    websocket_api.async_register_command(hass, ws_push_unregister)
    websocket_api.async_register_command(hass, ws_push_status)
    websocket_api.async_register_command(hass, ws_push_test)
    websocket_api.async_register_command(hass, ws_push_thresholds_get)
    websocket_api.async_register_command(hass, ws_push_thresholds_set)
    websocket_api.async_register_command(hass, ws_push_user_prefs_get)
    websocket_api.async_register_command(hass, ws_push_user_prefs_set)
    websocket_api.async_register_command(hass, ws_push_history_list)
    websocket_api.async_register_command(hass, ws_push_history_mark_read)
    websocket_api.async_register_command(hass, ws_push_history_delete)
    websocket_api.async_register_command(hass, ws_push_admin_config_get)
    websocket_api.async_register_command(hass, ws_push_admin_config_set)
    websocket_api.async_register_command(hass, ws_push_admin_config_clear)
    websocket_api.async_register_command(hass, ws_push_admin_devices_list)
    websocket_api.async_register_command(hass, ws_push_admin_device_delete)
    websocket_api.async_register_command(hass, ws_push_admin_policy_get)
    websocket_api.async_register_command(hass, ws_push_admin_policy_set)
    websocket_api.async_register_command(hass, ws_push_report_control_failure)
    websocket_api.async_register_command(hass, ws_push_register_manual_intent)
