"""WebSocket commands for Hina Companion 2-tier realtime Cloud Sync."""

from __future__ import annotations

import copy
import time
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..auth.store import (
    AccountDisabledError,
    FamilyAuthStoreManager,
    InvalidFamilyTokenError,
)
from ..const import (
    DOMAIN,
    EVENT_HOME_CONFIG_UPDATED,
    EVENT_USER_PROFILE_UPDATED,
    PUSH_DEFAULT_COOLDOWN_SECONDS,
    PUSH_DEFAULT_ENABLED_ALERT_TYPES,
)
from ..push.models import UserPushPreferences, build_push_user_key
from ..push.websocket import _resolve_device_key_area_id
from .models import (
    CloudSyncPayloadTooLargeError,
    CloudSyncValidationError,
    HOME_CONFIG_SCHEMA,
    HOME_SUBMAP_TO_SECTION,
    normalize_app_id,
)
from .store import CloudSyncStoreManager

WS_TYPE_PROFILE_GET = f"{DOMAIN}/profile/get"
WS_TYPE_PROFILE_PATCH = f"{DOMAIN}/profile/patch"
WS_TYPE_PROFILE_ADMIN_LIST = f"{DOMAIN}/profile/admin/list"
WS_TYPE_PROFILE_ADMIN_GET = f"{DOMAIN}/profile/admin/get"
WS_TYPE_PROFILE_ADMIN_DELETE = f"{DOMAIN}/profile/admin/delete"

WS_TYPE_HOME_CONFIG_GET = f"{DOMAIN}/home_config/get"
WS_TYPE_HOME_CONFIG_PATCH = f"{DOMAIN}/home_config/patch"
WS_TYPE_HOME_CONFIG_ADMIN_GET = f"{DOMAIN}/home_config/admin/get"
WS_TYPE_HOME_CONFIG_ADMIN_RESET = f"{DOMAIN}/home_config/admin/reset"

CLOUD_SYNC_WS_COMMANDS = (
    WS_TYPE_PROFILE_GET,
    WS_TYPE_PROFILE_PATCH,
    WS_TYPE_PROFILE_ADMIN_LIST,
    WS_TYPE_PROFILE_ADMIN_GET,
    WS_TYPE_PROFILE_ADMIN_DELETE,
    WS_TYPE_HOME_CONFIG_GET,
    WS_TYPE_HOME_CONFIG_PATCH,
    WS_TYPE_HOME_CONFIG_ADMIN_GET,
    WS_TYPE_HOME_CONFIG_ADMIN_RESET,
)

_require_admin = getattr(websocket_api, "require_admin", lambda fn: fn)


def _get_cloud_sync_manager(hass: HomeAssistant) -> CloudSyncStoreManager | None:
    domain_data = hass.data.get(DOMAIN)
    mgr = domain_data.get("cloud_sync_manager") if isinstance(domain_data, dict) else None
    return mgr if isinstance(mgr, CloudSyncStoreManager) else None


def _get_auth_manager(hass: HomeAssistant) -> FamilyAuthStoreManager | None:
    domain_data = hass.data.get(DOMAIN)
    mgr = domain_data.get("auth_manager") if isinstance(domain_data, dict) else None
    return mgr if isinstance(mgr, FamilyAuthStoreManager) else None


def _extract_family_token(msg: dict[str, Any]) -> str | None:
    for key in ("family_token", "sora_token"):
        val = msg.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _get_push_store(hass: HomeAssistant) -> Any | None:
    domain_data = hass.data.get(DOMAIN)
    return domain_data.get("push_store") if isinstance(domain_data, dict) else None


