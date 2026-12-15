"""Persistent auth store manager for Family accounts, sessions, and OTPs."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..const import (
    AUTH_OTP_MAX_ATTEMPTS,
    AUTH_OTP_RATE_LIMIT_WINDOW_SECONDS,
    AUTH_OTP_TTL_SECONDS,
    AUTH_STORAGE_KEY,
    EVENT_AUTH_UPDATED,
    STORAGE_VERSION,
)
from .models import (
    AuthValidationError,
    FamilyAccount,
    FamilyOtpRecord,
    FamilyPermissions,
    FamilySessionRecord,
    normalize_and_validate_tracker_entity_id,
    normalize_and_validate_username,
    validate_password,
)

PBKDF2_ITERATIONS = 200_000
_UNSET: Any = object()


class AccountNotFoundError(LookupError):
    """Raised when an account_id does not exist."""


class DuplicateUsernameError(ValueError):
    """Raised when creating an account with an existing username."""


class InvalidCredentialsError(PermissionError):
    """Raised when login or password check fails."""


class AccountDisabledError(PermissionError):
    """Raised when logging into or using a disabled account."""


class InvalidFamilyTokenError(PermissionError):
    """Raised when a family_token/sora_token is missing, unknown, or revoked."""


InvalidSoraTokenError = InvalidFamilyTokenError


class SessionNotFoundError(LookupError):
    """Raised when a session_id does not exist."""


class OtpNotFoundError(LookupError):
    """Raised when an otp_id does not exist."""


class InvalidOtpError(ValueError):
    """Raised when an OTP code is invalid."""


class OtpExpiredError(PermissionError):
    """Raised when an OTP code has expired."""


class RateLimitedError(PermissionError):
    """Raised when OTP exchange exceeds the per-IP rate limit."""


def hash_password(password: str) -> str:
    """Hash password with PBKDF2-HMAC-SHA256 (200k rounds, 16-byte random salt)."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        algo, iter_str, salt_hex, hash_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, TypeError):
        return False

    actual = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(actual, expected)


