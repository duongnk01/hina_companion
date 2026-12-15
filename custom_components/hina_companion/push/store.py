"""Persistent storage manager for Hina Companion FCM config and registered devices."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..const import (
    DEVICE_THRESHOLDS_STORAGE_KEY,
    PUSH_ALERT_GROUPS,
    PUSH_CONFIG_STORAGE_KEY,
    PUSH_DEVICES_STORAGE_KEY,
    PUSH_GROUP_SAFETY,
    PUSH_GROUPS_VERSION,
    PUSH_MANDATORY_GROUPS,
    PUSH_STORAGE_VERSION,
    PUSH_USER_PREFS_STORAGE_KEY,
    PUSH_VALID_SCOPES,
)
from .models import (
    FcmServiceAccountConfig,
    HomeDeviceThresholds,
    HomePushPolicy,
    PushThresholds,
    RegisteredPushDevice,
    UserPushPreferences,
    alert_groups_from_legacy_alert_types,
    build_push_user_key,
    error_code_to_group,
    normalize_alert_groups,
    normalize_cooldown_seconds,
    normalize_offline_delay_minutes,
    sanitize_device_error_codes_map,
    sanitize_group_muted_until_map,
    validate_device_id,
)


def _now_ms() -> int:
    return int(time.time() * 1000)


class PushStoreManager:
    """Manages persistent FCM config and registered push devices in `.storage`."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._config_store: Store[dict[str, Any]] = Store(
            hass, PUSH_STORAGE_VERSION, PUSH_CONFIG_STORAGE_KEY
        )
        self._devices_store: Store[dict[str, Any]] = Store(
            hass, PUSH_STORAGE_VERSION, PUSH_DEVICES_STORAGE_KEY
        )
        self._thresholds_store: Store[dict[str, Any]] = Store(
            hass, PUSH_STORAGE_VERSION, DEVICE_THRESHOLDS_STORAGE_KEY
        )
        self._user_prefs_store: Store[dict[str, Any]] = Store(
            hass, PUSH_STORAGE_VERSION, PUSH_USER_PREFS_STORAGE_KEY
        )
        self._lock = asyncio.Lock()
        self._config: FcmServiceAccountConfig | None = None
        self._policy: HomePushPolicy = HomePushPolicy()
        self._shared_thresholds: HomeDeviceThresholds = HomeDeviceThresholds()
        self._devices: dict[str, RegisteredPushDevice] = {}
        self._user_prefs: dict[str, UserPushPreferences] = {}

    async def async_load(self) -> None:
        """Load persisted FCM configuration, policy, shared thresholds, and device registrations."""
        async with self._lock:
            raw_cfg = await self._config_store.async_load()
            if isinstance(raw_cfg, dict) and raw_cfg.get("project_id"):
                self._config = FcmServiceAccountConfig.from_dict(raw_cfg)
            else:
                self._config = None
            self._policy = HomePushPolicy.from_dict(
                raw_cfg.get("policy") if isinstance(raw_cfg, dict) else None
            )

            raw_thresh = await self._thresholds_store.async_load()
            self._shared_thresholds = HomeDeviceThresholds.from_dict(
                raw_thresh if isinstance(raw_thresh, dict) else None
            )

            raw_devs = await self._devices_store.async_load()
            loaded: dict[str, RegisteredPushDevice] = {}
            devs_migrated = False
            if isinstance(raw_devs, dict):
                items = raw_devs.get("devices")
                if isinstance(items, dict):
                    for dev_id, entry in items.items():
                        if isinstance(entry, dict):
                            raw_ver = entry.get("groups_version")
                            stored_ver = int(raw_ver) if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) else 1
                            if stored_ver < PUSH_GROUPS_VERSION:
                                devs_migrated = True
                            loaded[dev_id] = RegisteredPushDevice.from_dict(entry)
            self._devices = loaded
            if devs_migrated:
                await self._async_save_devices_locked()

            raw_user_prefs = await self._user_prefs_store.async_load()
            loaded_prefs: dict[str, UserPushPreferences] = {}
            prefs_migrated = False
            if isinstance(raw_user_prefs, dict):
                users = raw_user_prefs.get("users")
                if isinstance(users, dict):
                    for user_key, entry in users.items():
                        if isinstance(user_key, str) and isinstance(entry, dict):
                            raw_ver = entry.get("groups_version")
                            stored_ver = int(raw_ver) if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) else 1
                            if stored_ver < PUSH_GROUPS_VERSION:
                                prefs_migrated = True
                            loaded_prefs[user_key] = UserPushPreferences.from_dict(entry)
            self._user_prefs = loaded_prefs
            if prefs_migrated:
                await self._async_save_user_prefs_locked()

    @property
    def is_fcm_configured(self) -> bool:
        return self._config is not None

    def get_config(self) -> FcmServiceAccountConfig | None:
        return self._config

    def get_public_config(self) -> dict[str, Any]:
        if self._config is None:
            return {
                "configured": False,
                "project_id": None,
                "client_email": None,
                "updated_at": None,
                "last_verified_at": None,
                "last_error": None,
            }
        return self._config.to_public_dict()

    async def _async_save_config_locked(self) -> None:
        payload = self._config.to_storage_dict() if self._config is not None else {}
        payload["policy"] = self._policy.to_dict()
        await self._config_store.async_save(payload)

    def get_policy(self) -> HomePushPolicy:
        return self._policy

    async def async_update_policy(
        self,
        *,
        group_scopes: dict[str, str] | None = None,
        home_mandatory_groups: dict[str, bool] | None = None,
        home_mandatory_muted_until: dict[str, Any] | None = None,
        offline_delay_minutes: int | None = None,
        alert_scopes: dict[str, str] | None = None,
        home_mandatory_enabled: dict[str, bool] | None = None,
    ) -> HomePushPolicy:
        async with self._lock:
            merged = self._policy.to_dict()
            next_scopes = dict(merged["group_scopes"])
            if isinstance(alert_scopes, dict):
                for raw_key, scope_val in alert_scopes.items():
                    grp = error_code_to_group(raw_key)
                    if grp in PUSH_ALERT_GROUPS and isinstance(scope_val, str) and scope_val.strip() in PUSH_VALID_SCOPES:
                        next_scopes[grp] = scope_val.strip()
            if isinstance(group_scopes, dict):
                for raw_key, scope_val in group_scopes.items():
                    grp = error_code_to_group(raw_key)
                    if grp in PUSH_ALERT_GROUPS and isinstance(scope_val, str) and scope_val.strip() in PUSH_VALID_SCOPES:
                        next_scopes[grp] = scope_val.strip()
            merged["group_scopes"] = next_scopes

            next_mandatory = dict(merged["home_mandatory_groups"])
            if isinstance(home_mandatory_enabled, dict):
                for raw_key, enabled_val in home_mandatory_enabled.items():
                    grp = error_code_to_group(raw_key)
                    if grp in PUSH_MANDATORY_GROUPS:
                        next_mandatory[grp] = bool(enabled_val)
            if isinstance(home_mandatory_groups, dict):
                for raw_key, enabled_val in home_mandatory_groups.items():
                    grp = error_code_to_group(raw_key)
                    if grp in PUSH_MANDATORY_GROUPS:
                        next_mandatory[grp] = bool(enabled_val)
            merged["home_mandatory_groups"] = next_mandatory

            muted_until = dict(merged.get("home_mandatory_muted_until") or {})
            for grp, enabled_val in next_mandatory.items():
                if grp in PUSH_MANDATORY_GROUPS and not bool(enabled_val):
                    muted_until.pop(grp, None)
            if isinstance(home_mandatory_muted_until, dict):
                for raw_key, raw_val in home_mandatory_muted_until.items():
                    grp = error_code_to_group(raw_key)
                    if grp not in PUSH_MANDATORY_GROUPS:
                        continue
                    if (
                        raw_val is None
                        or isinstance(raw_val, bool)
                        or not isinstance(raw_val, (int, float))
                        or int(raw_val) <= 0
                    ):
                        muted_until.pop(grp, None)
                    else:
                        muted_until[grp] = int(raw_val)
            merged["home_mandatory_muted_until"] = muted_until

            if offline_delay_minutes is not None:
                merged["offline_delay_minutes"] = normalize_offline_delay_minutes(
                    offline_delay_minutes
                )

            self._policy = HomePushPolicy.from_dict(merged)
            await self._async_save_config_locked()
            return self._policy

    def get_shared_thresholds(self) -> HomeDeviceThresholds:
        return self._shared_thresholds

    async def async_update_shared_thresholds(
        self,
        partial: dict[str, Any],
        *,
        seed_only: bool = False,
    ) -> tuple[HomeDeviceThresholds, bool]:
        async with self._lock:
            changed = self._shared_thresholds.merge(
                partial,
                seed_only=seed_only,
                now_ms=_now_ms(),
            )
            if changed:
                await self._thresholds_store.async_save(self._shared_thresholds.to_dict())
            return self._shared_thresholds, changed

    async def async_set_config(
        self,
        config: FcmServiceAccountConfig,
        *,
        verified_at: int | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            config.last_verified_at = verified_at
            config.last_error = None
            self._config = config
            await self._async_save_config_locked()
            return config.to_public_dict()

    async def async_clear_config(self) -> None:
        async with self._lock:
            self._config = None
            await self._async_save_config_locked()

    async def async_record_config_error(self, error: str | None) -> None:
        async with self._lock:
            if self._config is None:
                return
            self._config.last_error = error
            await self._async_save_config_locked()

    async def async_register_device(
        self,
        *,
        device_id: str,
        device_name: str,
        app_version: str,
        platform: str,
        fcm_token: str,
        enabled: bool,
        cooldown_seconds: int = 300,
        alert_groups: list[str] | None = None,
        alert_types: list[str] | None = None,
        locale: str = "vi",
        ha_user_id: str | None = None,
        sora_account_id: str | None = None,
        sora_session_id: str | None = None,
        all_rooms: bool = True,
        allowed_area_ids: list[str] | None = None,
        thresholds: PushThresholds | None = None,
        group_muted_until: dict[str, Any] | None = None,
        alert_type_muted_until: dict[str, Any] | None = None,
    ) -> RegisteredPushDevice:
        clean_id = validate_device_id(device_id)
        now = _now_ms()
        if alert_groups is not None:
            resolved_groups = normalize_alert_groups(alert_groups)
        elif alert_types is not None:
            resolved_groups = alert_groups_from_legacy_alert_types(alert_types)
        else:
            resolved_groups = list(PUSH_ALERT_GROUPS)
        raw_muted_until = (
            group_muted_until if group_muted_until is not None else alert_type_muted_until
        )
        async with self._lock:
            existing = self._devices.get(clean_id)
            resolved_token = fcm_token.strip() or (existing.fcm_token if existing else "")
            resolved_session = (
                sora_session_id
                if sora_account_id is not None
                else None
            )
            resolved_platform = (platform or "android").strip().lower() or "android"
            default_name = (
                "iOS Device"
                if resolved_platform in {"ios", "apple", "ipados"}
                else "Android Device"
            )
            device = RegisteredPushDevice(
                device_id=clean_id,
                device_name=(device_name or "").strip() or default_name,
                app_version=(app_version or "").strip(),
                platform=resolved_platform,
                fcm_token=resolved_token,
                enabled=bool(enabled),
                alert_groups=resolved_groups,
                cooldown_seconds=normalize_cooldown_seconds(cooldown_seconds),
                locale=(locale or "vi").strip().lower(),
                ha_user_id=ha_user_id,
                sora_account_id=sora_account_id,
                sora_session_id=resolved_session,
                all_rooms=bool(all_rooms),
                allowed_area_ids=list(allowed_area_ids or []),
                thresholds=thresholds or PushThresholds(),
                group_muted_until=sanitize_group_muted_until_map(raw_muted_until),
                groups_version=PUSH_GROUPS_VERSION,
                registered_at=existing.registered_at if existing else now,
                updated_at=now,
                last_push_at=existing.last_push_at if existing else None,
                last_error=existing.last_error if existing else None,
            )
            self._devices[clean_id] = device
            await self._async_save_devices_locked()
            return device

    async def async_unregister_device(self, device_id: str) -> bool:
        clean_id = validate_device_id(device_id)
        async with self._lock:
            removed = self._devices.pop(clean_id, None) is not None
            if removed:
                await self._async_save_devices_locked()
            return removed

    async def async_unregister_by_account(self, account_id: str) -> list[str]:
        async with self._lock:
            to_remove = [
                dev_id
                for dev_id, dev in self._devices.items()
                if dev.sora_account_id == account_id
            ]
            for dev_id in to_remove:
                self._devices.pop(dev_id, None)
            if to_remove:
                await self._async_save_devices_locked()
            return to_remove

    async def async_unregister_by_session(self, session_id: str) -> list[str]:
        async with self._lock:
            to_remove = [
                dev_id
                for dev_id, dev in self._devices.items()
                if dev.sora_session_id == session_id
            ]
            for dev_id in to_remove:
                self._devices.pop(dev_id, None)
            if to_remove:
                await self._async_save_devices_locked()
            return to_remove

    async def async_sync_account_permissions(
        self,
        account_id: str,
        *,
        all_rooms: bool,
        allowed_area_ids: list[str],
    ) -> list[str]:
        async with self._lock:
            updated_ids: list[str] = []
            for dev_id, dev in self._devices.items():
                if dev.sora_account_id == account_id:
                    dev.all_rooms = bool(all_rooms)
                    dev.allowed_area_ids = list(allowed_area_ids)
                    updated_ids.append(dev_id)
            if updated_ids:
                await self._async_save_devices_locked()
            return updated_ids

    def get_device(self, device_id: str) -> RegisteredPushDevice | None:
        return self._devices.get(device_id.strip())

    def list_devices(self) -> list[RegisteredPushDevice]:
        return list(self._devices.values())

    async def async_mark_push_result(
        self,
        device_id: str,
        *,
        success: bool,
        error: str | None = None,
        remove_if_unregistered: bool = False,
    ) -> None:
        async with self._lock:
            dev = self._devices.get(device_id)
            if dev is None:
                return
            if remove_if_unregistered:
                self._devices.pop(device_id, None)
            elif success:
                dev.last_push_at = _now_ms()
                dev.last_error = None
            else:
                dev.last_error = error
            await self._async_save_devices_locked()

    async def _async_save_devices_locked(self) -> None:
        payload = {
            "devices": {
                dev_id: dev.to_storage_dict()
                for dev_id, dev in self._devices.items()
            }
        }
        await self._devices_store.async_save(payload)

    async def _async_save_user_prefs_locked(self) -> None:
        payload = {
            "users": {
                user_key: prefs.to_dict()
                for user_key, prefs in self._user_prefs.items()
            }
        }
        await self._user_prefs_store.async_save(payload)

    def get_user_prefs(self, user_key: str) -> UserPushPreferences | None:
        return self._user_prefs.get(user_key)

    def list_user_prefs(self) -> dict[str, UserPushPreferences]:
        return dict(self._user_prefs)

    async def async_set_user_prefs(
        self,
        user_key: str,
        *,
        alert_groups: list[str] | None = None,
        alert_types: list[str] | None = None,
        cooldown_seconds: int | None = None,
        device_muted_error_codes: dict[str, list[str]] | None = None,
        device_muted_alert_types: dict[str, list[str]] | None = None,
        device_enabled_error_codes: dict[str, list[str]] | None = None,
        group_muted_until: dict[str, Any] | None = None,
        alert_type_muted_until: dict[str, Any] | None = None,
        seed_only: bool = False,
    ) -> tuple[UserPushPreferences, bool]:
        async with self._lock:
            existing = self._user_prefs.get(user_key)
            if seed_only and existing is not None and existing.updated_at > 0:
                return existing, False

            if alert_groups is not None:
                next_groups = normalize_alert_groups(alert_groups)
            elif alert_types is not None:
                next_groups = alert_groups_from_legacy_alert_types(alert_types)
            elif existing is not None:
                next_groups = list(existing.alert_groups)
            else:
                next_groups = list(PUSH_ALERT_GROUPS)

            next_cooldown = (
                normalize_cooldown_seconds(cooldown_seconds)
                if cooldown_seconds is not None
                else (
                    existing.cooldown_seconds
                    if existing is not None
                    else normalize_cooldown_seconds(None)
                )
            )
            raw_muted_arg = (
                device_muted_error_codes
                if device_muted_error_codes is not None
                else device_muted_alert_types
            )
            next_muted = (
                sanitize_device_error_codes_map(raw_muted_arg)
                if raw_muted_arg is not None
                else (
                    {k: list(v) for k, v in existing.device_muted_error_codes.items()}
                    if existing is not None
                    else {}
                )
            )
            next_enabled = (
                sanitize_device_error_codes_map(device_enabled_error_codes)
                if device_enabled_error_codes is not None
                else (
                    {k: list(v) for k, v in existing.device_enabled_error_codes.items()}
                    if existing is not None
                    else {}
                )
            )
            raw_muted_until_arg = (
                group_muted_until
                if group_muted_until is not None
                else alert_type_muted_until
            )
            next_muted_until = (
                sanitize_group_muted_until_map(raw_muted_until_arg)
                if raw_muted_until_arg is not None
                else (
                    dict(existing.group_muted_until)
                    if existing is not None
                    else {}
                )
            )

            if (
                existing is not None
                and existing.updated_at > 0
                and existing.alert_groups == next_groups
                and existing.cooldown_seconds == next_cooldown
                and existing.device_muted_error_codes == next_muted
                and existing.device_enabled_error_codes == next_enabled
                and existing.group_muted_until == next_muted_until
            ):
                return existing, False

            now = _now_ms()
            prefs = UserPushPreferences(
                alert_groups=next_groups,
                cooldown_seconds=next_cooldown,
                device_muted_error_codes=next_muted,
                device_enabled_error_codes=next_enabled,
                group_muted_until=next_muted_until,
                groups_version=PUSH_GROUPS_VERSION,
                updated_at=now,
            )
            self._user_prefs[user_key] = prefs
            await self._async_save_user_prefs_locked()

            devices_changed = False
            for dev in self._devices.values():
                if build_push_user_key(dev.ha_user_id, dev.sora_account_id) != user_key:
                    continue
                if (
                    dev.alert_groups != next_groups
                    or dev.cooldown_seconds != next_cooldown
                    or dev.thresholds.device_muted_error_codes != next_muted
                    or dev.thresholds.device_enabled_error_codes != next_enabled
                    or dev.group_muted_until != next_muted_until
                ):
                    dev.alert_groups = list(next_groups)
                    dev.cooldown_seconds = next_cooldown
                    dev.thresholds.device_muted_error_codes = {
                        k: list(v) for k, v in next_muted.items()
                    }
                    dev.thresholds.device_enabled_error_codes = {
                        k: list(v) for k, v in next_enabled.items()
                    }
                    dev.group_muted_until = dict(next_muted_until)
                    dev.updated_at = now
                    devices_changed = True
            if devices_changed:
                await self._async_save_devices_locked()

            return prefs, True

    async def async_delete_user_prefs(self, user_key: str) -> bool:
        async with self._lock:
            removed = self._user_prefs.pop(user_key, None) is not None
            if removed:
                await self._async_save_user_prefs_locked()
            return removed