async def _resolve_caller_context(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    family_token: Any,
    *,
    allow_revoked_grace: bool = False,
) -> tuple[str | None, bool, bool, set[str], bool, tuple[str, str] | None]:
    """Resolve `(user_key, is_family, all_rooms, allowed_area_ids, modify_devices, error)`.

    `error` is `(code, message)` when authentication fails.
    """
    if isinstance(family_token, str) and family_token.strip():
        clean_token = family_token.strip()
        auth_mgr = _get_auth_manager(hass)
        if auth_mgr is None:
            return None, True, False, set(), False, ("not_ready", "Family auth module is not loaded.")

        if allow_revoked_grace:
            try:
                account_id = await auth_mgr.async_resolve_account_id_for_profile_save(clean_token)
            except InvalidFamilyTokenError as err:
                return None, True, False, set(), False, ("invalid_sora_token", str(err))
            except AccountDisabledError as err:
                return None, True, False, set(), False, ("account_disabled", str(err))

            _, all_rooms, allowed_areas, modify_devices = auth_mgr.get_live_access_context(account_id)
            return (
                build_push_user_key(None, account_id),
                True,
                all_rooms,
                set(allowed_areas),
                modify_devices,
                None,
            )

        try:
            me = await auth_mgr.async_get_me(clean_token)
        except InvalidFamilyTokenError as err:
            return None, True, False, set(), False, ("invalid_sora_token", str(err))
        except AccountDisabledError as err:
            return None, True, False, set(), False, ("account_disabled", str(err))

        acc = me.get("account") or {}
        account_id = str(acc.get("account_id") or "")
        perms = acc.get("permissions") or {}
        all_rooms = bool(perms.get("all_rooms", False))
        allowed_areas = {
            str(a) for a in (perms.get("allowed_area_ids") or []) if isinstance(a, str)
        }
        modify_devices = bool(perms.get("modify_devices", False))
        return (
            build_push_user_key(None, account_id),
            True,
            all_rooms,
            allowed_areas,
            modify_devices,
            None,
        )

    user = getattr(connection, "user", None)
    ha_user_id = getattr(user, "id", None) if user is not None else None
    is_admin = bool(getattr(user, "is_admin", True)) if user is not None else True
    return (
        build_push_user_key(str(ha_user_id) if ha_user_id else None, None),
        False,
        True,
        set(),
        is_admin,
        None,
    )


def _filter_home_sections_by_areas(
    hass: HomeAssistant,
    sections: dict[str, dict[str, dict[str, Any]]],
    allowed_area_ids: set[str],
) -> dict[str, dict[str, dict[str, Any]]]:
    filtered: dict[str, dict[str, dict[str, Any]]] = {}
    for sec_name, sub_maps in HOME_CONFIG_SCHEMA.items():
        raw_sec = sections.get(sec_name) or {}
        out_sec: dict[str, dict[str, Any]] = {}
        for sub_name in sub_maps:
            raw_sub = raw_sec.get(sub_name) or {}
            out_sub: dict[str, Any] = {}
            for dev_key, val in raw_sub.items():
                area_id = _resolve_device_key_area_id(hass, dev_key)
                if area_id is not None and area_id in allowed_area_ids:
                    out_sub[dev_key] = copy.deepcopy(val)
            out_sec[sub_name] = out_sub
        filtered[sec_name] = out_sec
    return filtered


def _collect_patch_device_keys(
    sections: dict[str, Any] | None,
    removals: dict[str, Any] | None,
) -> set[str]:
    keys: set[str] = set()
    if isinstance(sections, dict):
        for sec_val in sections.values():
            if not isinstance(sec_val, dict):
                continue
            for sub_val in sec_val.values():
                if not isinstance(sub_val, dict):
                    continue
                for dev_key in sub_val.keys():
                    if isinstance(dev_key, str) and dev_key.strip():
                        keys.add(dev_key.strip())
    if isinstance(removals, dict):
        for rem_keys in removals.values():
            if not isinstance(rem_keys, list):
                continue
            for dev_key in rem_keys:
                if isinstance(dev_key, str) and dev_key.strip():
                    keys.add(dev_key.strip())
    return keys


def _count_home_config_entries(sections: dict[str, Any]) -> tuple[int, int]:
    dev_sec = sections.get("device_customizations") or {}
    scene_sec = sections.get("scene_buttons") or {}
    dev_count = sum(len(v) for v in dev_sec.values() if isinstance(v, dict))
    scene_count = sum(len(v) for v in scene_sec.values() if isinstance(v, dict))
    return dev_count, scene_count