def hash_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of a raw bearer/session/OTP token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class FamilyAuthStoreManager:
    """Manage Family accounts, sessions, and pairing OTPs."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, AUTH_STORAGE_KEY
        )
        self._lock = asyncio.Lock()
        self._loaded = False
        self._accounts: dict[str, FamilyAccount] = {}
        self._sessions: dict[str, FamilySessionRecord] = {}
        self._otps: dict[str, FamilyOtpRecord] = {}
        self._ip_attempts: dict[str, list[float]] = {}
        # token_hash -> (account_id, expires_monotonic) for final profile/save flush after session_revoked
        self._revoked_profile_grace: dict[str, tuple[str, float]] = {}

    async def async_load(self) -> None:
        """Load accounts and sessions from .storage/{DOMAIN}.auth."""
        async with self._lock:
            if self._loaded:
                return
            data = await self._store.async_load()
            if isinstance(data, dict):
                for raw_acc in data.get("accounts", []):
                    if isinstance(raw_acc, dict) and "account_id" in raw_acc:
                        acc = FamilyAccount.from_dict(raw_acc)
                        self._accounts[acc.account_id] = acc
                for raw_sess in data.get("sessions", []):
                    if isinstance(raw_sess, dict) and "session_id" in raw_sess:
                        sess = FamilySessionRecord.from_dict(raw_sess)
                        if sess.account_id in self._accounts:
                            self._sessions[sess.session_id] = sess
            self._loaded = True

    async def _ensure_loaded(self) -> None:
        if not self._loaded:
            await self.async_load()

    async def _async_save_locked(self) -> None:
        payload = {
            "accounts": [acc.to_storage_dict() for acc in self._accounts.values()],
            "sessions": [sess.to_storage_dict() for sess in self._sessions.values()],
        }
        await self._store.async_save(payload)

    def _fire_auth_event(
        self,
        action: str,
        account_id: str,
        session_id: str | None = None,
        permissions: FamilyPermissions | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        bus = getattr(self._hass, "bus", None)
        if bus is None or not hasattr(bus, "async_fire"):
            return
        data: dict[str, Any] = {
            "action": action,
            "account_id": account_id,
        }
        if session_id is not None:
            data["session_id"] = session_id
        if permissions is not None:
            data["permissions"] = permissions.to_dict()
        if extra:
            for key, val in extra.items():
                if key not in data:
                    data[key] = val
        bus.async_fire(EVENT_AUTH_UPDATED, data)

    def _purge_expired_otps_locked(self, now_sec: int) -> None:
        expired_ids = [
            otp_id
            for otp_id, rec in self._otps.items()
            if rec.expires_at <= now_sec
        ]
        for otp_id in expired_ids:
            self._otps.pop(otp_id, None)

    async def async_create_otp(
        self,
        note: str = "",
        created_by_user_id: str | None = None,
        ttl_seconds: int = AUTH_OTP_TTL_SECONDS,
    ) -> dict[str, Any]:
        """Generate a 6-digit single-use pairing OTP stored in memory."""
        await self._ensure_loaded()
        now_sec = int(time.time())
        code = f"{secrets.randbelow(1_000_000):06d}"
        otp_id = f"otp_{secrets.token_hex(6)}"
        masked = f"{code[:2]}****"
        record = FamilyOtpRecord(
            otp_id=otp_id,
            code_hash=hash_token(code),
            masked_code=masked,
            note=str(note or "").strip()[:120],
            created_at=now_sec * 1000,
            expires_at=now_sec + max(30, int(ttl_seconds)),
            created_by_user_id=created_by_user_id,
        )
        async with self._lock:
            self._purge_expired_otps_locked(now_sec)
            self._otps[otp_id] = record
        return {
            "otp_id": otp_id,
            "code": code,
            "expires_at": record.expires_at,
            "ttl_seconds": max(30, int(ttl_seconds)),
            "note": record.note,
        }

    async def async_list_otps(self) -> list[dict[str, Any]]:
        """List active (non-expired) pairing OTPs."""
        await self._ensure_loaded()
        now_sec = int(time.time())
        async with self._lock:
            self._purge_expired_otps_locked(now_sec)
            return [rec.to_public_dict() for rec in self._otps.values()]

    async def async_revoke_otp(self, otp_id: str) -> bool:
        """Revoke an active OTP by ID."""
        await self._ensure_loaded()
        async with self._lock:
            removed = self._otps.pop(otp_id, None)
            if removed is None:
                raise OtpNotFoundError(f"OTP '{otp_id}' not found.")
        return True

    async def async_verify_otp(
        self,
        code: str,
        remote_ip: str = "unknown",
        consume: bool = False,
    ) -> FamilyOtpRecord:
        """Verify a 6-digit verification code with per-IP rate limiting; optionally consume it."""
        await self._ensure_loaded()
        now_mono = time.monotonic()
        now_sec = int(time.time())
        normalized_code = str(code or "").strip()

        async with self._lock:
            # Rate-limit check per IP
            window_start = now_mono - AUTH_OTP_RATE_LIMIT_WINDOW_SECONDS
            attempts = [
                ts for ts in self._ip_attempts.get(remote_ip, []) if ts >= window_start
            ]
            if len(attempts) >= AUTH_OTP_MAX_ATTEMPTS:
                self._ip_attempts[remote_ip] = attempts
                raise RateLimitedError("Too many OTP attempts. Please try again later.")
            attempts.append(now_mono)
            self._ip_attempts[remote_ip] = attempts

            if len(normalized_code) != 6 or not normalized_code.isdigit():
                raise InvalidOtpError("OTP must be a 6-digit numeric code.")

            candidate_hash = hash_token(normalized_code)
            matched_id: str | None = None
            matched_expired = False
            for otp_id, rec in list(self._otps.items()):
                if hmac.compare_digest(rec.code_hash, candidate_hash):
                    if rec.expires_at <= now_sec:
                        matched_expired = True
                        self._otps.pop(otp_id, None)
                    else:
                        matched_id = otp_id
                    break

            self._purge_expired_otps_locked(now_sec)

            if matched_expired:
                raise OtpExpiredError("OTP has expired.")
            if matched_id is None:
                raise InvalidOtpError("Invalid OTP code.")

            # Clear rate limit history on success
            self._ip_attempts.pop(remote_ip, None)
            if consume:
                return self._otps.pop(matched_id)
            return self._otps[matched_id]

    async def async_verify_and_consume_otp(
        self,
        code: str,
        remote_ip: str = "unknown",
    ) -> FamilyOtpRecord:
        """Verify a 6-digit OTP with per-IP rate limiting and consume it on match."""
        return await self.async_verify_otp(code, remote_ip=remote_ip, consume=True)

    async def async_list_accounts(self) -> list[dict[str, Any]]:
        """Return all Family accounts (public fields only)."""
        await self._ensure_loaded()
        async with self._lock:
            return [acc.to_public_dict() for acc in self._accounts.values()]

    async def async_create_account(
        self,
        username: str,
        display_name: str,
        password: str,
        enabled: bool = True,
        permissions: dict[str, Any] | FamilyPermissions | None = None,
        tracker_entity_id: str | None = None,
        notify_presence: bool = True,
    ) -> dict[str, Any]:
        """Create a new Family account."""
        await self._ensure_loaded()
        norm_username = normalize_and_validate_username(username)
        valid_password = validate_password(password)
        norm_tracker = normalize_and_validate_tracker_entity_id(tracker_entity_id)
        perms = (
            permissions
            if isinstance(permissions, FamilyPermissions)
            else FamilyPermissions.from_dict(permissions)
        )
        now_ms = int(time.time() * 1000)

        async with self._lock:
            for existing in self._accounts.values():
                if existing.username == norm_username:
                    raise DuplicateUsernameError(
                        f"Username '{norm_username}' already exists."
                    )

            if norm_tracker is not None:
                for existing in self._accounts.values():
                    if existing.tracker_entity_id == norm_tracker:
                        existing.tracker_entity_id = None
                        existing.updated_at = now_ms

            account_id = f"acc_{norm_username}_{secrets.token_hex(3)}"
            account = FamilyAccount(
                account_id=account_id,
                username=norm_username,
                display_name=str(display_name or norm_username).strip() or norm_username,
                password_hash=hash_password(valid_password),
                enabled=bool(enabled),
                permissions=perms,
                created_at=now_ms,
                updated_at=now_ms,
                tracker_entity_id=norm_tracker,
                notify_presence=bool(notify_presence),
            )
            self._accounts[account_id] = account
            await self._async_save_locked()
            return account.to_public_dict()

    async def async_update_account(
        self,
        account_id: str,
        display_name: str | None = None,
        enabled: bool | None = None,
        permissions: dict[str, Any] | FamilyPermissions | None = None,
        tracker_entity_id: str | None = _UNSET,
        notify_presence: bool | None = None,
    ) -> dict[str, Any]:
        """Update display_name, enabled flag, permissions, or tracker binding for an account."""
        await self._ensure_loaded()
        norm_tracker = (
            normalize_and_validate_tracker_entity_id(tracker_entity_id)
            if tracker_entity_id is not _UNSET
            else _UNSET
        )
        now_ms = int(time.time() * 1000)

        async with self._lock:
            account = self._accounts.get(account_id)
            if account is None:
                raise AccountNotFoundError(f"Account '{account_id}' not found.")

            was_enabled = account.enabled
            permissions_changed = False

            if display_name is not None:
                cleaned = str(display_name).strip()
                if not cleaned:
                    raise AuthValidationError("display_name cannot be empty.")
                account.display_name = cleaned

            if enabled is not None:
                account.enabled = bool(enabled)

            if permissions is not None:
                new_perms = (
                    permissions
                    if isinstance(permissions, FamilyPermissions)
                    else FamilyPermissions.from_dict(permissions)
                )
                if new_perms.to_dict() != account.permissions.to_dict():
                    account.permissions = new_perms
                    permissions_changed = True

            if norm_tracker is not _UNSET:
                if norm_tracker is not None:
                    for other in self._accounts.values():
                        if other.account_id != account_id and other.tracker_entity_id == norm_tracker:
                            other.tracker_entity_id = None
                            other.updated_at = now_ms
                account.tracker_entity_id = norm_tracker

            if notify_presence is not None:
                account.notify_presence = bool(notify_presence)

            account.updated_at = now_ms

            if was_enabled and not account.enabled:
                # Revoke active sessions when disabling account
                to_remove = [
                    sid
                    for sid, sess in self._sessions.items()
                    if sess.account_id == account_id
                ]
                for sid in to_remove:
                    self._sessions.pop(sid, None)

            await self._async_save_locked()
            public_acc = account.to_public_dict()

        if was_enabled and not account.enabled:
            self._fire_auth_event("account_disabled", account_id)
        elif not was_enabled and account.enabled:
            self._fire_auth_event("account_enabled", account_id)
        elif permissions_changed:
            self._fire_auth_event(
                "permissions_updated",
                account_id,
                permissions=account.permissions,
            )

        return public_acc

    async def async_reset_password(self, account_id: str, new_password: str) -> bool:
        """Admin reset password for a Family account."""
        await self._ensure_loaded()
        valid_password = validate_password(new_password)
        now_ms = int(time.time() * 1000)

        async with self._lock:
            account = self._accounts.get(account_id)
            if account is None:
                raise AccountNotFoundError(f"Account '{account_id}' not found.")
            account.password_hash = hash_password(valid_password)
            account.updated_at = now_ms
            await self._async_save_locked()
        return True

    async def async_delete_account(self, account_id: str) -> bool:
        """Delete an account and all of its active sessions."""
        await self._ensure_loaded()
        async with self._lock:
            account = self._accounts.pop(account_id, None)
            if account is None:
                raise AccountNotFoundError(f"Account '{account_id}' not found.")
            to_remove = [
                sid
                for sid, sess in self._sessions.items()
                if sess.account_id == account_id
            ]
            for sid in to_remove:
                self._sessions.pop(sid, None)
            await self._async_save_locked()

        self._fire_auth_event("account_deleted", account_id)
        return True

    async def async_login(
        self,
        username: str,
        password: str,
        device_name: str = "Unknown Device",
        app_version: str = "",
        ha_refresh_token_id: str | None = None,
        verification_code: str | None = None,
    ) -> dict[str, Any]:
        """Authenticate Family username + password and issue a family_token session."""
        await self._ensure_loaded()
        norm_username = str(username or "").strip().lower()
        now_ms = int(time.time() * 1000)

        async with self._lock:
            matched: FamilyAccount | None = None
            for acc in self._accounts.values():
                if acc.username == norm_username:
                    matched = acc
                    break

            if matched is None or not verify_password(str(password or ""), matched.password_hash):
                raise InvalidCredentialsError("Invalid username or password.")

            if not matched.enabled:
                raise AccountDisabledError("This Family account has been disabled.")

            # Consume verification code only after Family authentication succeeds
            norm_code = str(verification_code or "").strip()
            used_otp = len(norm_code) == 6 and norm_code.isdigit()
            if used_otp:
                candidate_hash = hash_token(norm_code)
                for otp_id, rec in list(self._otps.items()):
                    if hmac.compare_digest(rec.code_hash, candidate_hash):
                        self._otps.pop(otp_id, None)
                        break

            raw_token = f"fam_{secrets.token_urlsafe(32)}"
            session_id = f"sess_{secrets.token_hex(8)}"
            session = FamilySessionRecord(
                session_id=session_id,
                token_hash=hash_token(raw_token),
                account_id=matched.account_id,
                device_name=str(device_name or "Unknown Device").strip() or "Unknown Device",
                app_version=str(app_version or "").strip(),
                ha_refresh_token_id=ha_refresh_token_id,
                created_at=now_ms,
                last_seen_at=now_ms,
            )
            self._sessions[session_id] = session
            await self._async_save_locked()
            res_payload = {
                "family_token": raw_token,
                "sora_token": raw_token,
                "session_id": session_id,
                "account": matched.to_public_dict(),
            }

        self._fire_auth_event(
            "session_created",
            matched.account_id,
            session_id=session_id,
            extra={
                "device_name": session.device_name,
                "used_otp": used_otp,
            },
        )
        return res_payload

    def _find_session_by_token_locked(
        self, family_token: str
    ) -> tuple[FamilySessionRecord, FamilyAccount]:
        if not family_token or not isinstance(family_token, str):
            raise InvalidFamilyTokenError("Missing or invalid family token.")
        candidate_hash = hash_token(family_token)
        for sess in self._sessions.values():
            if hmac.compare_digest(sess.token_hash, candidate_hash):
                acc = self._accounts.get(sess.account_id)
                if acc is None:
                    raise InvalidFamilyTokenError("Account no longer exists.")
                if not acc.enabled:
                    raise AccountDisabledError("Account is disabled.")
                return sess, acc
        raise InvalidFamilyTokenError("Session not found or revoked.")

    async def async_get_me(self, family_token: str) -> dict[str, Any]:
        """Validate family token, refresh last_seen_at, and return account info."""
        await self._ensure_loaded()
        now_ms = int(time.time() * 1000)
        async with self._lock:
            sess, acc = self._find_session_by_token_locked(family_token)
            sess.last_seen_at = now_ms
            return {
                "valid": True,
                "session_id": sess.session_id,
                "account": acc.to_public_dict(),
            }

    async def async_resolve_account_id(self, family_token: str) -> str:
        """Validate family token and return its account_id."""
        await self._ensure_loaded()
        async with self._lock:
            _, acc = self._find_session_by_token_locked(family_token)
            return acc.account_id

    async def async_resolve_account_id_for_profile_save(self, family_token: str) -> str:
        """Validate family token or allow a short one-time grace flush right after session_revoked."""
        await self._ensure_loaded()
        now_mono = time.monotonic()
        async with self._lock:
            try:
                _, acc = self._find_session_by_token_locked(family_token)
                return acc.account_id
            except InvalidFamilyTokenError:
                if not family_token or not isinstance(family_token, str):
                    raise
                # Purge expired grace entries
                for k, (_, exp) in list(self._revoked_profile_grace.items()):
                    if exp <= now_mono:
                        self._revoked_profile_grace.pop(k, None)
                entry = self._revoked_profile_grace.pop(hash_token(family_token), None)
                if entry is None:
                    raise
                account_id, expires_at = entry
                if expires_at <= now_mono:
                    raise
                acc = self._accounts.get(account_id)
                if acc is None:
                    raise InvalidFamilyTokenError("Account no longer exists.")
                if not acc.enabled:
                    raise AccountDisabledError("This Family account has been disabled.")
                return acc.account_id

    async def async_logout(self, family_token: str) -> bool:
        """Invalidate a Family session by its family_token/sora_token."""
        await self._ensure_loaded()
        async with self._lock:
            sess, _ = self._find_session_by_token_locked(family_token)
            self._sessions.pop(sess.session_id, None)
            await self._async_save_locked()
        return True

    async def async_change_password(
        self,
        family_token: str | None = None,
        current_password: str = "",
        new_password: str = "",
        *,
        sora_token: str | None = None,
    ) -> bool:
        """Allow an authenticated Family user to change their own password."""
        await self._ensure_loaded()
        token = family_token if family_token is not None else (sora_token or "")
        valid_new = validate_password(new_password)
        now_ms = int(time.time() * 1000)

        async with self._lock:
            _, acc = self._find_session_by_token_locked(token)
            if not verify_password(str(current_password or ""), acc.password_hash):
                raise InvalidCredentialsError("Current password is incorrect.")
            acc.password_hash = hash_password(valid_new)
            acc.updated_at = now_ms
            await self._async_save_locked()
        return True

    async def async_list_sessions(self) -> list[dict[str, Any]]:
        """List all active Family sessions."""
        await self._ensure_loaded()
        async with self._lock:
            return [
                sess.to_public_dict(self._accounts.get(sess.account_id))
                for sess in self._sessions.values()
            ]

    async def async_revoke_session(self, session_id: str) -> FamilySessionRecord:
        """Revoke an active Family session by session_id."""
        await self._ensure_loaded()
        async with self._lock:
            sess = self._sessions.pop(session_id, None)
            if sess is None:
                raise SessionNotFoundError(f"Session '{session_id}' not found.")
            self._revoked_profile_grace[sess.token_hash] = (
                sess.account_id,
                time.monotonic() + 60.0,
            )
            await self._async_save_locked()

        self._fire_auth_event(
            "session_revoked",
            sess.account_id,
            session_id=sess.session_id,
        )
        return sess

    def get_live_access_context(
        self,
        account_id: str | None,
        session_id: str | None = None,
    ) -> tuple[bool, bool, tuple[str, ...], bool]:
        """Return live `(is_active, all_rooms, allowed_area_ids, modify_devices)` for an account."""
        if not account_id or not isinstance(account_id, str):
            return False, False, (), False
        acc = self._accounts.get(account_id)
        if acc is None or not acc.enabled:
            return False, False, (), False
        if session_id is not None:
            sess = self._sessions.get(session_id)
            if sess is None or sess.account_id != acc.account_id:
                return False, False, (), False
        perms = acc.permissions
        return (
            True,
            bool(perms.all_rooms),
            tuple(perms.allowed_area_ids or ()),
            bool(perms.modify_devices),
        )

    def find_account_by_tracker_entity(
        self,
        entity_id: str | None,
    ) -> FamilyAccount | None:
        """Return the FamilyAccount bound to `entity_id`, if any."""
        if not entity_id or not isinstance(entity_id, str):
            return None
        normalized = entity_id.strip().lower()
        if not normalized:
            return None
        for acc in self._accounts.values():
            if acc.tracker_entity_id and acc.tracker_entity_id.strip().lower() == normalized:
                return acc
        return None


SoraAuthStoreManager = FamilyAuthStoreManager
