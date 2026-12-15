"""Data models and validation helpers for Hina Companion mobile trackers."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

from ..const import (
    DEVICE_ID_PATTERN,
    DOMAIN,
    MOBILE_TRACKER_DEVICE_ID_PREFIX,
)


class MobileTrackerValidationError(ValueError):
    """Raised when mobile tracker registration or telemetry payload is invalid."""


def validate_tracker_device_id(device_id: str) -> str:
    """Validate and normalize a mobile client device identifier."""
    if not isinstance(device_id, str) or not DEVICE_ID_PATTERN.fullmatch(device_id.strip()):
        raise MobileTrackerValidationError("Invalid device_id format.")
    return device_id.strip()


def build_tracker_device_identifier(device_id: str) -> tuple[str, str]:
    """Return Home Assistant device identifier tuple for a mobile tracker."""
    return (DOMAIN, f"{MOBILE_TRACKER_DEVICE_ID_PREFIX}{device_id.strip()}")


def parse_tracker_device_id_from_identifier(ident: Any) -> str | None:
    """Extract mobile device_id from a `(DOMAIN, 'mobile_tracker_<id>')` identifier."""
    if not isinstance(ident, str):
        return None
    if not ident.startswith(MOBILE_TRACKER_DEVICE_ID_PREFIX):
        return None
    raw_id = ident[len(MOBILE_TRACKER_DEVICE_ID_PREFIX):].strip()
    return raw_id or None


def build_tracker_user_key(
    ha_user_id: str | None,
    sora_account_id: str | None,
) -> str:
    """Resolve canonical owner key (`family:<id>` or `ha:<id>`)."""
    if isinstance(sora_account_id, str) and sora_account_id.strip():
        return f"family:{sora_account_id.strip()}"
    if isinstance(ha_user_id, str) and ha_user_id.strip():
        return f"ha:{ha_user_id.strip()}"
    return "ha:default"


def validate_latitude(value: Any) -> float | None:
    """Validate optional WGS84 latitude in [-90.0, 90.0]."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MobileTrackerValidationError("latitude must be a number.")
    lat = float(value)
    if not (-90.0 <= lat <= 90.0):
        raise MobileTrackerValidationError("latitude must be between -90 and 90.")
    return lat


def validate_longitude(value: Any) -> float | None:
    """Validate optional WGS84 longitude in [-180.0, 180.0]."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MobileTrackerValidationError("longitude must be a number.")
    lon = float(value)
    if not (-180.0 <= lon <= 180.0):
        raise MobileTrackerValidationError("longitude must be between -180 and 180.")
    return lon


def validate_gps_accuracy(value: Any) -> int | None:
    """Validate optional GPS accuracy in meters (>= 0)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MobileTrackerValidationError("gps_accuracy must be a number.")
    acc = int(round(float(value)))
    if acc < 0:
        raise MobileTrackerValidationError("gps_accuracy must be >= 0.")
    return acc


def validate_battery_level(value: Any) -> int | None:
    """Validate optional battery percentage in [0, 100]."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MobileTrackerValidationError("battery_level must be a number.")
    pct = int(round(float(value)))
    if not (0 <= pct <= 100):
        raise MobileTrackerValidationError("battery_level must be between 0 and 100.")
    return pct


def validate_non_negative_float(value: Any, field_name: str) -> float | None:
    """Validate optional non-negative floating metric (speed, course, etc.)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MobileTrackerValidationError(f"{field_name} must be a number.")
    num = float(value)
    if num < 0.0:
        raise MobileTrackerValidationError(f"{field_name} must be >= 0.")
    return num


def sanitize_optional_text(value: Any, *, max_len: int = 160) -> str | None:
    """Normalize optional metadata string fields."""
    if not isinstance(value, str):
        return None
    clean = value.strip()
    if not clean:
        return None
    return clean[:max_len]


def sanitize_location_name(value: Any) -> str | None:
    """Normalize optional explicit location override (e.g. 'home')."""
    clean = sanitize_optional_text(value, max_len=64)
    if clean is None:
        return None
    lowered = clean.lower()
    if lowered in {"unknown", "unavailable"}:
        return None
    if lowered in {"home", "not_home"}:
        return lowered
    return clean