# ---------------------------------------------------------------------------
# User & Family Endpoints
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PROFILE_GET,
        vol.Optional("app_id"): vol.Any(str, None),
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_profile_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_cloud_sync_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_ready", "Cloud sync manager not initialized.")
        return

    user_key, _, _, _, _, auth_err = await _resolve_caller_context(
        hass, connection, _extract_family_token(msg)
    )
    if auth_err is not None or user_key is None:
        code, message = auth_err or ("invalid_sora_token", "Invalid credentials.")
        connection.send_error(msg["id"], code, message)
        return

    try:
        result = await mgr.async_get_user_profile(
            user_key,
            app_id=msg.get("app_id"),
            include_sections=True,
        )
    except CloudSyncValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PROFILE_PATCH,
        vol.Optional("app_id"): vol.Any(str, None),
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
        vol.Optional("device_id", default=""): str,
        vol.Optional("device_name", default=""): str,
        vol.Optional("app_version", default=""): str,
        vol.Required("sections"): dict,
        vol.Optional("seed_only", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_profile_patch(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_cloud_sync_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_ready", "Cloud sync manager not initialized.")
        return

    user_key, _, _, _, _, auth_err = await _resolve_caller_context(
        hass, connection, _extract_family_token(msg), allow_revoked_grace=True
    )
    if auth_err is not None or user_key is None:
        code, message = auth_err or ("invalid_sora_token", "Invalid credentials.")
        connection.send_error(msg["id"], code, message)
        return

    try:
        result, changed = await mgr.async_patch_user_profile(
            user_key,
            sections=msg["sections"],
            device_id=msg.get("device_id", ""),
            device_name=msg.get("device_name", ""),
            app_version=msg.get("app_version", ""),
            seed_only=bool(msg.get("seed_only", False)),
            app_id=msg.get("app_id"),
        )
    except CloudSyncPayloadTooLargeError as err:
        connection.send_error(msg["id"], "payload_too_large", str(err))
        return
    except CloudSyncValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return

    if changed:
        bus = getattr(hass, "bus", None)
        if bus is not None and hasattr(bus, "async_fire"):
            event_payload: dict[str, Any] = {
                "user_key": result["user_key"],
                "revision": result["revision"],
                "updated_at": result["updated_at"],
                "source_device_id": result["source_device_id"],
                "sections": result["sections"],
            }
            if result.get("app_id"):
                event_payload["app_id"] = result["app_id"]
            bus.async_fire(EVENT_USER_PROFILE_UPDATED, event_payload)

    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_HOME_CONFIG_GET,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_home_config_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_cloud_sync_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_ready", "Cloud sync manager not initialized.")
        return

    _, is_family, all_rooms, allowed_areas, _, auth_err = await _resolve_caller_context(
        hass, connection, _extract_family_token(msg)
    )
    if auth_err is not None:
        connection.send_error(msg["id"], auth_err[0], auth_err[1])
        return

    result = await mgr.async_get_home_config()
    if is_family and not all_rooms:
        result["sections"] = _filter_home_sections_by_areas(
            hass, result["sections"], allowed_areas
        )
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_HOME_CONFIG_PATCH,
        vol.Optional("family_token"): vol.Any(str, None),
        vol.Optional("sora_token"): vol.Any(str, None),
        vol.Optional("device_id", default=""): str,
        vol.Optional("device_name", default=""): str,
        vol.Optional("app_version", default=""): str,
        vol.Optional("sections"): dict,
        vol.Optional("removals"): dict,
        vol.Optional("seed_only", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_home_config_patch(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_cloud_sync_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_ready", "Cloud sync manager not initialized.")
        return

    _, is_family, all_rooms, allowed_areas, modify_devices, auth_err = await _resolve_caller_context(
        hass, connection, _extract_family_token(msg)
    )
    if auth_err is not None:
        connection.send_error(msg["id"], auth_err[0], auth_err[1])
        return

    if not modify_devices:
        connection.send_error(
            msg["id"],
            "forbidden",
            "modify_devices or admin privileges required to update home config.",
        )
        return

    sections_arg = msg.get("sections")
    removals_arg = msg.get("removals")
    if is_family and not all_rooms:
        for dev_key in _collect_patch_device_keys(sections_arg, removals_arg):
            area_id = _resolve_device_key_area_id(hass, dev_key)
            if area_id is None or area_id not in allowed_areas:
                connection.send_error(
                    msg["id"],
                    "forbidden",
                    f"Device '{dev_key}' is outside allowed rooms.",
                )
                return

    try:
        result, changed, changed_sections, applied_removals = await mgr.async_patch_home_config(
            sections=sections_arg,
            removals=removals_arg,
            device_id=msg.get("device_id", ""),
            device_name=msg.get("device_name", ""),
            app_version=msg.get("app_version", ""),
            seed_only=bool(msg.get("seed_only", False)),
        )
    except CloudSyncPayloadTooLargeError as err:
        connection.send_error(msg["id"], "payload_too_large", str(err))
        return
    except CloudSyncValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return

    if changed:
        bus = getattr(hass, "bus", None)
        if bus is not None and hasattr(bus, "async_fire"):
            bus.async_fire(
                EVENT_HOME_CONFIG_UPDATED,
                {
                    "revision": result["revision"],
                    "updated_at": result["updated_at"],
                    "source_device_id": result["source_device_id"],
                    "sections": changed_sections,
                    "removals": applied_removals,
                    "reset": False,
                },
            )

    if is_family and not all_rooms:
        result = {
            **result,
            "sections": _filter_home_sections_by_areas(
                hass, result["sections"], allowed_areas
            ),
        }
    connection.send_result(msg["id"], result)


# ---------------------------------------------------------------------------
# Admin-only Endpoints (HA Panel)
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PROFILE_ADMIN_LIST,
        vol.Optional("app_id"): vol.Any(str, None),
    }
)
@_require_admin
@websocket_api.async_response
async def ws_profile_admin_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_cloud_sync_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_ready", "Cloud sync manager not initialized.")
        return

    try:
        app_filter = normalize_app_id(msg.get("app_id"))
    except CloudSyncValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return

    ha_users_by_id: dict[str, str] = {}
    auth_component = getattr(hass, "auth", None)
    if auth_component is not None and hasattr(auth_component, "async_get_users"):
        try:
            for user in await auth_component.async_get_users():
                uid = getattr(user, "id", None)
                uname = getattr(user, "name", None)
                if uid:
                    ha_users_by_id[str(uid)] = str(uname or uid)
        except Exception:
            pass

    family_accounts_by_id: dict[str, dict[str, Any]] = {}
    auth_mgr = _get_auth_manager(hass)
    if auth_mgr is not None:
        for acc in await auth_mgr.async_list_accounts():
            acc_id = acc.get("account_id")
            if isinstance(acc_id, str) and acc_id:
                family_accounts_by_id[acc_id] = acc

    profiles = await mgr.async_list_user_profiles(app_id=app_filter)
    enriched: list[dict[str, Any]] = []
    for item in profiles:
        uk = str(item.get("user_key") or "")
        if uk.startswith("family:") or uk.startswith("sora:"):
            acc_id = uk.split(":", 1)[1]
            acc = family_accounts_by_id.get(acc_id)
            enriched.append(
                {
                    **item,
                    "user_type": "family",
                    "username": acc.get("username", "") if acc else "",
                    "display_name": acc.get("display_name", "") if acc else uk,
                    "enabled": bool(acc.get("enabled", False)) if acc else False,
                }
            )
        else:
            ha_id = uk[3:] if uk.startswith("ha:") else uk
            display = ha_users_by_id.get(ha_id, "Home Assistant Admin" if ha_id == "default" else uk)
            enriched.append(
                {
                    **item,
                    "user_type": "admin",
                    "username": "",
                    "display_name": display,
                    "enabled": True,
                }
            )

    connection.send_result(msg["id"], {"profiles": enriched})


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PROFILE_ADMIN_GET,
        vol.Required("user_key"): str,
        vol.Optional("app_id"): vol.Any(str, None),
        vol.Optional("include_payload", default=True): bool,
    }
)
@_require_admin
@websocket_api.async_response
async def ws_profile_admin_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_cloud_sync_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_ready", "Cloud sync manager not initialized.")
        return

    try:
        clean_app = normalize_app_id(msg.get("app_id"))
    except CloudSyncValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return

    try:
        user_key = str(msg["user_key"]).strip()
        result = await mgr.async_get_user_profile(
            user_key,
            app_id=clean_app,
            include_sections=bool(msg.get("include_payload", True)),
        )
    except CloudSyncValidationError as err:
        connection.send_error(msg["id"], "invalid_user_key", str(err))
        return

    push_store = _get_push_store(hass)
    if push_store is not None and hasattr(push_store, "get_user_prefs"):
        user_prefs = push_store.get_user_prefs(user_key)
        if user_prefs is None and ":" in user_key:
            prefix, raw_id = user_key.split(":", 1)
            if prefix == "family":
                user_prefs = push_store.get_user_prefs(f"sora:{raw_id}")
            elif prefix == "sora":
                user_prefs = push_store.get_user_prefs(f"family:{raw_id}")
        result["push_user_prefs"] = (
            user_prefs.to_dict()
            if user_prefs is not None
            else UserPushPreferences(
                cooldown_seconds=PUSH_DEFAULT_COOLDOWN_SECONDS,
            ).to_dict()
        )

    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_TYPE_PROFILE_ADMIN_DELETE,
        vol.Required("user_key"): str,
        vol.Optional("app_id"): vol.Any(str, None),
    }
)
@_require_admin
@websocket_api.async_response
async def ws_profile_admin_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_cloud_sync_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_ready", "Cloud sync manager not initialized.")
        return

    try:
        clean_app = normalize_app_id(msg.get("app_id"))
    except CloudSyncValidationError as err:
        connection.send_error(msg["id"], "validation_error", str(err))
        return

    user_key = msg["user_key"].strip()
    try:
        deleted = await mgr.async_delete_user_profile(user_key, app_id=clean_app)
    except CloudSyncValidationError as err:
        connection.send_error(msg["id"], "invalid_user_key", str(err))
        return

    connection.send_result(
        msg["id"],
        {"deleted": deleted, "user_key": user_key, "app_id": clean_app},
    )


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_HOME_CONFIG_ADMIN_GET})
@_require_admin
@websocket_api.async_response
async def ws_home_config_admin_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_cloud_sync_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_ready", "Cloud sync manager not initialized.")
        return

    result = await mgr.async_get_home_config()
    dev_count, scene_count = _count_home_config_entries(result.get("sections") or {})
    push_store = _get_push_store(hass)
    if push_store is not None and hasattr(push_store, "get_shared_thresholds"):
        shared_thresholds = push_store.get_shared_thresholds().to_dict()
    else:
        shared_thresholds = {
            "temp_humidity": {},
            "outlet_current": {},
            "lock_open": {},
            "air_quality": {},
            "tracker_zone": {},
            "water_level": {},
            "soil_moisture": {},
            "updated_at": 0,
        }
    alert_thresholds_count = sum(
        len(shared_thresholds.get(k) or {})
        for k in ("temp_humidity", "outlet_current", "lock_open", "air_quality", "tracker_zone", "water_level", "soil_moisture")
    )
    connection.send_result(
        msg["id"],
        {
            **result,
            "alert_thresholds": shared_thresholds,
            "device_customizations_count": dev_count,
            "scene_buttons_count": scene_count,
            "alert_thresholds_count": alert_thresholds_count,
        },
    )


