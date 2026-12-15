"""WebSocket commands for Family authentication and permissions."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..const import DOMAIN, UNASSIGNED_AREA_ID
from .models import AuthValidationError
from .scope_analyzer import ScopeAnalyzer
from .store import (
    AccountDisabledError,
    AccountNotFoundError,
    DuplicateUsernameError,
    FamilyAuthStoreManager,
    _UNSET,
    InvalidCredentialsError,
    InvalidFamilyTokenError,
    OtpNotFoundError,
    SessionNotFoundError,
)

WS_TYPE_OTP_CREATE = f"{DOMAIN}/auth/otp/create"
WS_TYPE_OTP_LIST = f"{DOMAIN}/auth/otp/list"
WS_TYPE_OTP_REVOKE = f"{DOMAIN}/auth/otp/revoke"
WS_TYPE_ACCOUNTS_LIST = f"{DOMAIN}/auth/accounts/list"
WS_TYPE_ACCOUNTS_CREATE = f"{DOMAIN}/auth/accounts/create"
WS_TYPE_ACCOUNTS_UPDATE = f"{DOMAIN}/auth/accounts/update"
WS_TYPE_ACCOUNTS_RESET_PASSWORD = f"{DOMAIN}/auth/accounts/reset_password"
WS_TYPE_ACCOUNTS_DELETE = f"{DOMAIN}/auth/accounts/delete"
WS_TYPE_SESSIONS_LIST = f"{DOMAIN}/auth/sessions/list"
WS_TYPE_SESSIONS_REVOKE = f"{DOMAIN}/auth/sessions/revoke"

WS_TYPE_LOGIN = f"{DOMAIN}/auth/login"
WS_TYPE_ME = f"{DOMAIN}/auth/me"
WS_TYPE_LOGOUT = f"{DOMAIN}/auth/logout"
WS_TYPE_CHANGE_PASSWORD = f"{DOMAIN}/auth/change_password"
WS_TYPE_SCOPE_METADATA = f"{DOMAIN}/auth/scope_metadata"

_require_admin = getattr(websocket_api, "require_admin", lambda fn: fn)

AUTH_WS_COMMANDS = (
    WS_TYPE_OTP_CREATE,
    WS_TYPE_OTP_LIST,
    WS_TYPE_OTP_REVOKE,
    WS_TYPE_ACCOUNTS_LIST,
    WS_TYPE_ACCOUNTS_CREATE,
    WS_TYPE_ACCOUNTS_UPDATE,
    WS_TYPE_ACCOUNTS_RESET_PASSWORD,
    WS_TYPE_ACCOUNTS_DELETE,
    WS_TYPE_SESSIONS_LIST,
    WS_TYPE_SESSIONS_REVOKE,
    WS_TYPE_LOGIN,
    WS_TYPE_ME,
    WS_TYPE_LOGOUT,
    WS_TYPE_CHANGE_PASSWORD,
    WS_TYPE_SCOPE_METADATA,
)


def _get_auth_manager(hass: HomeAssistant) -> FamilyAuthStoreManager | None:
    domain_data = hass.data.get(DOMAIN)
    manager = domain_data.get("auth_manager") if isinstance(domain_data, dict) else None
    return manager if isinstance(manager, FamilyAuthStoreManager) else None


def _extract_family_token(msg: dict[str, Any]) -> str:
    """Return family_token (preferred) or legacy sora_token from a WS message."""
    for key in ("family_token", "sora_token"):
        val = msg.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _get_scope_analyzer(hass: HomeAssistant) -> ScopeAnalyzer:
    domain_data = hass.data.get(DOMAIN)
    analyzer = domain_data.get("scope_analyzer") if isinstance(domain_data, dict) else None
    if isinstance(analyzer, ScopeAnalyzer):
        return analyzer
    return ScopeAnalyzer(hass)


def _list_ha_areas(hass: HomeAssistant) -> list[dict[str, str]]:
    areas: list[dict[str, str]] = []
    try:
        from homeassistant.helpers import area_registry as ar

        reg = ar.async_get(hass)
        if reg is not None and hasattr(reg, "async_list_areas"):
            for area in reg.async_list_areas():
                areas.append({"area_id": str(area.id), "name": str(area.name)})
    except Exception:
        pass
    areas.sort(key=lambda item: item["name"].lower())
    areas.append({"area_id": UNASSIGNED_AREA_ID, "name": "Chưa phân phòng"})
    return areas


def _list_ha_device_trackers(hass: HomeAssistant) -> list[dict[str, str]]:
    """Return sorted list of `device_tracker.*` states for member binding."""
    trackers: dict[str, dict[str, str]] = {}
    try:
        states_api = getattr(hass, "states", None)
        async_all = getattr(states_api, "async_all", None) if states_api is not None else None
        if callable(async_all):
            for st in async_all():
                eid = str(getattr(st, "entity_id", "") or "").strip()
                eid_lower = eid.lower()
                if not eid_lower.startswith("device_tracker."):
                    continue
                if eid_lower in trackers:
                    continue
                attrs = getattr(st, "attributes", None)
                attrs = attrs if isinstance(attrs, dict) else {}
                name = str(attrs.get("friendly_name") or eid).strip() or eid
                state = str(getattr(st, "state", "") or "").strip()
                trackers[eid_lower] = {
                    "entity_id": eid_lower,
                    "name": name,
                    "state": state,
                }
    except Exception:
        pass
    return sorted(trackers.values(), key=lambda item: (item["name"].lower(), item["entity_id"]))


# ---------------------------------------------------------------------------
# Admin-only WS commands
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_OTP_CREATE,
        vol.Optional("note", default=""): str,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_auth_otp_create(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    user = getattr(connection, "user", None)
    user_id = getattr(user, "id", None) if user is not None else None
    result = await manager.async_create_otp(
        note=msg.get("note", ""),
        created_by_user_id=user_id,
    )
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_OTP_LIST})
@_require_admin
@websocket_api.async_response
async def ws_auth_otp_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    otps = await manager.async_list_otps()
    connection.send_result(msg["id"], {"otps": otps})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_OTP_REVOKE,
        vol.Required("otp_id"): str,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_auth_otp_revoke(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    try:
        await manager.async_revoke_otp(msg["otp_id"])
    except OtpNotFoundError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    connection.send_result(msg["id"], {"revoked": True})


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_ACCOUNTS_LIST})
@_require_admin
@websocket_api.async_response
async def ws_auth_accounts_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    accounts = await manager.async_list_accounts()
    areas = _list_ha_areas(hass)
    device_trackers = _list_ha_device_trackers(hass)
    connection.send_result(
        msg["id"],
        {"accounts": accounts, "areas": areas, "device_trackers": device_trackers},
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_ACCOUNTS_CREATE,
        vol.Required("username"): str,
        vol.Required("display_name"): str,
        vol.Required("password"): str,
        vol.Optional("enabled", default=True): bool,
        vol.Optional("permissions", default={}): dict,
        vol.Optional("tracker_entity_id"): vol.Any(str, None),
        vol.Optional("notify_presence", default=True): bool,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_auth_accounts_create(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    try:
        account = await manager.async_create_account(
            username=msg["username"],
            display_name=msg["display_name"],
            password=msg["password"],
            enabled=msg.get("enabled", True),
            permissions=msg.get("permissions"),
            tracker_entity_id=msg.get("tracker_entity_id"),
            notify_presence=msg.get("notify_presence", True),
        )
    except DuplicateUsernameError as err:
        connection.send_error(msg["id"], "duplicate_username", str(err))
        return
    except AuthValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return
    connection.send_result(msg["id"], {"account": account})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_ACCOUNTS_UPDATE,
        vol.Required("account_id"): str,
        vol.Optional("display_name"): str,
        vol.Optional("enabled"): bool,
        vol.Optional("permissions"): dict,
        vol.Optional("tracker_entity_id"): vol.Any(str, None),
        vol.Optional("notify_presence"): bool,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_auth_accounts_update(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    try:
        account = await manager.async_update_account(
            account_id=msg["account_id"],
            display_name=msg.get("display_name"),
            enabled=msg.get("enabled"),
            permissions=msg.get("permissions"),
            tracker_entity_id=msg["tracker_entity_id"] if "tracker_entity_id" in msg else _UNSET,
            notify_presence=msg.get("notify_presence"),
        )
    except AccountNotFoundError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    except AuthValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return
    connection.send_result(msg["id"], {"account": account})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_ACCOUNTS_RESET_PASSWORD,
        vol.Required("account_id"): str,
        vol.Required("new_password"): str,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_auth_accounts_reset_password(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    try:
        await manager.async_reset_password(msg["account_id"], msg["new_password"])
    except AccountNotFoundError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    except AuthValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return
    connection.send_result(msg["id"], {"updated": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_ACCOUNTS_DELETE,
        vol.Required("account_id"): str,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_auth_accounts_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    try:
        await manager.async_delete_account(msg["account_id"])
    except AccountNotFoundError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return

    domain_data = hass.data.get(DOMAIN)
    cloud_sync_mgr = domain_data.get("cloud_sync_manager") if isinstance(domain_data, dict) else None
    if cloud_sync_mgr is not None:
        if hasattr(cloud_sync_mgr, "async_delete_all_user_profiles_for_user"):
            await cloud_sync_mgr.async_delete_all_user_profiles_for_user(f"family:{msg['account_id']}")
            await cloud_sync_mgr.async_delete_all_user_profiles_for_user(f"sora:{msg['account_id']}")
        else:
            await cloud_sync_mgr.async_delete_user_profile(f"family:{msg['account_id']}")
            await cloud_sync_mgr.async_delete_user_profile(f"sora:{msg['account_id']}")

    connection.send_result(msg["id"], {"deleted": True})


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_SESSIONS_LIST})
@_require_admin
@websocket_api.async_response
async def ws_auth_sessions_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    sessions = await manager.async_list_sessions()
    connection.send_result(msg["id"], {"sessions": sessions})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_SESSIONS_REVOKE,
        vol.Required("session_id"): str,
        vol.Optional("revoke_ha_token", default=False): bool,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_auth_sessions_revoke(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    try:
        revoked_sess = await manager.async_revoke_session(msg["session_id"])
    except SessionNotFoundError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return

    if msg.get("revoke_ha_token") and revoked_sess.ha_refresh_token_id:
        auth_mgr = getattr(hass, "auth", None)
        if auth_mgr is not None and hasattr(auth_mgr, "async_get_refresh_token"):
            rt = auth_mgr.async_get_refresh_token(revoked_sess.ha_refresh_token_id)
            if rt is not None and hasattr(auth_mgr, "async_remove_refresh_token"):
                auth_mgr.async_remove_refresh_token(rt)

    connection.send_result(msg["id"], {"revoked": True})


# ---------------------------------------------------------------------------
# Family Session WS commands
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_LOGIN,
        vol.Required("username"): str,
        vol.Required("password"): str,
        vol.Optional("device_name", default="Unknown Device"): str,
        vol.Optional("app_version", default=""): str,
        vol.Optional("verification_code"): vol.Any(None, str),
    }
)
@websocket_api.async_response
async def ws_auth_login(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    try:
        result = await manager.async_login(
            username=msg["username"],
            password=msg["password"],
            device_name=msg.get("device_name", "Unknown Device"),
            app_version=msg.get("app_version", ""),
            verification_code=msg.get("verification_code"),
        )
    except InvalidCredentialsError as err:
        connection.send_error(msg["id"], "invalid_credentials", str(err))
        return
    except AccountDisabledError as err:
        connection.send_error(msg["id"], "account_disabled", str(err))
        return

    scope_metadata = {
        "entity_referenced_areas": _get_scope_analyzer(
            hass
        ).analyze_entity_referenced_areas()
    }
    connection.send_result(
        msg["id"],
        {
            **result,
            "scope_metadata": scope_metadata,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_ME,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_auth_me(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    token = _extract_family_token(msg)
    if not token:
        connection.send_error(msg["id"], "invalid_sora_token", "Missing family_token or sora_token.")
        return
    try:
        result = await manager.async_get_me(token)
    except InvalidFamilyTokenError as err:
        connection.send_error(msg["id"], "invalid_sora_token", str(err))
        return
    except AccountDisabledError as err:
        connection.send_error(msg["id"], "account_disabled", str(err))
        return

    scope_metadata = {
        "entity_referenced_areas": _get_scope_analyzer(
            hass
        ).analyze_entity_referenced_areas()
    }
    connection.send_result(
        msg["id"],
        {
            **result,
            "scope_metadata": scope_metadata,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_LOGOUT,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_auth_logout(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    token = _extract_family_token(msg)
    if not token:
        connection.send_error(msg["id"], "invalid_sora_token", "Missing family_token or sora_token.")
        return
    try:
        await manager.async_logout(token)
    except (InvalidFamilyTokenError, AccountDisabledError) as err:
        connection.send_error(msg["id"], "invalid_sora_token", str(err))
        return
    connection.send_result(msg["id"], {"logged_out": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_CHANGE_PASSWORD,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
        vol.Required("current_password"): str,
        vol.Required("new_password"): str,
    }
)
@websocket_api.async_response
async def ws_auth_change_password(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _get_auth_manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    token = _extract_family_token(msg)
    if not token:
        connection.send_error(msg["id"], "invalid_sora_token", "Missing family_token or sora_token.")
        return
    try:
        await manager.async_change_password(
            token,
            current_password=msg["current_password"],
            new_password=msg["new_password"],
        )
    except InvalidFamilyTokenError as err:
        connection.send_error(msg["id"], "invalid_sora_token", str(err))
        return
    except AccountDisabledError as err:
        connection.send_error(msg["id"], "account_disabled", str(err))
        return
    except InvalidCredentialsError as err:
        connection.send_error(msg["id"], "invalid_credentials", str(err))
        return
    except AuthValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return
    connection.send_result(msg["id"], {"changed": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_SCOPE_METADATA,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_auth_scope_metadata(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    auth_manager = _get_auth_manager(hass)
    if auth_manager is None:
        connection.send_error(msg["id"], "not_ready", "Auth manager is not initialized.")
        return
    token = _extract_family_token(msg)
    if not token:
        connection.send_error(msg["id"], "invalid_sora_token", "Missing family_token or sora_token.")
        return
    try:
        await auth_manager.async_resolve_account_id(token)
    except InvalidFamilyTokenError as err:
        connection.send_error(msg["id"], "invalid_sora_token", str(err))
        return
    except AccountDisabledError as err:
        connection.send_error(msg["id"], "account_disabled", str(err))
        return

    metadata = _get_scope_analyzer(hass).analyze_entity_referenced_areas()
    connection.send_result(msg["id"], {"entity_referenced_areas": metadata})


def async_register_auth_commands(hass: HomeAssistant) -> None:
    """Register all Family auth WebSocket commands."""
    for handler in (
        ws_auth_otp_create,
        ws_auth_otp_list,
        ws_auth_otp_revoke,
        ws_auth_accounts_list,
        ws_auth_accounts_create,
        ws_auth_accounts_update,
        ws_auth_accounts_reset_password,
        ws_auth_accounts_delete,
        ws_auth_sessions_list,
        ws_auth_sessions_revoke,
        ws_auth_login,
        ws_auth_me,
        ws_auth_logout,
        ws_auth_change_password,
        ws_auth_scope_metadata,
    ):
        websocket_api.async_register_command(hass, handler)
