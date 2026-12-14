"""Persistent 2-tier Cloud Sync storage manager (Per-User Profile + Home-Shared Config)."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..const import (
    CLOUD_SYNC_MAX_REVISION,
    HOME_CONFIG_STORAGE_KEY,
    MAX_HOME_CONFIG_BYTES,
    MAX_USER_PROFILE_BYTES,
    STORAGE_VERSION,
    USER_PROFILE_STORAGE_PREFIX,
)
from .models import (
    CloudSyncPayloadTooLargeError,
    CloudSyncValidationError,
    HOME_CONFIG_SCHEMA,
    HOME_SUBMAP_TO_SECTION,
    default_user_profile_sections,
    normalize_app_id,
    normalize_stored_user_profile_sections,
    parse_profile_storage_suffix,
    profile_storage_suffix,
    safe_filename_to_user_key,
    user_key_to_safe_filename,
    validate_home_config_patch,
    validate_user_profile_sections,
)


def _encoded_size_bytes(payload: Any) -> int:
    return len(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )


def _next_revision(prev_rev: int) -> int:
    """Increment revision within bounded ring 1..CLOUD_SYNC_MAX_REVISION, wrapping safely to 1."""
    if prev_rev < 1 or prev_rev >= CLOUD_SYNC_MAX_REVISION:
        return 1
    return prev_rev + 1


def _next_updated_at_ms(prev_updated_at: int) -> int:
    """Return an epoch-ms timestamp strictly greater than prev_updated_at."""
    now_ms = int(time.time() * 1000)
    return max(now_ms, prev_updated_at + 1)


def _default_home_sections() -> dict[str, dict[str, dict[str, Any]]]:
    return {
        section_name: {sub_name: {} for sub_name in sub_maps}
        for section_name, sub_maps in HOME_CONFIG_SCHEMA.items()
    }


def _normalize_stored_home_sections(raw: Any) -> dict[str, dict[str, dict[str, Any]]]:
    sections = _default_home_sections()
    if not isinstance(raw, dict):
        return sections
    for section_name, sub_maps in HOME_CONFIG_SCHEMA.items():
        raw_sec = raw.get(section_name)
        if not isinstance(raw_sec, dict):
            continue
        for sub_name in sub_maps:
            raw_sub = raw_sec.get(sub_name)
            if isinstance(raw_sub, dict):
                sections[section_name][sub_name] = copy.deepcopy(raw_sub)
    return sections


class CloudSyncStoreManager:
    """Manage Per-User Cloud Profiles and Home-Shared Config in `.storage`."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._user_stores: dict[str, Store[dict[str, Any]]] = {}
        self._user_locks: dict[str, asyncio.Lock] = {}
        self._last_user_updated_at: dict[str, int] = {}
        self._home_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, HOME_CONFIG_STORAGE_KEY
        )
        self._home_lock = asyncio.Lock()
        self._last_home_updated_at: int = 0

    def _get_user_store(self, safe_suffix: str) -> Store[dict[str, Any]]:
        store = self._user_stores.get(safe_suffix)
        if store is None:
            store = Store(
                self._hass,
                STORAGE_VERSION,
                f"{USER_PROFILE_STORAGE_PREFIX}.{safe_suffix}",
            )
            self._user_stores[safe_suffix] = store
        return store

    def _get_user_lock(self, safe_suffix: str) -> asyncio.Lock:
        lock = self._user_locks.get(safe_suffix)
        if lock is None:
            lock = asyncio.Lock()
            self._user_locks[safe_suffix] = lock
        return lock

    # ── Tier 1: Per-User Cloud Profile ────────────────────────────────────────

    async def async_get_user_profile(
        self,
        user_key: str,
        *,
        app_id: str | None = None,
        include_sections: bool = True,
    ) -> dict[str, Any]:
        safe_suffix, clean_app = profile_storage_suffix(user_key, app_id)
        canonical_key = user_key.strip()
        async with self._get_user_lock(safe_suffix):
            data = await self._get_user_store(safe_suffix).async_load()

        if not isinstance(data, dict):
            out: dict[str, Any] = {
                "exists": False,
                "user_key": canonical_key,
                "revision": 0,
                "updated_at": 0,
                "size_bytes": 0,
                "device_name": "",
                "app_version": "",
                "source_device_id": "",
            }
            if clean_app is not None:
                out["app_id"] = clean_app
            if include_sections:
                out["sections"] = default_user_profile_sections()
            return out

        stored_app = data.get("app_id")
        resolved_app = stored_app if isinstance(stored_app, str) and stored_app else clean_app
        result: dict[str, Any] = {
            "exists": True,
            "user_key": data.get("user_key", canonical_key),
            "revision": int(data.get("revision") or 0),
            "updated_at": int(data.get("updated_at") or 0),
            "size_bytes": int(data.get("size_bytes") or 0),
            "device_name": str(data.get("device_name") or ""),
            "app_version": str(data.get("app_version") or ""),
            "source_device_id": str(data.get("source_device_id") or ""),
        }
        if resolved_app is not None:
            result["app_id"] = resolved_app
        if include_sections:
            result["sections"] = normalize_stored_user_profile_sections(data.get("sections"))
        return result

    async def async_patch_user_profile(
        self,
        user_key: str,
        *,
        sections: dict[str, Any],
        device_id: str = "",
        device_name: str = "",
        app_version: str = "",
        seed_only: bool = False,
        app_id: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        safe_suffix, clean_app = profile_storage_suffix(user_key, app_id)
        canonical_key = user_key.strip()
        clean_patch = validate_user_profile_sections(sections)

        async with self._get_user_lock(safe_suffix):
            store = self._get_user_store(safe_suffix)
            existing = await store.async_load()
            existed = isinstance(existing, dict)

            prev_sections: dict[str, Any] = (
                normalize_stored_user_profile_sections(existing.get("sections"))
                if existed and existing is not None
                else {}
            )
            merged_sections = (
                copy.deepcopy(prev_sections)
                if existed and existing is not None
                else default_user_profile_sections()
            )

            for sec_name, incoming_fields in clean_patch.items():
                target_sec = merged_sections.get(sec_name)
                if not isinstance(target_sec, dict):
                    target_sec = {}
                    merged_sections[sec_name] = target_sec
                for field_name, field_val in incoming_fields.items():
                    if existed and seed_only and field_name in target_sec:
                        continue
                    target_sec[field_name] = copy.deepcopy(field_val)

            size_bytes = _encoded_size_bytes(merged_sections)
            if size_bytes > MAX_USER_PROFILE_BYTES:
                raise CloudSyncPayloadTooLargeError(size_bytes, MAX_USER_PROFILE_BYTES)

            changed = (not existed and bool(clean_patch)) or (
                existed and merged_sections != prev_sections
            )
            if not changed:
                if existed and existing is not None:
                    stored_app = existing.get("app_id")
                    resolved_app = (
                        stored_app if isinstance(stored_app, str) and stored_app else clean_app
                    )
                    unchanged_out: dict[str, Any] = {
                        "exists": True,
                        "user_key": existing.get("user_key", canonical_key),
                        "revision": int(existing.get("revision") or 0),
                        "updated_at": int(existing.get("updated_at") or 0),
                        "size_bytes": int(existing.get("size_bytes") or size_bytes),
                        "device_name": str(existing.get("device_name") or ""),
                        "app_version": str(existing.get("app_version") or ""),
                        "source_device_id": str(existing.get("source_device_id") or ""),
                        "changed": False,
                        "sections": merged_sections,
                    }
                    if resolved_app is not None:
                        unchanged_out["app_id"] = resolved_app
                    return unchanged_out, False
                empty_out: dict[str, Any] = {
                    "exists": False,
                    "user_key": canonical_key,
                    "revision": 0,
                    "updated_at": 0,
                    "size_bytes": 0,
                    "device_name": "",
                    "app_version": "",
                    "source_device_id": "",
                    "changed": False,
                    "sections": default_user_profile_sections(),
                }
                if clean_app is not None:
                    empty_out["app_id"] = clean_app
                return empty_out, False

            prev_rev = int(existing.get("revision") or 0) if existed and existing else 0
            prev_updated_at = max(
                int(existing.get("updated_at") or 0) if existed and existing else 0,
                self._last_user_updated_at.get(safe_suffix, 0),
            )
            new_rev = _next_revision(prev_rev)
            now_ms = _next_updated_at_ms(prev_updated_at)
            self._last_user_updated_at[safe_suffix] = now_ms
            record: dict[str, Any] = {
                "user_key": canonical_key,
                "revision": new_rev,
                "updated_at": now_ms,
                "size_bytes": size_bytes,
                "device_name": str(device_name or "").strip(),
                "app_version": str(app_version or "").strip(),
                "source_device_id": str(device_id or "").strip(),
                "sections": merged_sections,
            }
            if clean_app is not None:
                record["app_id"] = clean_app
            await store.async_save(record)

        return (
            {
                "exists": True,
                **record,
                "changed": True,
            },
            True,
        )

    async def async_delete_user_profile(
        self,
        user_key: str,
        *,
        app_id: str | None = None,
    ) -> bool:
        safe_suffix, _ = profile_storage_suffix(user_key, app_id)
        async with self._get_user_lock(safe_suffix):
            store = self._get_user_store(safe_suffix)
            existing = await store.async_load()
            existed = isinstance(existing, dict)
            if existed and existing is not None:
                prev_ts = max(
                    int(existing.get("updated_at") or 0),
                    self._last_user_updated_at.get(safe_suffix, 0),
                )
                self._last_user_updated_at[safe_suffix] = _next_updated_at_ms(prev_ts)
                await store.async_remove()
            self._user_stores.pop(safe_suffix, None)
        return existed

    async def async_delete_all_user_profiles_for_user(self, user_key: str) -> int:
        """Delete default and all app-namespaced Cloud Profiles for `user_key`."""
        base_suffix = user_key_to_safe_filename(user_key)
        canonical_key = user_key.strip()
        prefix = f"{USER_PROFILE_STORAGE_PREFIX}."
        candidate_suffixes: set[str] = {base_suffix, *self._user_stores.keys()}

        in_memory_storage = getattr(self._hass, "_storage", None)
        if isinstance(in_memory_storage, dict):
            for key in in_memory_storage:
                if isinstance(key, str) and key.startswith(prefix):
                    candidate_suffixes.add(key[len(prefix) :])

        disk_suffixes = await self._hass.async_add_executor_job(
            self._scan_disk_user_profile_suffixes
        )
        candidate_suffixes.update(disk_suffixes)

        deleted_count = 0
        for suffix in sorted(candidate_suffixes):
            parsed = parse_profile_storage_suffix(suffix)
            if parsed is None:
                continue
            parsed_uk, parsed_app = parsed
            if parsed_uk != canonical_key:
                continue
            if await self.async_delete_user_profile(parsed_uk, app_id=parsed_app):
                deleted_count += 1
        return deleted_count

    def _scan_disk_user_profile_suffixes(self) -> list[str]:
        prefix = f"{USER_PROFILE_STORAGE_PREFIX}."
        found: list[str] = []
        try:
            storage_dir = Path(self._hass.config.path(".storage"))
            if storage_dir.is_dir():
                for entry in storage_dir.iterdir():
                    if not entry.is_file():
                        continue
                    if entry.name.startswith(prefix):
                        suffix = entry.name[len(prefix) :]
                        if parse_profile_storage_suffix(suffix) is not None:
                            found.append(suffix)
        except Exception:
            return []
        return found

    async def async_list_user_profiles(
        self,
        *,
        app_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clean_filter = normalize_app_id(app_id)
        prefix = f"{USER_PROFILE_STORAGE_PREFIX}."
        suffixes: set[str] = set(self._user_stores.keys())

        in_memory_storage = getattr(self._hass, "_storage", None)
        if isinstance(in_memory_storage, dict):
            for key in in_memory_storage:
                if isinstance(key, str) and key.startswith(prefix):
                    suffix = key[len(prefix) :]
                    if parse_profile_storage_suffix(suffix) is not None:
                        suffixes.add(suffix)

        disk_suffixes = await self._hass.async_add_executor_job(
            self._scan_disk_user_profile_suffixes
        )
        suffixes.update(disk_suffixes)

        profiles: list[dict[str, Any]] = []
        for suffix in sorted(suffixes):
            parsed = parse_profile_storage_suffix(suffix)
            if parsed is None:
                continue
            user_key, parsed_app = parsed
            if clean_filter is not None and parsed_app != clean_filter:
                continue
            try:
                meta = await self.async_get_user_profile(
                    user_key,
                    app_id=parsed_app,
                    include_sections=False,
                )
            except CloudSyncValidationError:
                continue
            if meta.get("exists"):
                profiles.append(meta)

        profiles.sort(key=lambda item: int(item.get("updated_at") or 0), reverse=True)
        return profiles

    # ── Tier 2: Home-Shared Config ────────────────────────────────────────────

    async def async_get_home_config(self) -> dict[str, Any]:
        async with self._home_lock:
            data = await self._home_store.async_load()

        if not isinstance(data, dict):
            return {
                "exists": False,
                "revision": 0,
                "updated_at": 0,
                "size_bytes": 0,
                "source_device_id": "",
                "device_name": "",
                "app_version": "",
                "sections": _default_home_sections(),
            }

        return {
            "exists": True,
            "revision": int(data.get("revision") or 0),
            "updated_at": int(data.get("updated_at") or 0),
            "size_bytes": int(data.get("size_bytes") or 0),
            "source_device_id": str(data.get("source_device_id") or ""),
            "device_name": str(data.get("device_name") or ""),
            "app_version": str(data.get("app_version") or ""),
            "sections": _normalize_stored_home_sections(data.get("sections")),
        }

    async def async_patch_home_config(
        self,
        *,
        sections: dict[str, Any] | None = None,
        removals: dict[str, list[str]] | None = None,
        device_id: str = "",
        device_name: str = "",
        app_version: str = "",
        seed_only: bool = False,
    ) -> tuple[dict[str, Any], bool, dict[str, dict[str, dict[str, Any]]], dict[str, list[str]]]:
        clean_sections, clean_removals = validate_home_config_patch(sections, removals)

        async with self._home_lock:
            existing = await self._home_store.async_load()
            existed = isinstance(existing, dict)
            prev_sections = (
                _normalize_stored_home_sections(existing.get("sections"))
                if existed and existing is not None
                else _default_home_sections()
            )
            merged_sections = copy.deepcopy(prev_sections)

            changed_sections: dict[str, dict[str, dict[str, Any]]] = {}
            applied_removals: dict[str, list[str]] = {}

            for sec_name, sub_maps in clean_sections.items():
                target_sec = merged_sections[sec_name]
                for sub_name, entries in sub_maps.items():
                    target_sub = target_sec[sub_name]
                    for dev_key, val in entries.items():
                        should_delete = val is None or (
                            sub_name in ("scene_button_key_labels", "scene_button_slot_bindings")
                            and val == {}
                        )
                        if should_delete:
                            if seed_only:
                                continue
                            if dev_key in target_sub:
                                target_sub.pop(dev_key, None)
                                applied_removals.setdefault(sub_name, []).append(dev_key)
                            continue

                        if seed_only and dev_key in target_sub:
                            continue

                        if target_sub.get(dev_key) != val:
                            target_sub[dev_key] = copy.deepcopy(val)
                            changed_sections.setdefault(sec_name, {}).setdefault(sub_name, {})[dev_key] = (
                                copy.deepcopy(val)
                            )

            if not seed_only:
                for sub_name, keys in clean_removals.items():
                    sec_name = HOME_SUBMAP_TO_SECTION[sub_name]
                    target_sub = merged_sections[sec_name][sub_name]
                    for dev_key in keys:
                        if dev_key in target_sub:
                            target_sub.pop(dev_key, None)
                            rm_list = applied_removals.setdefault(sub_name, [])
                            if dev_key not in rm_list:
                                rm_list.append(dev_key)
                        changed_sub = changed_sections.get(sec_name, {}).get(sub_name)
                        if isinstance(changed_sub, dict):
                            changed_sub.pop(dev_key, None)

            size_bytes = _encoded_size_bytes(merged_sections)
            if size_bytes > MAX_HOME_CONFIG_BYTES:
                raise CloudSyncPayloadTooLargeError(size_bytes, MAX_HOME_CONFIG_BYTES)

            changed = bool(changed_sections or applied_removals) and (
                merged_sections != prev_sections or not existed
            )
            if not changed:
                if existed and existing is not None:
                    return (
                        {
                            "exists": True,
                            "revision": int(existing.get("revision") or 0),
                            "updated_at": int(existing.get("updated_at") or 0),
                            "size_bytes": int(existing.get("size_bytes") or size_bytes),
                            "source_device_id": str(existing.get("source_device_id") or ""),
                            "device_name": str(existing.get("device_name") or ""),
                            "app_version": str(existing.get("app_version") or ""),
                            "changed": False,
                            "sections": merged_sections,
                        },
                        False,
                        {},
                        {},
                    )
                return (
                    {
                        "exists": False,
                        "revision": 0,
                        "updated_at": 0,
                        "size_bytes": 0,
                        "source_device_id": "",
                        "device_name": "",
                        "app_version": "",
                        "changed": False,
                        "sections": merged_sections,
                    },
                    False,
                    {},
                    {},
                )

            prev_rev = int(existing.get("revision") or 0) if existed and existing else 0
            prev_updated_at = max(
                int(existing.get("updated_at") or 0) if existed and existing else 0,
                self._last_home_updated_at,
            )
            new_rev = _next_revision(prev_rev)
            now_ms = _next_updated_at_ms(prev_updated_at)
            self._last_home_updated_at = now_ms
            record = {
                "revision": new_rev,
                "updated_at": now_ms,
                "size_bytes": size_bytes,
                "source_device_id": str(device_id or "").strip(),
                "device_name": str(device_name or "").strip(),
                "app_version": str(app_version or "").strip(),
                "sections": merged_sections,
            }
            await self._home_store.async_save(record)

        return (
            {
                "exists": True,
                **record,
                "changed": True,
            },
            True,
            changed_sections,
            applied_removals,
        )

    async def async_reset_home_config(self) -> dict[str, Any]:
        async with self._home_lock:
            existing = await self._home_store.async_load()
            existed = isinstance(existing, dict)
            prev_updated_at = max(
                int(existing.get("updated_at") or 0) if existed and existing is not None else 0,
                self._last_home_updated_at,
            )
            if existed:
                await self._home_store.async_remove()
            reset_ts = _next_updated_at_ms(prev_updated_at) if existed else 0
            if reset_ts > self._last_home_updated_at:
                self._last_home_updated_at = reset_ts
        return {"reset": existed, "updated_at": reset_ts}
