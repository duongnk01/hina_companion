"""Validation, normalization, and schema helpers for Hina Companion Cloud Sync."""

from __future__ import annotations

import copy
import math
import re
from typing import Any

from ..const import (
    APP_ID_PATTERN,
    CLOUD_SYNC_MAX_STRING_LEN,
    USER_KEY_PATTERN,
)

HEAVY_DATA_URI_PREFIXES: tuple[str, ...] = (
    "data:image/",
    "data:audio/",
    "data:video/",
    "data:application/",
)

ALLOWED_APP_LANGUAGES: tuple[str, ...] = ("system", "vi", "en")

USER_PROFILE_SECTION_NAMES: tuple[str, ...] = (
    "appearance_and_experience",
    "dashboard_and_sensors",
    "notifications",
)

DEFAULT_USER_PROFILE_SECTIONS: dict[str, dict[str, Any]] = {
    "appearance_and_experience": {
        "theme_selection_mode": "auto",
        "selected_home_avatar_id": "garden_home",
        "devices_layout_mode": "grid",
        "haptic_feedback_enabled": True,
        "ambient_motion_enabled": True,
        "app_language": "system",
    },
    "dashboard_and_sensors": {
        "favorite_device_ids": [],
        "selected_indoor_sensor_id": "",
        "selected_temperature_sensor_id": "",
        "selected_humidity_sensor_id": "",
        "selected_pm25_sensor_id": "",
    },
}


def default_user_profile_sections() -> dict[str, dict[str, Any]]:
    """Return a deep copy of the canonical non-null default User Cloud Profile."""
    return copy.deepcopy(DEFAULT_USER_PROFILE_SECTIONS)


def normalize_stored_user_profile_sections(raw: Any) -> dict[str, dict[str, Any]]:
    """Normalize a stored user profile, backfilling missing or null fields with defaults."""
    sections = default_user_profile_sections()
    if not isinstance(raw, dict):
        return sections

    raw_app = raw.get("appearance_and_experience")
    if isinstance(raw_app, dict):
        app_out = sections["appearance_and_experience"]
        for key in ("theme_selection_mode", "selected_home_avatar_id", "devices_layout_mode"):
            val = raw_app.get(key)
            if isinstance(val, str) and val.strip():
                app_out[key] = val.strip()
        for key in ("haptic_feedback_enabled", "ambient_motion_enabled"):
            val = raw_app.get(key)
            if isinstance(val, bool):
                app_out[key] = val
        raw_lang = raw_app.get("app_language")
        if isinstance(raw_lang, str):
            lang = raw_lang.strip().lower()
            if lang in ALLOWED_APP_LANGUAGES:
                app_out["app_language"] = lang

    raw_dash = raw.get("dashboard_and_sensors")
    if isinstance(raw_dash, dict):
        dash_out = sections["dashboard_and_sensors"]
        raw_favs = raw_dash.get("favorite_device_ids")
        if isinstance(raw_favs, list):
            seen: set[str] = set()
            cleaned_favs: list[str] = []
            for item in raw_favs:
                if isinstance(item, str):
                    clean_item = item.strip()
                    if clean_item and clean_item not in seen:
                        seen.add(clean_item)
                        cleaned_favs.append(clean_item)
            dash_out["favorite_device_ids"] = cleaned_favs
        for key in (
            "selected_indoor_sensor_id",
            "selected_temperature_sensor_id",
            "selected_humidity_sensor_id",
            "selected_pm25_sensor_id",
        ):
            val = raw_dash.get(key)
            dash_out[key] = val.strip() if isinstance(val, str) else ""

    return sections

HOME_CONFIG_SCHEMA: dict[str, dict[str, str]] = {
    "device_customizations": {
        "door_sensor_visual_types": "str",
        "media_form_factor_overrides": "str",
        "cover_form_factor_overrides": "str",
        "light_form_factor_overrides": "str",
        "light_transition_seconds": "float",
        "child_lock_scopes": "str",
        "lock_unlock_guard_modes": "str",
        "tamper_alert_enabled_overrides": "bool",
    },
    "scene_buttons": {
        "scene_button_layout_overrides": "int",
        "scene_button_key_labels": "str_dict",
        "scene_button_slot_bindings": "str_dict",
    },
}

HOME_SUBMAP_TO_SECTION: dict[str, str] = {
    sub_map: section_name
    for section_name, sub_maps in HOME_CONFIG_SCHEMA.items()
    for sub_map in sub_maps
}

HOME_SUBMAP_VALUE_KINDS: dict[str, str] = {
    sub_map: kind
    for sub_maps in HOME_CONFIG_SCHEMA.values()
    for sub_map, kind in sub_maps.items()
}


