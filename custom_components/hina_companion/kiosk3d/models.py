"""Data models and validation helpers for the Kiosk 3D module."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from ..const import (
    KIOSK_DEFAULT_IDLE_TIMEOUT_SECONDS,
    KIOSK_MAX_IDLE_TIMEOUT_SECONDS,
    KIOSK_MIN_IDLE_TIMEOUT_SECONDS,
    KIOSK_STANDBY_VIEW_ONLY_HOUSE,
    KIOSK_VALID_STANDBY_MODES,
)

PLAN_ID_PATTERN = re.compile(r"^[a-z0-9_]{1,32}$")


class Kiosk3dValidationError(ValueError):
    """Raised when Kiosk 3D configuration fails validation."""


def normalize_standby_mode(mode: str | None) -> str:
    """Validate and return a canonical standby_mode."""
    candidate = str(mode or KIOSK_STANDBY_VIEW_ONLY_HOUSE).strip().lower()
    if candidate not in KIOSK_VALID_STANDBY_MODES:
        raise Kiosk3dValidationError(
            f"standby_mode must be one of: {', '.join(KIOSK_VALID_STANDBY_MODES)}."
        )
    return candidate


def clamp_idle_timeout(seconds: Any) -> int:
    """Parse and clamp idle_timeout_seconds to safe bounds."""
    try:
        value = int(seconds)
    except (TypeError, ValueError) as err:
        raise Kiosk3dValidationError("idle_timeout_seconds must be an integer.") from err
    return max(KIOSK_MIN_IDLE_TIMEOUT_SECONDS, min(KIOSK_MAX_IDLE_TIMEOUT_SECONDS, value))


def validate_plan_id(plan_id: str | None) -> str:
    """Validate a neonplan3d plan identifier."""
    candidate = str(plan_id or "main").strip().lower() or "main"
    if not PLAN_ID_PATTERN.fullmatch(candidate):
        raise Kiosk3dValidationError("Invalid default_plan_id format.")
    return candidate


@dataclass(slots=True)
class Kiosk3dConfig:
    """Persistent configuration for Kiosk 3D tablets."""

    standby_mode: str = KIOSK_STANDBY_VIEW_ONLY_HOUSE
    standby_area_ids: list[str] = field(default_factory=list)
    default_plan_id: str = "main"
    idle_timeout_seconds: int = KIOSK_DEFAULT_IDLE_TIMEOUT_SECONDS
    admin_pin_hash: str | None = None

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "standby_mode": self.standby_mode,
            "standby_area_ids": list(
                dict.fromkeys(str(a).strip() for a in self.standby_area_ids if str(a).strip())
            ),
            "default_plan_id": self.default_plan_id,
            "idle_timeout_seconds": int(self.idle_timeout_seconds),
            "admin_pin_hash": self.admin_pin_hash,
        }

    def to_public_dict(self, *, neonplan3d_available: bool = False) -> dict[str, Any]:
        return {
            "standby_mode": self.standby_mode,
            "standby_area_ids": list(
                dict.fromkeys(str(a).strip() for a in self.standby_area_ids if str(a).strip())
            ),
            "default_plan_id": self.default_plan_id,
            "idle_timeout_seconds": int(self.idle_timeout_seconds),
            "has_admin_pin": bool(self.admin_pin_hash),
            "neonplan3d_available": bool(neonplan3d_available),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Kiosk3dConfig:
        if not isinstance(data, dict):
            return cls()
        raw_mode = str(data.get("standby_mode") or KIOSK_STANDBY_VIEW_ONLY_HOUSE).strip().lower()
        mode = raw_mode if raw_mode in KIOSK_VALID_STANDBY_MODES else KIOSK_STANDBY_VIEW_ONLY_HOUSE
        raw_areas = data.get("standby_area_ids") or []
        areas = list(dict.fromkeys(str(a).strip() for a in raw_areas if str(a).strip()))
        raw_plan = str(data.get("default_plan_id") or "main").strip().lower()
        plan_id = raw_plan if PLAN_ID_PATTERN.fullmatch(raw_plan) else "main"
        try:
            timeout = clamp_idle_timeout(
                data.get("idle_timeout_seconds", KIOSK_DEFAULT_IDLE_TIMEOUT_SECONDS)
            )
        except Kiosk3dValidationError:
            timeout = KIOSK_DEFAULT_IDLE_TIMEOUT_SECONDS
        return cls(
            standby_mode=mode,
            standby_area_ids=areas,
            default_plan_id=plan_id,
            idle_timeout_seconds=timeout,
            admin_pin_hash=data.get("admin_pin_hash") or None,
        )
