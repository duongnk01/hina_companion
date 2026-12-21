"""Persistent storage and PIN rate limiting for Kiosk 3D."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..auth.models import AuthValidationError, validate_kiosk_pin
from ..auth.store import (
    DuplicateKioskPinError,
    _UNSET,
    _check_pin_conflicts_sync,
    _run_in_executor,
    hash_password,
    verify_password,
)
from ..const import (
    EVENT_KIOSK3D_UPDATED,
    KIOSK3D_STORAGE_KEY,
    KIOSK3D_STORAGE_VERSION,
    KIOSK_PIN_ESCALATED_LOCKOUT_SECONDS,
    KIOSK_PIN_ESCALATION_WINDOW_SECONDS,
    KIOSK_PIN_LOCKOUT_SECONDS,
    KIOSK_PIN_MAX_ATTEMPTS,
    KIOSK_PIN_WINDOW_SECONDS,
)
from .models import (
    Kiosk3dConfig,
    Kiosk3dValidationError,
    clamp_idle_timeout,
    normalize_standby_mode,
    validate_plan_id,
)


class KioskPinRateLimitedError(PermissionError):
    """Raised when too many failed Kiosk PIN attempts occur from a source."""

    def __init__(self, message: str, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


@dataclass(slots=True)
class _PinAttemptState:
    failures: list[float] = field(default_factory=list)
    locked_until: float = 0.0
    last_lockout_at: float = 0.0
    lockout_count: int = 0


class Kiosk3dStoreManager:
    """Manage persistent Kiosk 3D config and brute-force PIN rate limiting."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, KIOSK3D_STORAGE_VERSION, KIOSK3D_STORAGE_KEY
        )
        self._lock = asyncio.Lock()
        self._loaded = False
        self._config = Kiosk3dConfig()
        self._attempts: dict[str, _PinAttemptState] = {}

    @property
    def admin_pin_hash(self) -> str | None:
        """Return the stored admin PIN hash (internal use only)."""
        return self._config.admin_pin_hash

    @property
    def config(self) -> Kiosk3dConfig:
        """Return the currently loaded Kiosk3dConfig."""
        return self._config

    async def async_load(self) -> None:
        """Load Kiosk 3D config from .storage/{DOMAIN}.kiosk3d."""
        async with self._lock:
            if self._loaded:
                return
            raw = await self._store.async_load()
            if isinstance(raw, dict):
                self._config = Kiosk3dConfig.from_dict(raw)
            self._loaded = True

    async def _ensure_loaded(self) -> None:
        if not self._loaded:
            await self.async_load()

    def _fire_event(self, action: str, extra: dict[str, Any] | None = None) -> None:
        bus = getattr(self._hass, "bus", None)
        if bus is None or not hasattr(bus, "async_fire"):
            return
        payload: dict[str, Any] = {"action": action}
        if extra:
            payload.update(extra)
        bus.async_fire(EVENT_KIOSK3D_UPDATED, payload)

    async def async_get_config(self) -> Kiosk3dConfig:
        await self._ensure_loaded()
        async with self._lock:
            return Kiosk3dConfig.from_dict(self._config.to_storage_dict())

    async def async_update_config(
        self,
        *,
        standby_mode: Any = _UNSET,
        standby_area_ids: Any = _UNSET,
        default_plan_id: Any = _UNSET,
        idle_timeout_seconds: Any = _UNSET,
        admin_pin: Any = _UNSET,
        existing_family_pin_hashes: list[str] | None = None,
    ) -> Kiosk3dConfig:
        """Validate, persist, and broadcast updates to Kiosk 3D configuration."""
        await self._ensure_loaded()

        new_admin_pin_hash: Any = _UNSET
        if admin_pin is not _UNSET:
            if admin_pin is None or str(admin_pin).strip() == "":
                new_admin_pin_hash = None
            else:
                valid_pin = validate_kiosk_pin(str(admin_pin))
                if existing_family_pin_hashes:
                    conflict = await _run_in_executor(
                        self._hass,
                        _check_pin_conflicts_sync,
                        valid_pin,
                        existing_family_pin_hashes,
                    )
                    if conflict:
                        raise DuplicateKioskPinError(
                            "Admin Kiosk PIN conflicts with an existing Family account PIN."
                        )
                new_admin_pin_hash = await _run_in_executor(
                    self._hass, hash_password, valid_pin
                )

        async with self._lock:
            cfg = self._config
            if standby_mode is not _UNSET:
                cfg.standby_mode = normalize_standby_mode(standby_mode)
            if standby_area_ids is not _UNSET:
                if not isinstance(standby_area_ids, list):
                    raise Kiosk3dValidationError("standby_area_ids must be a list of strings.")
                cfg.standby_area_ids = list(
                    dict.fromkeys(
                        str(a).strip() for a in standby_area_ids if str(a).strip()
                    )
                )
            if default_plan_id is not _UNSET:
                cfg.default_plan_id = validate_plan_id(default_plan_id)
            if idle_timeout_seconds is not _UNSET:
                cfg.idle_timeout_seconds = clamp_idle_timeout(idle_timeout_seconds)
            if new_admin_pin_hash is not _UNSET:
                cfg.admin_pin_hash = new_admin_pin_hash

            await self._store.async_save(cfg.to_storage_dict())
            snapshot = Kiosk3dConfig.from_dict(cfg.to_storage_dict())

        self._fire_event("config_updated")
        return snapshot

    async def async_verify_admin_pin(self, pin: str) -> bool:
        """Verify a 6-digit PIN against the stored Admin Kiosk PIN off the event loop."""
        await self._ensure_loaded()
        async with self._lock:
            stored_hash = self._config.admin_pin_hash
        if not stored_hash:
            return False
        try:
            valid_pin = validate_kiosk_pin(pin)
        except AuthValidationError:
            return False
        return bool(
            await _run_in_executor(self._hass, verify_password, valid_pin, stored_hash)
        )

    def check_pin_rate_limit(self, source_key: str) -> None:
        """Raise KioskPinRateLimitedError if source_key is currently locked out."""
        now = time.monotonic()
        state = self._attempts.get(source_key)
        if state is None:
            return
        if state.locked_until > now:
            retry_after = int(state.locked_until - now) + 1
            raise KioskPinRateLimitedError(
                f"Too many failed PIN attempts. Try again in {retry_after}s.",
                retry_after_seconds=retry_after,
            )

    def record_pin_failure(self, source_key: str) -> tuple[int, int | None]:
        """Record a failed PIN attempt. Returns (remaining_attempts, lockout_seconds_or_None)."""
        now = time.monotonic()
        state = self._attempts.setdefault(source_key, _PinAttemptState())
        cutoff = now - KIOSK_PIN_WINDOW_SECONDS
        state.failures = [ts for ts in state.failures if ts >= cutoff]
        state.failures.append(now)

        if len(state.failures) >= KIOSK_PIN_MAX_ATTEMPTS:
            if (
                state.last_lockout_at > 0
                and (now - state.last_lockout_at) <= KIOSK_PIN_ESCALATION_WINDOW_SECONDS
            ):
                lockout = KIOSK_PIN_ESCALATED_LOCKOUT_SECONDS
                state.lockout_count += 1
            else:
                lockout = KIOSK_PIN_LOCKOUT_SECONDS
                state.lockout_count = 1
            state.locked_until = now + lockout
            state.last_lockout_at = now
            state.failures.clear()
            return 0, lockout

        remaining = max(0, KIOSK_PIN_MAX_ATTEMPTS - len(state.failures))
        return remaining, None

    def clear_pin_failures(self, source_key: str) -> None:
        """Clear PIN failure history after a successful authentication."""
        self._attempts.pop(source_key, None)