class CloudSyncValidationError(ValueError):
    """Raised when a cloud sync payload or user_key fails schema validation."""


class CloudSyncPayloadTooLargeError(ValueError):
    """Raised when serialized user profile or home config exceeds size limits."""

    def __init__(self, size_bytes: int, max_bytes: int) -> None:
        self.size_bytes = size_bytes
        self.max_bytes = max_bytes
        super().__init__(
            f"Cloud sync payload size ({size_bytes} bytes) exceeds limit ({max_bytes} bytes)."
        )


def user_key_to_safe_filename(user_key: str) -> str:
    """Validate canonical user_key (`ha:<id>`, `family:<id>`, or `sora:<id>`) and return safe suffix."""
    if not isinstance(user_key, str):
        raise CloudSyncValidationError("user_key must be a string.")
    clean = user_key.strip()
    if not USER_KEY_PATTERN.fullmatch(clean):
        raise CloudSyncValidationError(
            "Invalid user_key: must match ^(ha|family|sora):[a-zA-Z0-9_-]{1,96}$."
        )
    return clean.replace(":", "_", 1)


def safe_filename_to_user_key(safe_name: str) -> str | None:
    """Convert `.storage` suffix (`ha_<id>`, `family_<id>`, or `sora_<id>`) back to canonical `user_key`."""
    if not isinstance(safe_name, str):
        return None
    if safe_name.startswith("ha_"):
        candidate = f"ha:{safe_name[3:]}"
    elif safe_name.startswith("family_"):
        candidate = f"family:{safe_name[7:]}"
    elif safe_name.startswith("sora_"):
        candidate = f"sora:{safe_name[5:]}"
    else:
        return None
    return candidate if USER_KEY_PATTERN.fullmatch(candidate) else None


