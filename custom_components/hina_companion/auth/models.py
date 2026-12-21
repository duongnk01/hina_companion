"""Data models and validation helpers for Family authentication."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

USERNAME_PATTERN = re.compile(r"^[a-z0-9_.-]{3,32}$")
ACCOUNT_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
KIOSK_PIN_PATTERN = re.compile(r"^\d{6}$")
MIN_PASSWORD_LENGTH = 4


class AuthValidationError(ValueError):
    """Raised when auth input fails validation."""


def normalize_and_validate_username(username: str) -> str:
    """Normalize username to lowercase and validate allowed characters."""
    if not isinstance(username, str):
        raise AuthValidationError("Username must be a string.")
    normalized = username.strip().lower()
    if not USERNAME_PATTERN.fullmatch(normalized):
        raise AuthValidationError(
            "Username must be 3-32 characters matching [a-z0-9_.-]."
        )
    return normalized


def validate_password(password: str) -> str:
    """Validate password length."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise AuthValidationError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
        )
    return password


def validate_account_id(account_id: str) -> str:
    """Validate account_id format to prevent path traversal."""
    if not isinstance(account_id, str) or not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise AuthValidationError("Invalid account_id format.")
    return account_id


def validate_kiosk_pin(pin: str) -> str:
    """Validate that a Kiosk PIN is exactly 6 ASCII digits."""
    if not isinstance(pin, str):
        raise AuthValidationError("Kiosk PIN must be exactly 6 digits.")
    normalized = pin.strip()
    if not KIOSK_PIN_PATTERN.fullmatch(normalized):
        raise AuthValidationError("Kiosk PIN must be exactly 6 digits.")
    return normalized


@dataclass(slots=True)
class FamilyPermissions:
    """Feature and room-scope permissions for a Family account."""

    all_rooms: bool = False
    allowed_area_ids: list[str] = field(default_factory=list)
    modify_devices: bool = False
    manage_devices: bool = False
    modify_automations: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "all_rooms": bool(self.all_rooms),
            "allowed_area_ids": list(dict.fromkeys(str(a) for a in self.allowed_area_ids if str(a).strip())),
            "modify_devices": bool(self.modify_devices),
            "manage_devices": bool(self.manage_devices),
            "modify_automations": bool(self.modify_automations),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> FamilyPermissions:
        if not isinstance(data, dict):
            return cls()
        raw_areas = data.get("allowed_area_ids") or []
        areas = [str(a).strip() for a in raw_areas if str(a).strip()]
        return cls(
            all_rooms=bool(data.get("all_rooms", False)),
            allowed_area_ids=list(dict.fromkeys(areas)),
            modify_devices=bool(data.get("modify_devices", False)),
            manage_devices=bool(data.get("manage_devices", False)),
            modify_automations=bool(data.get("modify_automations", False)),
        )


@dataclass(slots=True)
class FamilyAccount:
    """Persisted Family user account."""

    account_id: str
    username: str
    display_name: str
    password_hash: str
    enabled: bool
    permissions: FamilyPermissions
    created_at: int
    updated_at: int
    kiosk_pin_hash: str | None = None

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "username": self.username,
            "display_name": self.display_name,
            "password_hash": self.password_hash,
            "kiosk_pin_hash": self.kiosk_pin_hash,
            "enabled": bool(self.enabled),
            "permissions": self.permissions.to_dict(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "username": self.username,
            "display_name": self.display_name,
            "enabled": bool(self.enabled),
            "has_kiosk_pin": bool(self.kiosk_pin_hash),
            "permissions": self.permissions.to_dict(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FamilyAccount:
        return cls(
            account_id=str(data["account_id"]),
            username=str(data["username"]),
            display_name=str(data.get("display_name") or data["username"]),
            password_hash=str(data["password_hash"]),
            enabled=bool(data.get("enabled", True)),
            permissions=FamilyPermissions.from_dict(data.get("permissions")),
            created_at=int(data.get("created_at", 0)),
            updated_at=int(data.get("updated_at", 0)),
            kiosk_pin_hash=data.get("kiosk_pin_hash") or None,
        )


@dataclass(slots=True)
class FamilySessionRecord:
    """Active Family session persisted in .storage/{domain}.auth."""

    session_id: str
    token_hash: str
    account_id: str
    device_name: str
    app_version: str
    ha_refresh_token_id: str | None
    created_at: int
    last_seen_at: int

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "token_hash": self.token_hash,
            "account_id": self.account_id,
            "device_name": self.device_name,
            "app_version": self.app_version,
            "ha_refresh_token_id": self.ha_refresh_token_id,
            "created_at": self.created_at,
            "last_seen_at": self.last_seen_at,
        }

    def to_public_dict(self, account: FamilyAccount | None) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "account_id": self.account_id,
            "username": account.username if account else "",
            "display_name": account.display_name if account else "",
            "device_name": self.device_name,
            "app_version": self.app_version,
            "created_at": self.created_at,
            "last_seen_at": self.last_seen_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FamilySessionRecord:
        return cls(
            session_id=str(data["session_id"]),
            token_hash=str(data["token_hash"]),
            account_id=str(data["account_id"]),
            device_name=str(data.get("device_name") or "Unknown Device"),
            app_version=str(data.get("app_version") or ""),
            ha_refresh_token_id=data.get("ha_refresh_token_id"),
            created_at=int(data.get("created_at", 0)),
            last_seen_at=int(data.get("last_seen_at", 0)),
        )


@dataclass(slots=True)
class FamilyOtpRecord:
    """In-memory single-use 6-digit pairing OTP."""

    otp_id: str
    code_hash: str
    masked_code: str
    note: str
    created_at: int
    expires_at: int
    created_by_user_id: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "otp_id": self.otp_id,
            "masked_code": self.masked_code,
            "note": self.note,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


# Backward-compatible aliases
SoraPermissions = FamilyPermissions
SoraAccount = FamilyAccount
SoraSessionRecord = FamilySessionRecord
SoraOtpRecord = FamilyOtpRecord