@dataclass(slots=True)
class MobileTrackerDevice:
    """Registered client phone/tablet device exposed as HA `device_tracker` + sensors."""

    device_id: str
    device_name: str
    manufacturer: str | None = None
    model: str | None = None
    platform: str = "android"
    app_version: str = ""
    ha_user_id: str | None = None
    sora_account_id: str | None = None
    sora_session_id: str | None = None
    owner_name: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    gps_accuracy: int | None = None
    battery_level: int | None = None
    is_charging: bool | None = None
    wifi_ssid: str | None = None
    location_name: str | None = None
    speed: float | None = None
    course: float | None = None
    altitude: float | None = None
    registered_at: int = 0
    updated_at: int = 0
    last_seen_at: int | None = None

    @property
    def owner_user_key(self) -> str:
        return build_tracker_user_key(self.ha_user_id, self.sora_account_id)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MobileTrackerDevice:
        platform = str(data.get("platform") or "android").strip().lower() or "android"
        default_name = (
            "iOS Device" if platform in {"ios", "apple", "ipados"} else "Android Device"
        )
        now = int(time.time() * 1000)
        return cls(
            device_id=validate_tracker_device_id(str(data["device_id"])),
            device_name=str(data.get("device_name") or default_name).strip() or default_name,
            manufacturer=sanitize_optional_text(data.get("manufacturer")),
            model=sanitize_optional_text(data.get("model")),
            platform=platform,
            app_version=str(data.get("app_version") or "").strip(),
            ha_user_id=sanitize_optional_text(data.get("ha_user_id")),
            sora_account_id=sanitize_optional_text(
                data.get("sora_account_id") or data.get("family_account_id")
            ),
            sora_session_id=sanitize_optional_text(
                data.get("sora_session_id") or data.get("family_session_id")
            ),
            owner_name=sanitize_optional_text(data.get("owner_name")),
            latitude=(
                float(data["latitude"]) if data.get("latitude") is not None else None
            ),
            longitude=(
                float(data["longitude"]) if data.get("longitude") is not None else None
            ),
            gps_accuracy=(
                int(data["gps_accuracy"]) if data.get("gps_accuracy") is not None else None
            ),
            battery_level=(
                int(data["battery_level"]) if data.get("battery_level") is not None else None
            ),
            is_charging=(
                bool(data["is_charging"]) if data.get("is_charging") is not None else None
            ),
            wifi_ssid=sanitize_optional_text(data.get("wifi_ssid")),
            location_name=sanitize_location_name(data.get("location_name")),
            speed=(float(data["speed"]) if data.get("speed") is not None else None),
            course=(float(data["course"]) if data.get("course") is not None else None),
            altitude=(float(data["altitude"]) if data.get("altitude") is not None else None),
            registered_at=int(data.get("registered_at") or now),
            updated_at=int(data.get("updated_at") or now),
            last_seen_at=(
                int(data["last_seen_at"]) if data.get("last_seen_at") is not None else None
            ),
        )

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "platform": self.platform,
            "app_version": self.app_version,
            "ha_user_id": self.ha_user_id,
            "sora_account_id": self.sora_account_id,
            "sora_session_id": self.sora_session_id,
            "owner_name": self.owner_name,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "gps_accuracy": self.gps_accuracy,
            "battery_level": self.battery_level,
            "is_charging": self.is_charging,
            "wifi_ssid": self.wifi_ssid,
            "location_name": self.location_name,
            "speed": self.speed,
            "course": self.course,
            "altitude": self.altitude,
            "registered_at": self.registered_at,
            "updated_at": self.updated_at,
            "last_seen_at": self.last_seen_at,
        }

    def to_public_dict(
        self,
        *,
        ha_device_id: str | None = None,
        entity_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        resolved_entities = list(entity_ids or [])
        primary_tracker_entity = next(
            (eid for eid in resolved_entities if eid.startswith("device_tracker.")),
            None,
        )
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "platform": self.platform,
            "app_version": self.app_version,
            "ha_device_id": ha_device_id,
            "entity_id": primary_tracker_entity,
            "entity_ids": resolved_entities,
            "owner_user_key": self.owner_user_key,
            "owner_account_id": self.sora_account_id,
            "owner_name": self.owner_name,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "gps_accuracy": self.gps_accuracy,
            "battery_level": self.battery_level,
            "is_charging": self.is_charging,
            "wifi_ssid": self.wifi_ssid,
            "location_name": self.location_name,
            "speed": self.speed,
            "course": self.course,
            "registered_at": self.registered_at,
            "updated_at": self.updated_at,
            "last_seen_at": self.last_seen_at,
        }