def normalize_app_id(raw: Any) -> str | None:
    """Validate optional `app_id` namespace (`^[a-z0-9][a-z0-9_-]{0,63}$`) or return None."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise CloudSyncValidationError("app_id must be a string or null.")
    clean = raw.strip().lower()
    if not clean:
        return None
    if not APP_ID_PATTERN.fullmatch(clean):
        raise CloudSyncValidationError(
            "Invalid app_id: must match ^[a-z0-9][a-z0-9_-]{0,63}$."
        )
    return clean


def profile_storage_suffix(user_key: str, app_id: str | None = None) -> tuple[str, str | None]:
    """Return `(storage_suffix, normalized_app_id)` keeping default un-namespaced suffix compatible."""
    base = user_key_to_safe_filename(user_key)
    clean_app = normalize_app_id(app_id)
    if clean_app is None:
        return base, None
    return f"{base}.{clean_app}", clean_app


def parse_profile_storage_suffix(safe_name: str) -> tuple[str, str | None] | None:
    """Parse `.storage` profile suffix into `(canonical_user_key, optional_app_id)`."""
    if not isinstance(safe_name, str) or not safe_name:
        return None
    if "." not in safe_name:
        uk = safe_filename_to_user_key(safe_name)
        return (uk, None) if uk is not None else None
    user_part, app_part = safe_name.split(".", 1)
    uk = safe_filename_to_user_key(user_part)
    if uk is None or not APP_ID_PATTERN.fullmatch(app_part):
        return None
    return uk, app_part


def validate_no_heavy_data(value: Any, path: str = "payload") -> None:
    """Recursively reject inline data URIs and oversized string blobs (>2048 chars)."""
    if isinstance(value, str):
        if len(value) > CLOUD_SYNC_MAX_STRING_LEN:
            raise CloudSyncValidationError(
                f"Heavy data rejected at '{path}': string length {len(value)} exceeds {CLOUD_SYNC_MAX_STRING_LEN}."
            )
        lower = value.strip().lower()
        for prefix in HEAVY_DATA_URI_PREFIXES:
            if prefix in lower:
                raise CloudSyncValidationError(
                    f"Heavy data URI '{prefix}' is not allowed at '{path}'."
                )
        return
    if isinstance(value, dict):
        for k, v in value.items():
            validate_no_heavy_data(k, f"{path}.<key>")
            validate_no_heavy_data(v, f"{path}.{k}")
        return
    if isinstance(value, list):
        for idx, item in enumerate(value):
            validate_no_heavy_data(item, f"{path}[{idx}]")
        return


def _ensure_optional_str(val: Any, path: str, *, allow_none: bool = True) -> str | None:
    if val is None:
        if allow_none:
            return None
        raise CloudSyncValidationError(f"Field '{path}' cannot be null.")
    if not isinstance(val, str):
        raise CloudSyncValidationError(f"Field '{path}' must be a string or null.")
    validate_no_heavy_data(val, path)
    return val


def _ensure_bool(val: Any, path: str) -> bool:
    if not isinstance(val, bool):
        raise CloudSyncValidationError(f"Field '{path}' must be a boolean.")
    return val


def validate_user_profile_sections(raw: Any) -> dict[str, dict[str, Any]]:
    """Validate and normalize partial/full Per-User Cloud Profile sections."""
    if not isinstance(raw, dict):
        raise CloudSyncValidationError("sections must be a JSON object.")
    validate_no_heavy_data(raw, "sections")

    normalized: dict[str, dict[str, Any]] = {}
    for section_key, section_val in raw.items():
        if section_key not in USER_PROFILE_SECTION_NAMES:
            raise CloudSyncValidationError(f"Unknown user profile section '{section_key}'.")
        if not isinstance(section_val, dict):
            raise CloudSyncValidationError(f"Section '{section_key}' must be an object.")

        if section_key == "appearance_and_experience":
            out_app: dict[str, Any] = {}
            allowed = {
                "theme_selection_mode",
                "selected_home_avatar_id",
                "devices_layout_mode",
                "haptic_feedback_enabled",
                "ambient_motion_enabled",
                "app_language",
            }
            for k, v in section_val.items():
                if k not in allowed:
                    raise CloudSyncValidationError(f"Unknown field 'appearance_and_experience.{k}'.")
                if k in ("theme_selection_mode", "selected_home_avatar_id", "devices_layout_mode"):
                    cleaned = _ensure_optional_str(v, f"{section_key}.{k}")
                    default_val = str(DEFAULT_USER_PROFILE_SECTIONS["appearance_and_experience"][k])
                    out_app[k] = (
                        cleaned.strip()
                        if isinstance(cleaned, str) and cleaned.strip()
                        else default_val
                    )
                elif k in ("haptic_feedback_enabled", "ambient_motion_enabled"):
                    out_app[k] = _ensure_bool(v, f"{section_key}.{k}")
                elif k == "app_language":
                    cleaned = _ensure_optional_str(v, f"{section_key}.{k}")
                    if cleaned is not None and cleaned.strip():
                        lang = cleaned.strip().lower()
                        if lang not in ALLOWED_APP_LANGUAGES:
                            raise CloudSyncValidationError(
                                f"Invalid app_language '{lang}': expected one of {ALLOWED_APP_LANGUAGES}."
                            )
                        out_app[k] = lang
                    else:
                        out_app[k] = str(
                            DEFAULT_USER_PROFILE_SECTIONS["appearance_and_experience"]["app_language"]
                        )
            normalized[section_key] = out_app

        elif section_key == "dashboard_and_sensors":
            out_dash: dict[str, Any] = {}
            allowed = {
                "favorite_device_ids",
                "selected_indoor_sensor_id",
                "selected_temperature_sensor_id",
                "selected_humidity_sensor_id",
                "selected_pm25_sensor_id",
            }
            for k, v in section_val.items():
                if k not in allowed:
                    raise CloudSyncValidationError(f"Unknown field 'dashboard_and_sensors.{k}'.")
                if k == "favorite_device_ids":
                    if not isinstance(v, list):
                        raise CloudSyncValidationError("dashboard_and_sensors.favorite_device_ids must be a list.")
                    seen: set[str] = set()
                    cleaned_list: list[str] = []
                    for item in v:
                        if not isinstance(item, str):
                            raise CloudSyncValidationError("favorite_device_ids entries must be strings.")
                        s = item.strip()
                        if s and s not in seen:
                            seen.add(s)
                            cleaned_list.append(s)
                    out_dash[k] = cleaned_list
                else:
                    cleaned = _ensure_optional_str(v, f"{section_key}.{k}")
                    out_dash[k] = cleaned.strip() if isinstance(cleaned, str) else ""
            normalized[section_key] = out_dash

        elif section_key == "notifications":
            # Master push ON/OFF is device-local; validate legacy payloads but do not persist/broadcast.
            for k, v in section_val.items():
                if k != "push_notifications_enabled":
                    raise CloudSyncValidationError(f"Unknown field 'notifications.{k}'.")
                _ensure_bool(v, "notifications.push_notifications_enabled")

    return normalized


def validate_home_config_patch(
    sections_raw: Any = None,
    removals_raw: Any = None,
) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, list[str]]]:
    """Validate and normalize Home-Shared Config `sections` and `removals`."""
    normalized_sections: dict[str, dict[str, dict[str, Any]]] = {}
    if sections_raw is not None:
        if not isinstance(sections_raw, dict):
            raise CloudSyncValidationError("sections must be a JSON object.")
        validate_no_heavy_data(sections_raw, "sections")

        for sec_name, sec_val in sections_raw.items():
            if sec_name not in HOME_CONFIG_SCHEMA:
                raise CloudSyncValidationError(f"Unknown home_config section '{sec_name}'.")
            if not isinstance(sec_val, dict):
                raise CloudSyncValidationError(f"Home config section '{sec_name}' must be an object.")
            allowed_submaps = HOME_CONFIG_SCHEMA[sec_name]
            norm_sec: dict[str, dict[str, Any]] = {}
            for sub_name, sub_val in sec_val.items():
                if sub_name not in allowed_submaps:
                    raise CloudSyncValidationError(f"Unknown sub-map '{sec_name}.{sub_name}'.")
                if not isinstance(sub_val, dict):
                    raise CloudSyncValidationError(f"Sub-map '{sec_name}.{sub_name}' must be an object.")
                val_kind = allowed_submaps[sub_name]
                norm_sub: dict[str, Any] = {}
                for raw_dev_key, raw_entry_val in sub_val.items():
                    if not isinstance(raw_dev_key, str) or not raw_dev_key.strip():
                        raise CloudSyncValidationError(
                            f"Invalid empty device_key in '{sec_name}.{sub_name}'."
                        )
                    dev_key = raw_dev_key.strip()
                    path = f"{sec_name}.{sub_name}.{dev_key}"
                    if raw_entry_val is None:
                        norm_sub[dev_key] = None
                        continue

                    if val_kind == "str":
                        if not isinstance(raw_entry_val, str) or not raw_entry_val.strip():
                            raise CloudSyncValidationError(f"'{path}' must be a non-empty string or null.")
                        norm_sub[dev_key] = raw_entry_val.strip()
                    elif val_kind == "bool":
                        norm_sub[dev_key] = _ensure_bool(raw_entry_val, path)
                    elif val_kind == "int":
                        if isinstance(raw_entry_val, bool) or not isinstance(raw_entry_val, int):
                            raise CloudSyncValidationError(f"'{path}' must be an integer or null.")
                        norm_sub[dev_key] = raw_entry_val
                    elif val_kind == "float":
                        if isinstance(raw_entry_val, bool) or not isinstance(raw_entry_val, (int, float)):
                            raise CloudSyncValidationError(f"'{path}' must be a number or null.")
                        fval = float(raw_entry_val)
                        if math.isnan(fval) or math.isinf(fval):
                            raise CloudSyncValidationError(f"'{path}' must be a finite number.")
                        norm_sub[dev_key] = round(max(0.0, min(10.0, fval)), 3)
                    elif val_kind == "str_dict":
                        if not isinstance(raw_entry_val, dict):
                            raise CloudSyncValidationError(f"'{path}' must be an object or null.")
                        clean_inner: dict[str, str] = {}
                        for ik, iv in raw_entry_val.items():
                            if not isinstance(ik, str) or not ik.strip():
                                raise CloudSyncValidationError(f"Invalid empty key in '{path}'.")
                            if not isinstance(iv, str):
                                raise CloudSyncValidationError(f"'{path}.{ik}' must be a string.")
                            clean_v = iv.strip()
                            if clean_v:
                                clean_inner[ik.strip()] = clean_v
                        norm_sub[dev_key] = clean_inner
                if norm_sub:
                    norm_sec[sub_name] = norm_sub
            if norm_sec:
                normalized_sections[sec_name] = norm_sec

    normalized_removals: dict[str, list[str]] = {}
    if removals_raw is not None:
        if not isinstance(removals_raw, dict):
            raise CloudSyncValidationError("removals must be a JSON object.")
        for sub_name, keys_raw in removals_raw.items():
            if sub_name not in HOME_SUBMAP_TO_SECTION:
                raise CloudSyncValidationError(f"Unknown removals sub-map '{sub_name}'.")
            if not isinstance(keys_raw, list):
                raise CloudSyncValidationError(f"removals['{sub_name}'] must be a list of device keys.")
            seen_keys: set[str] = set()
            clean_keys: list[str] = []
            for raw_k in keys_raw:
                if not isinstance(raw_k, str) or not raw_k.strip():
                    raise CloudSyncValidationError(
                        f"Invalid empty key in removals['{sub_name}']."
                    )
                validate_no_heavy_data(raw_k, f"removals.{sub_name}")
                ck = raw_k.strip()
                if ck not in seen_keys:
                    seen_keys.add(ck)
                    clean_keys.append(ck)
            if clean_keys:
                normalized_removals[sub_name] = clean_keys

    return normalized_sections, normalized_removals
