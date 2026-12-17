"""Data models and validation helpers for Hina Companion FCM push notifications."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import time
from typing import Any

from ..const import (
    DEVICE_ID_PATTERN,
    PUSH_ALERT_GROUPS,
    PUSH_ALLOWED_COOLDOWNS_SECONDS,
    PUSH_ALLOWED_OFFLINE_DELAY_MINUTES,
    PUSH_DEFAULT_COOLDOWN_SECONDS,
    PUSH_DEFAULT_GROUP_SCOPES,
    PUSH_DEFAULT_OFFLINE_DELAY_MINUTES,
    PUSH_ERROR_CODE_TO_GROUP,
    PUSH_GROUP_ASSISTANT,
    PUSH_GROUP_ENVIRONMENT,
    PUSH_GROUP_MAINTENANCE,
    PUSH_GROUP_SAFETY,
    PUSH_GROUP_SECURITY,
    PUSH_GROUP_SYSTEM,
    PUSH_GROUPS_VERSION,
    PUSH_LEGACY_SAFETY_ERROR_CODES,
    PUSH_MANDATORY_GROUPS,
    PUSH_SCOPE_ROOM_SCOPED,
    PUSH_THRESHOLD_CATEGORIES,
    PUSH_VALID_ERROR_CODES,
    PUSH_VALID_SCOPES,
)

DEFAULT_GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"

_LEGACY_ERROR_CODE_ALIASES: dict[str, str] = {
    "carbon_monoxide": "co",
    "water": "water_leak",
    "moisture": "water_leak",
    "doorbell": "doorbell_ring",
}

_GROUP_ALIASES: dict[str, str] = {
    "critical": PUSH_GROUP_SAFETY,
    "safety": PUSH_GROUP_SAFETY,
    "security": PUSH_GROUP_SECURITY,
    "environment": PUSH_GROUP_ENVIRONMENT,
    "maintenance": PUSH_GROUP_MAINTENANCE,
    "maintain": PUSH_GROUP_MAINTENANCE,
    "system": PUSH_GROUP_SYSTEM,
    "assistant": PUSH_GROUP_ASSISTANT,
}


def _migrate_alert_groups(
    groups: list[str],
    stored_groups_version: int,
) -> tuple[list[str], bool]:
    """Auto-enable newly introduced groups when upgrading storage across PUSH_GROUPS_VERSION."""
    if stored_groups_version >= PUSH_GROUPS_VERSION:
        return groups, False
    group_set = set(groups)
    changed = False
    if (
        stored_groups_version < 2
        and PUSH_GROUP_ENVIRONMENT in group_set
        and PUSH_GROUP_MAINTENANCE not in group_set
    ):
        group_set.add(PUSH_GROUP_MAINTENANCE)
        changed = True
    if stored_groups_version < 3 and PUSH_GROUP_ASSISTANT not in group_set:
        group_set.add(PUSH_GROUP_ASSISTANT)
        changed = True
    if not changed:
        return groups, False
    return [g for g in PUSH_ALERT_GROUPS if g in group_set], True


class PushValidationError(ValueError):
    """Raised when push configuration or registration data is invalid."""


def validate_device_id(device_id: str) -> str:
    """Validate an Android/client push device identifier."""
    if not isinstance(device_id, str) or not DEVICE_ID_PATTERN.fullmatch(device_id.strip()):
        raise PushValidationError("Invalid device_id format.")
    return device_id.strip()


def error_code_to_group(code: str | None, *, detail: str | None = None) -> str | None:
    """Resolve an `alert_group`, canonical `error_code`, or legacy `alert_type` to its group."""
    if not isinstance(code, str):
        return None
    key = code.strip().lower()
    if not key:
        return None
    if key in _GROUP_ALIASES:
        return _GROUP_ALIASES[key]
    canonical = _LEGACY_ERROR_CODE_ALIASES.get(key, key)
    return PUSH_ERROR_CODE_TO_GROUP.get(canonical)


def canonicalize_error_code(code: str | None, *, detail: str | None = None) -> str | None:
    """Normalize canonical and legacy v1 alert keys to a canonical 24 error code (when possible)."""
    if not isinstance(code, str):
        return None
    key = code.strip().lower()
    if not key:
        return None
    if key == "safety":
        clean_detail = (detail or "").strip().lower()
        mapped = _LEGACY_ERROR_CODE_ALIASES.get(clean_detail, clean_detail)
        if mapped in PUSH_LEGACY_SAFETY_ERROR_CODES:
            return mapped
        return "smoke"
    mapped = _LEGACY_ERROR_CODE_ALIASES.get(key, key)
    return mapped if mapped in PUSH_ERROR_CODE_TO_GROUP else None


def normalize_alert_groups(groups: list[str] | tuple[str, ...] | None) -> list[str]:
    """Filter and preserve unique valid push alert group keys."""
    if not groups:
        return []
    valid_set = set(PUSH_ALERT_GROUPS)
    seen: list[str] = []
    for raw in groups:
        if isinstance(raw, str):
            key = _GROUP_ALIASES.get(raw.strip().lower(), raw.strip().lower())
            if key in valid_set and key not in seen:
                seen.append(key)
    return seen


def normalize_error_codes(codes: list[str] | tuple[str, ...] | None) -> list[str]:
    """Filter and preserve unique valid error codes, expanding legacy v1 `'safety'`."""
    if not codes:
        return []
    valid_set = set(PUSH_VALID_ERROR_CODES)
    seen: list[str] = []
    for raw in codes:
        if not isinstance(raw, str):
            continue
        key = raw.strip().lower()
        if key == "safety":
            for expanded in PUSH_LEGACY_SAFETY_ERROR_CODES:
                if expanded not in seen:
                    seen.append(expanded)
            continue
        canonical = _LEGACY_ERROR_CODE_ALIASES.get(key, key)
        if canonical in valid_set and canonical not in seen:
            seen.append(canonical)
    return seen


# Backward-compatible alias
normalize_alert_types = normalize_error_codes


def alert_groups_from_legacy_alert_types(alert_types: list[str] | tuple[str, ...] | None) -> list[str]:
    """Derive enabled 4-group keys from a legacy v1 flat list of `alert_types`."""
    if not alert_types:
        return []
    found: set[str] = set()
    for raw in alert_types:
        grp = error_code_to_group(raw)
        if grp is not None:
            found.add(grp)
    # Preserve canonical group order
    return [g for g in PUSH_ALERT_GROUPS if g in found]


def expand_groups_to_error_codes(groups: list[str] | tuple[str, ...] | None) -> list[str]:
    """Expand enabled `alert_groups` to all member canonical `error_code`s."""
    group_set = set(normalize_alert_groups(groups))
    return [code for code, grp in PUSH_ERROR_CODE_TO_GROUP.items() if grp in group_set]


def normalize_cooldown_seconds(value: int | None) -> int:
    """Snap/validate cooldown seconds to allowed presets."""
    if value is None:
        return PUSH_DEFAULT_COOLDOWN_SECONDS
    if value in PUSH_ALLOWED_COOLDOWNS_SECONDS:
        return int(value)
    if isinstance(value, int) and value >= 0:
        return min(PUSH_ALLOWED_COOLDOWNS_SECONDS, key=lambda c: abs(c - value))
    return PUSH_DEFAULT_COOLDOWN_SECONDS


def normalize_offline_delay_minutes(value: int | None) -> int:
    """Snap/validate device_offline confirmation delay minutes to allowed presets."""
    if value is None or isinstance(value, bool):
        return PUSH_DEFAULT_OFFLINE_DELAY_MINUTES
    if isinstance(value, (int, float)):
        num = int(value)
        if num in PUSH_ALLOWED_OFFLINE_DELAY_MINUTES:
            return num
        if num > 0:
            return min(PUSH_ALLOWED_OFFLINE_DELAY_MINUTES, key=lambda d: abs(d - num))
    return PUSH_DEFAULT_OFFLINE_DELAY_MINUTES


def mask_fcm_token(token: str) -> str:
    """Return a masked FCM token preserving only the last 8 characters."""
    clean = (token or "").strip()
    if len(clean) <= 8:
        return "***"
    return f"***{clean[-8:]}"


@dataclass(slots=True)
class FcmServiceAccountConfig:
    """Firebase Admin SDK Service Account credentials stored on Home Assistant."""

    project_id: str
    client_email: str
    private_key: str
    token_uri: str = DEFAULT_GOOGLE_TOKEN_URI
    updated_at: int = 0
    last_verified_at: int | None = None
    last_error: str | None = None

    @classmethod
    def from_service_account_json(
        cls,
        raw_json: str,
        *,
        now_ms: int,
    ) -> FcmServiceAccountConfig:
        """Parse and validate a raw Firebase service_account JSON payload."""
        if not isinstance(raw_json, str) or not raw_json.strip():
            raise PushValidationError("Service account JSON cannot be empty.")
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as err:
            raise PushValidationError(f"Invalid JSON: {err}") from err
        if not isinstance(data, dict):
            raise PushValidationError("Service account payload must be a JSON object.")

        sa_type = str(data.get("type", "")).strip()
        if sa_type != "service_account":
            raise PushValidationError("JSON 'type' must be 'service_account'.")

        project_id = str(data.get("project_id", "")).strip()
        client_email = str(data.get("client_email", "")).strip()
        private_key = str(data.get("private_key", "")).strip()
        token_uri = str(data.get("token_uri", "")).strip() or DEFAULT_GOOGLE_TOKEN_URI

        if not project_id:
            raise PushValidationError("Missing 'project_id' in service account JSON.")
        if not client_email or "@" not in client_email:
            raise PushValidationError("Missing or invalid 'client_email' in service account JSON.")
        if "BEGIN" not in private_key or "PRIVATE KEY" not in private_key:
            raise PushValidationError("Missing or invalid PEM 'private_key' in service account JSON.")

        return cls(
            project_id=project_id,
            client_email=client_email,
            private_key=private_key,
            token_uri=token_uri,
            updated_at=now_ms,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FcmServiceAccountConfig:
        return cls(
            project_id=str(data["project_id"]),
            client_email=str(data["client_email"]),
            private_key=str(data["private_key"]),
            token_uri=str(data.get("token_uri") or DEFAULT_GOOGLE_TOKEN_URI),
            updated_at=int(data.get("updated_at") or 0),
            last_verified_at=(
                int(data["last_verified_at"])
                if data.get("last_verified_at") is not None
                else None
            ),
            last_error=data.get("last_error"),
        )

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "client_email": self.client_email,
            "private_key": self.private_key,
            "token_uri": self.token_uri,
            "updated_at": self.updated_at,
            "last_verified_at": self.last_verified_at,
            "last_error": self.last_error,
        }

    def to_public_dict(self) -> dict[str, Any]:
        """Return safe metadata without exposing private_key."""
        return {
            "configured": True,
            "project_id": self.project_id,
            "client_email": self.client_email,
            "updated_at": self.updated_at,
            "last_verified_at": self.last_verified_at,
            "last_error": self.last_error,
        }


def _sanitize_threshold_map(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for key, val in raw.items():
        if isinstance(key, str) and key.strip() and isinstance(val, dict):
            result[key.strip()] = dict(val)
    return result


def sanitize_device_error_codes_map(raw: Any) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, list[str]] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if isinstance(val, (list, tuple)):
            cleaned = normalize_error_codes(val)
            if cleaned:
                result[key.strip()] = cleaned
    return result


sanitize_muted_alert_types_map = sanitize_device_error_codes_map


def sanitize_group_muted_until_map(
    raw: Any,
    *,
    allowed_groups: tuple[str, ...] = PUSH_ALERT_GROUPS,
) -> dict[str, int]:
    """Normalize group or legacy alert-type timed mute timestamps to group keys."""
    if not isinstance(raw, dict):
        return {}
    allowed_set = set(allowed_groups)
    result: dict[str, int] = {}
    for key, val in raw.items():
        if not isinstance(key, str):
            continue
        grp = error_code_to_group(key)
        if grp is None or grp not in allowed_set:
            continue
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            continue
        epoch_ms = int(val)
        if epoch_ms > 0:
            prev = result.get(grp, 0)
            if epoch_ms > prev:
                result[grp] = epoch_ms
    return result


sanitize_alert_type_muted_until_map = sanitize_group_muted_until_map


@dataclass(slots=True)
class PushThresholds:
    """Per-device alert thresholds & per-device error-code toggles synced from the client app."""

    temp_humidity: dict[str, dict[str, Any]] = field(default_factory=dict)
    outlet_current: dict[str, dict[str, Any]] = field(default_factory=dict)
    lock_open: dict[str, dict[str, Any]] = field(default_factory=dict)
    air_quality: dict[str, dict[str, Any]] = field(default_factory=dict)
    tracker_zone: dict[str, dict[str, Any]] = field(default_factory=dict)
    water_level: dict[str, dict[str, Any]] = field(default_factory=dict)
    soil_moisture: dict[str, dict[str, Any]] = field(default_factory=dict)
    device_muted_error_codes: dict[str, list[str]] = field(default_factory=dict)
    device_enabled_error_codes: dict[str, list[str]] = field(default_factory=dict)

    @property
    def device_muted_alert_types(self) -> dict[str, list[str]]:
        return self.device_muted_error_codes

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> PushThresholds:
        if not isinstance(data, dict):
            return cls()
        raw_muted = data.get("device_muted_error_codes")
        if raw_muted is None:
            raw_muted = data.get("device_muted_alert_types")
        raw_enabled = data.get("device_enabled_error_codes")
        if raw_enabled is None:
            raw_enabled = data.get("device_enabled_alert_types")
        return cls(
            temp_humidity=_sanitize_threshold_map(data.get("temp_humidity")),
            outlet_current=_sanitize_threshold_map(data.get("outlet_current")),
            lock_open=_sanitize_threshold_map(data.get("lock_open")),
            air_quality=_sanitize_threshold_map(data.get("air_quality")),
            tracker_zone=_sanitize_threshold_map(data.get("tracker_zone")),
            water_level=_sanitize_threshold_map(data.get("water_level")),
            soil_moisture=_sanitize_threshold_map(data.get("soil_moisture")),
            device_muted_error_codes=sanitize_device_error_codes_map(raw_muted),
            device_enabled_error_codes=sanitize_device_error_codes_map(raw_enabled),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "temp_humidity": self.temp_humidity,
            "outlet_current": self.outlet_current,
            "lock_open": self.lock_open,
            "air_quality": self.air_quality,
            "tracker_zone": self.tracker_zone,
            "water_level": self.water_level,
            "soil_moisture": self.soil_moisture,
            "device_muted_error_codes": self.device_muted_error_codes,
            "device_enabled_error_codes": self.device_enabled_error_codes,
        }


@dataclass(slots=True)
class HomePushPolicy:
    """Home-wide push scope, mandatory group toggles, and offline delay configured by admins."""

    group_scopes: dict[str, str] = field(
        default_factory=lambda: dict(PUSH_DEFAULT_GROUP_SCOPES)
    )
    home_mandatory_groups: dict[str, bool] = field(
        default_factory=lambda: {k: True for k in PUSH_MANDATORY_GROUPS}
    )
    home_mandatory_muted_until: dict[str, int] = field(default_factory=dict)
    offline_delay_minutes: int = PUSH_DEFAULT_OFFLINE_DELAY_MINUTES

    @property
    def alert_scopes(self) -> dict[str, str]:
        return {
            code: self.scope_for(grp) for code, grp in PUSH_ERROR_CODE_TO_GROUP.items()
        }

    @property
    def home_mandatory_enabled(self) -> dict[str, bool]:
        safety_on = self.is_mandatory_enabled(PUSH_GROUP_SAFETY)
        return {
            **{k: safety_on for k, grp in PUSH_ERROR_CODE_TO_GROUP.items() if grp in PUSH_MANDATORY_GROUPS},
            PUSH_GROUP_SAFETY: safety_on,
        }

    def scope_for(self, group_or_code: str) -> str:
        grp = error_code_to_group(group_or_code)
        if grp is not None:
            val = self.group_scopes.get(grp)
            if val in PUSH_VALID_SCOPES:
                return val
            return PUSH_DEFAULT_GROUP_SCOPES.get(grp, PUSH_SCOPE_ROOM_SCOPED)
        return PUSH_SCOPE_ROOM_SCOPED

    def is_mandatory_enabled(self, group_or_code: str) -> bool:
        grp = error_code_to_group(group_or_code)
        if grp not in PUSH_MANDATORY_GROUPS:
            return False
        return bool(self.home_mandatory_groups.get(grp, True))

    def is_mandatory_temporarily_muted(
        self,
        group_or_code: str,
        now_ms: int | None = None,
    ) -> bool:
        grp = error_code_to_group(group_or_code)
        if grp not in PUSH_MANDATORY_GROUPS:
            return False
        muted_until = int(self.home_mandatory_muted_until.get(grp) or 0)
        if muted_until <= 0:
            return False
        current_ms = int(time.time() * 1000) if now_ms is None else now_ms
        return muted_until > current_ms

    def is_mandatory_effectively_enabled(
        self,
        group_or_code: str,
        now_ms: int | None = None,
    ) -> bool:
        return self.is_mandatory_enabled(group_or_code) and not self.is_mandatory_temporarily_muted(
            group_or_code, now_ms
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> HomePushPolicy:
        scopes = dict(PUSH_DEFAULT_GROUP_SCOPES)
        mandatory = {k: True for k in PUSH_MANDATORY_GROUPS}
        mandatory_muted_until: dict[str, int] = {}
        offline_delay = PUSH_DEFAULT_OFFLINE_DELAY_MINUTES

        if isinstance(data, dict):
            raw_group_scopes = data.get("group_scopes")
            if isinstance(raw_group_scopes, dict):
                for grp_key, scope_val in raw_group_scopes.items():
                    grp = error_code_to_group(grp_key) if isinstance(grp_key, str) else None
                    if (
                        grp in PUSH_ALERT_GROUPS
                        and isinstance(scope_val, str)
                        and scope_val.strip() in PUSH_VALID_SCOPES
                    ):
                        scopes[grp] = scope_val.strip()
            else:
                # Auto-migrate v1 per-alert_type scopes into group_scopes.
                raw_legacy_scopes = data.get("alert_scopes")
                if isinstance(raw_legacy_scopes, dict):
                    votes: dict[str, list[str]] = {g: [] for g in PUSH_ALERT_GROUPS}
                    for alert_key, scope_val in raw_legacy_scopes.items():
                        if not isinstance(alert_key, str) or not isinstance(scope_val, str):
                            continue
                        clean_scope = scope_val.strip()
                        grp = error_code_to_group(alert_key)
                        if grp in votes and clean_scope in PUSH_VALID_SCOPES:
                            votes[grp].append(clean_scope)
                    for grp, vals in votes.items():
                        if not vals:
                            continue
                        default_scope = PUSH_DEFAULT_GROUP_SCOPES[grp]
                        non_default = [v for v in vals if v != default_scope]
                        scopes[grp] = non_default[0] if len(non_default) == len(vals) or len(non_default) > 0 and len(vals) == 1 else default_scope

            raw_mandatory_groups = data.get("home_mandatory_groups")
            if isinstance(raw_mandatory_groups, dict):
                for grp in PUSH_MANDATORY_GROUPS:
                    if grp in raw_mandatory_groups:
                        mandatory[grp] = bool(raw_mandatory_groups[grp])
            else:
                raw_legacy_mandatory = data.get("home_mandatory_enabled")
                if isinstance(raw_legacy_mandatory, dict):
                    # If any mandatory key in legacy map is explicitly False, reflect it; else True
                    vals = [
                        bool(v)
                        for k, v in raw_legacy_mandatory.items()
                        if error_code_to_group(k) == PUSH_GROUP_SAFETY
                    ]
                    if vals:
                        mandatory[PUSH_GROUP_SAFETY] = any(vals) if any(v is False for v in vals) and any(v is True for v in vals) else vals[0]

            mandatory_muted_until = sanitize_group_muted_until_map(
                data.get("home_mandatory_muted_until"),
                allowed_groups=PUSH_MANDATORY_GROUPS,
            )
            offline_delay = normalize_offline_delay_minutes(data.get("offline_delay_minutes"))

        return cls(
            group_scopes=scopes,
            home_mandatory_groups=mandatory,
            home_mandatory_muted_until=mandatory_muted_until,
            offline_delay_minutes=offline_delay,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_scopes": dict(self.group_scopes),
            "home_mandatory_groups": dict(self.home_mandatory_groups),
            "home_mandatory_muted_until": dict(self.home_mandatory_muted_until),
            "offline_delay_minutes": self.offline_delay_minutes,
        }


def build_push_user_key(
    ha_user_id: str | None,
    family_account_id: str | None,
) -> str:
    """Return canonical per-user storage key (`sora:<id>` for stored Family continuity, or `ha:<id>`)."""
    if isinstance(family_account_id, str) and family_account_id.strip():
        return f"sora:{family_account_id.strip()}"
    if isinstance(ha_user_id, str) and ha_user_id.strip():
        return f"ha:{ha_user_id.strip()}"
    return "ha:default"


def family_user_key_variants(account_id: str) -> tuple[str, str]:
    """Return both legacy `sora:<id>` and neutral `family:<id>` user keys."""
    clean = account_id.strip()
    return (f"sora:{clean}", f"family:{clean}")


@dataclass(slots=True)
class UserPushPreferences:
    """Per-user push notification preferences persisted in `.storage/{domain}.push_user_prefs`."""

    alert_groups: list[str] = field(default_factory=lambda: list(PUSH_ALERT_GROUPS))
    cooldown_seconds: int = PUSH_DEFAULT_COOLDOWN_SECONDS
    device_muted_error_codes: dict[str, list[str]] = field(default_factory=dict)
    device_enabled_error_codes: dict[str, list[str]] = field(default_factory=dict)
    group_muted_until: dict[str, int] = field(default_factory=dict)
    groups_version: int = PUSH_GROUPS_VERSION
    updated_at: int = 0

    @property
    def alert_types(self) -> list[str]:
        return expand_groups_to_error_codes(self.alert_groups)

    @property
    def device_muted_alert_types(self) -> dict[str, list[str]]:
        return self.device_muted_error_codes

    @property
    def alert_type_muted_until(self) -> dict[str, int]:
        return dict(self.group_muted_until)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> UserPushPreferences:
        if not isinstance(data, dict):
            return cls()
        if "alert_groups" in data:
            groups = normalize_alert_groups(data.get("alert_groups"))
            raw_ver = data.get("groups_version")
            stored_ver = int(raw_ver) if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) else 1
            groups, _ = _migrate_alert_groups(groups, stored_ver)
        elif "alert_types" in data:
            groups = alert_groups_from_legacy_alert_types(data.get("alert_types"))
        else:
            groups = list(PUSH_ALERT_GROUPS)

        raw_muted = data.get("device_muted_error_codes")
        if raw_muted is None:
            raw_muted = data.get("device_muted_alert_types")
        raw_enabled = data.get("device_enabled_error_codes")
        if raw_enabled is None:
            raw_enabled = data.get("device_enabled_alert_types")
        raw_muted_until = data.get("group_muted_until")
        if raw_muted_until is None:
            raw_muted_until = data.get("alert_type_muted_until")

        return cls(
            alert_groups=groups,
            cooldown_seconds=normalize_cooldown_seconds(data.get("cooldown_seconds")),
            device_muted_error_codes=sanitize_device_error_codes_map(raw_muted),
            device_enabled_error_codes=sanitize_device_error_codes_map(raw_enabled),
            group_muted_until=sanitize_group_muted_until_map(raw_muted_until),
            groups_version=PUSH_GROUPS_VERSION,
            updated_at=int(data.get("updated_at") or 0),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "alert_groups": list(self.alert_groups),
            "cooldown_seconds": self.cooldown_seconds,
            "device_muted_error_codes": {
                k: list(v) for k, v in self.device_muted_error_codes.items()
            },
            "device_enabled_error_codes": {
                k: list(v) for k, v in self.device_enabled_error_codes.items()
            },
            "group_muted_until": dict(self.group_muted_until),
            "groups_version": self.groups_version,
            "updated_at": self.updated_at,
        }


@dataclass(slots=True)
class HomeDeviceThresholds:
    """Shared device alert thresholds persisted per home in `.storage/{domain}.device_thresholds`."""

    temp_humidity: dict[str, dict[str, Any]] = field(default_factory=dict)
    outlet_current: dict[str, dict[str, Any]] = field(default_factory=dict)
    lock_open: dict[str, dict[str, Any]] = field(default_factory=dict)
    air_quality: dict[str, dict[str, Any]] = field(default_factory=dict)
    tracker_zone: dict[str, dict[str, Any]] = field(default_factory=dict)
    water_level: dict[str, dict[str, Any]] = field(default_factory=dict)
    soil_moisture: dict[str, dict[str, Any]] = field(default_factory=dict)
    updated_at: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> HomeDeviceThresholds:
        if not isinstance(data, dict):
            return cls()
        return cls(
            temp_humidity=_sanitize_threshold_map(data.get("temp_humidity")),
            outlet_current=_sanitize_threshold_map(data.get("outlet_current")),
            lock_open=_sanitize_threshold_map(data.get("lock_open")),
            air_quality=_sanitize_threshold_map(data.get("air_quality")),
            tracker_zone=_sanitize_threshold_map(data.get("tracker_zone")),
            water_level=_sanitize_threshold_map(data.get("water_level")),
            soil_moisture=_sanitize_threshold_map(data.get("soil_moisture")),
            updated_at=int(data.get("updated_at") or 0),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "temp_humidity": {k: dict(v) for k, v in self.temp_humidity.items()},
            "outlet_current": {k: dict(v) for k, v in self.outlet_current.items()},
            "lock_open": {k: dict(v) for k, v in self.lock_open.items()},
            "air_quality": {k: dict(v) for k, v in self.air_quality.items()},
            "tracker_zone": {k: dict(v) for k, v in self.tracker_zone.items()},
            "water_level": {k: dict(v) for k, v in self.water_level.items()},
            "soil_moisture": {k: dict(v) for k, v in self.soil_moisture.items()},
            "updated_at": self.updated_at,
        }

    def merge(
        self,
        partial: dict[str, Any],
        *,
        seed_only: bool = False,
        now_ms: int,
    ) -> bool:
        """Merge partial category updates into shared thresholds; returns True if modified."""
        if not isinstance(partial, dict):
            return False
        changed = False
        for attr in PUSH_THRESHOLD_CATEGORIES:
            incoming = _sanitize_threshold_map(partial.get(attr))
            if not incoming:
                continue
            target: dict[str, dict[str, Any]] = getattr(self, attr)
            for dev_key, cfg in incoming.items():
                if seed_only and dev_key in target:
                    continue
                if target.get(dev_key) != cfg:
                    target[dev_key] = dict(cfg)
                    changed = True
        if changed:
            self.updated_at = now_ms
        return changed


@dataclass(slots=True)
class RegisteredPushDevice:
    """Registered client push target stored in `.storage/{domain}.push_devices`."""

    device_id: str
    device_name: str
    app_version: str
    platform: str
    fcm_token: str
    enabled: bool
    alert_groups: list[str]
    cooldown_seconds: int
    locale: str = "vi"
    ha_user_id: str | None = None
    sora_account_id: str | None = None
    sora_session_id: str | None = None
    all_rooms: bool = True
    allowed_area_ids: list[str] = field(default_factory=list)
    thresholds: PushThresholds = field(default_factory=PushThresholds)
    group_muted_until: dict[str, int] = field(default_factory=dict)
    groups_version: int = PUSH_GROUPS_VERSION
    registered_at: int = 0
    updated_at: int = 0
    last_push_at: int | None = None
    last_error: str | None = None

    @property
    def alert_types(self) -> list[str]:
        return expand_groups_to_error_codes(self.alert_groups)

    @property
    def alert_type_muted_until(self) -> dict[str, int]:
        return dict(self.group_muted_until)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RegisteredPushDevice:
        if "alert_groups" in data:
            groups = normalize_alert_groups(data.get("alert_groups"))
            raw_ver = data.get("groups_version")
            stored_ver = int(raw_ver) if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) else 1
            groups, _ = _migrate_alert_groups(groups, stored_ver)
        elif "alert_types" in data:
            groups = alert_groups_from_legacy_alert_types(data.get("alert_types"))
        else:
            groups = list(PUSH_ALERT_GROUPS)
        raw_muted_until = data.get("group_muted_until")
        if raw_muted_until is None:
            raw_muted_until = data.get("alert_type_muted_until")
        platform = str(data.get("platform") or "android").strip().lower() or "android"
        default_name = (
            "iOS Device"
            if platform in {"ios", "apple", "ipados"}
            else "Android Device"
        )
        return cls(
            device_id=str(data["device_id"]),
            device_name=str(data.get("device_name") or default_name),
            app_version=str(data.get("app_version") or ""),
            platform=platform,
            fcm_token=str(data.get("fcm_token") or ""),
            enabled=bool(data.get("enabled", True)),
            alert_groups=groups,
            cooldown_seconds=normalize_cooldown_seconds(data.get("cooldown_seconds")),
            locale=str(data.get("locale") or "vi"),
            ha_user_id=data.get("ha_user_id"),
            sora_account_id=data.get("family_account_id") or data.get("sora_account_id"),
            sora_session_id=data.get("family_session_id") or data.get("sora_session_id"),
            all_rooms=bool(data.get("all_rooms", True)),
            allowed_area_ids=[
                str(a) for a in (data.get("allowed_area_ids") or []) if isinstance(a, str)
            ],
            thresholds=PushThresholds.from_dict(data.get("thresholds")),
            group_muted_until=sanitize_group_muted_until_map(raw_muted_until),
            groups_version=PUSH_GROUPS_VERSION,
            registered_at=int(data.get("registered_at") or 0),
            updated_at=int(data.get("updated_at") or 0),
            last_push_at=(
                int(data["last_push_at"])
                if data.get("last_push_at") is not None
                else None
            ),
            last_error=data.get("last_error"),
        )

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "app_version": self.app_version,
            "platform": self.platform,
            "fcm_token": self.fcm_token,
            "enabled": self.enabled,
            "alert_groups": list(self.alert_groups),
            "cooldown_seconds": self.cooldown_seconds,
            "locale": self.locale,
            "ha_user_id": self.ha_user_id,
            "family_account_id": self.sora_account_id,
            "family_session_id": self.sora_session_id,
            "sora_account_id": self.sora_account_id,
            "sora_session_id": self.sora_session_id,
            "all_rooms": self.all_rooms,
            "allowed_area_ids": list(self.allowed_area_ids),
            "thresholds": self.thresholds.to_dict(),
            "group_muted_until": dict(self.group_muted_until),
            "groups_version": self.groups_version,
            "registered_at": self.registered_at,
            "updated_at": self.updated_at,
            "last_push_at": self.last_push_at,
            "last_error": self.last_error,
        }

    def to_public_summary(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "app_version": self.app_version,
            "platform": self.platform,
            "fcm_token_masked": mask_fcm_token(self.fcm_token),
            "enabled": self.enabled,
            "alert_groups": list(self.alert_groups),
            "cooldown_seconds": self.cooldown_seconds,
            "locale": self.locale,
            "ha_user_id": self.ha_user_id,
            "family_account_id": self.sora_account_id,
            "family_session_id": self.sora_session_id,
            "sora_account_id": self.sora_account_id,
            "sora_session_id": self.sora_session_id,
            "all_rooms": self.all_rooms,
            "allowed_area_ids": list(self.allowed_area_ids),
            "group_muted_until": dict(self.group_muted_until),
            "registered_at": self.registered_at,
            "updated_at": self.updated_at,
            "last_push_at": self.last_push_at,
            "last_error": self.last_error,
        }