@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_HOME_CONFIG_ADMIN_RESET})
@_require_admin
@websocket_api.async_response
async def ws_home_config_admin_reset(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_cloud_sync_manager(hass)
    if mgr is None:
        connection.send_error(msg["id"], "not_ready", "Cloud sync manager not initialized.")
        return

    res = await mgr.async_reset_home_config()
    if res.get("reset"):
        bus = getattr(hass, "bus", None)
        if bus is not None and hasattr(bus, "async_fire"):
            bus.async_fire(
                EVENT_HOME_CONFIG_UPDATED,
                {
                    "revision": 0,
                    "updated_at": int(res.get("updated_at") or int(time.time() * 1000)),
                    "source_device_id": "admin_panel",
                    "sections": {
                        "device_customizations": {},
                        "scene_buttons": {},
                    },
                    "removals": {sub: [] for sub in HOME_SUBMAP_TO_SECTION},
                    "reset": True,
                },
            )
    connection.send_result(msg["id"], {"reset": bool(res.get("reset"))})


def async_register_cloud_sync_commands(hass: HomeAssistant) -> None:
    """Register all 2-tier Cloud Sync WebSocket commands with Home Assistant."""
    for handler in (
        ws_profile_get,
        ws_profile_patch,
        ws_profile_admin_list,
        ws_profile_admin_get,
        ws_profile_admin_delete,
        ws_home_config_get,
        ws_home_config_patch,
        ws_home_config_admin_get,
        ws_home_config_admin_reset,
    ):
        websocket_api.async_register_command(hass, handler)
