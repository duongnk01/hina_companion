"""Persistent store and HA registry manager for Hina Companion virtual IR/RF remotes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
import uuid

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from ..const import (
    DOMAIN,
    REMOTE_ID_PATTERN,
    REMOTES_SCHEMA_VERSION,
    REMOTES_STORAGE_KEY,
    SIGNAL_REMOTE_ADDED,
    SIGNAL_REMOTE_REMOVED,
    STORAGE_VERSION,
)
from .helpers import build_remote_model_label, resolve_parent_via_device


class RemoteValidationError(ValueError):
    """Raised when a remote create/delete request fails validation."""


def _normalize_commands(raw_commands: Any) -> dict[str, dict[str, Any]]:
    """Normalize command dictionary values to {command, device?} dicts."""
    if not isinstance(raw_commands, dict) or not raw_commands:
        raise RemoteValidationError("commands must be a non-empty object.")

    normalized: dict[str, dict[str, Any]] = {}
    for raw_key, raw_val in raw_commands.items():
        key = str(raw_key).strip()
        if not key:
            continue
        if isinstance(raw_val, str):
            cmd = raw_val.strip()
            if cmd:
                normalized[key] = {"command": cmd}
        elif isinstance(raw_val, dict):
            cmd = str(raw_val.get("command") or "").strip()
            if not cmd:
                continue
            entry: dict[str, Any] = {"command": cmd}
            dev = raw_val.get("device")
            if isinstance(dev, str) and dev.strip():
                entry["device"] = dev.strip()
            normalized[key] = entry

    if not normalized:
        raise RemoteValidationError("commands contained no valid command entries.")
    return normalized


def _normalize_climate(raw_climate: Any) -> dict[str, Any] | None:
    """Normalize optional climate capabilities metadata."""
    if not isinstance(raw_climate, dict):
        return None

    def _float_or_none(value: Any) -> float | None:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        return None

    def _str_list(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(v).strip() for v in value if isinstance(v, str) and v.strip()]

    return {
        "min_temp": _float_or_none(raw_climate.get("min_temp", raw_climate.get("minTemp"))),
        "max_temp": _float_or_none(raw_climate.get("max_temp", raw_climate.get("maxTemp"))),
        "precision": _float_or_none(raw_climate.get("precision")),
        "operation_modes": _str_list(
            raw_climate.get("operation_modes", raw_climate.get("operationModes"))
        ),
        "fan_modes": _str_list(raw_climate.get("fan_modes", raw_climate.get("fanModes"))),
        "swing_modes": _str_list(raw_climate.get("swing_modes", raw_climate.get("swingModes"))),
    }


def _normalize_buttons(raw_buttons: Any) -> list[dict[str, str]]:
    """Normalize optional button metadata entries."""
    if not isinstance(raw_buttons, list):
        return []
    buttons: list[dict[str, str]] = []
    for item in raw_buttons:
        if not isinstance(item, dict):
            continue
        btn_id = str(item.get("id") or "").strip()
        label = str(item.get("label") or btn_id).strip()
        if not btn_id or not label:
            continue
        icon_key = str(item.get("icon_key", item.get("iconKey")) or "power").strip() or "power"
        buttons.append({"id": btn_id, "label": label, "icon_key": icon_key})
    return buttons


class RemoteStoreManager:
    """Manages persistent virtual IR/RF remote definitions and HA registry lifecycle."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._store: Store = Store(hass, STORAGE_VERSION, REMOTES_STORAGE_KEY)
        self._lock = asyncio.Lock()
        self._remotes: list[dict[str, Any]] = []

    async def async_load(self) -> list[dict[str, Any]]:
        """Load stored remote records from Home Assistant .storage."""
        async with self._lock:
            raw = await self._store.async_load()
            if isinstance(raw, dict) and isinstance(raw.get("remotes"), list):
                self._remotes = [
                    dict(item)
                    for item in raw["remotes"]
                    if isinstance(item, dict) and item.get("remote_id")
                ]
            else:
                self._remotes = []
            return list(self._remotes)

    def list_remotes(self) -> list[dict[str, Any]]:
        """Return currently loaded remote definitions."""
        return [dict(item) for item in self._remotes]

    def get_remote(self, remote_id: str) -> dict[str, Any] | None:
        """Return a remote record by remote_id if present."""
        for item in self._remotes:
            if item.get("remote_id") == remote_id:
                return dict(item)
        return None

    async def _async_save_locked(self) -> None:
        await self._store.async_save(
            {
                "schema_version": REMOTES_SCHEMA_VERSION,
                "remotes": self._remotes,
            }
        )

    def _register_device_in_registry(self, record: dict[str, Any]) -> str | None:
        """Ensure HA Device Registry entry exists with via_device & optional area_id."""
        try:
            dev_reg = dr.async_get(self._hass)
            via_device = resolve_parent_via_device(
                self._hass, record.get("blaster_device_id")
            )
            kwargs: dict[str, Any] = {
                "config_entry_id": self._entry.entry_id,
                "identifiers": {(DOMAIN, record["remote_id"])},
                "name": record["name"],
                "manufacturer": record.get("brand") or "Hina Companion",
                "model": build_remote_model_label(record),
            }
            if via_device is not None:
                kwargs["via_device"] = via_device
            device_entry = dev_reg.async_get_or_create(**kwargs)
            area_id = record.get("area_id")
            if area_id and getattr(device_entry, "area_id", None) != area_id:
                try:
                    dev_reg.async_update_device(device_entry.id, area_id=area_id)
                except Exception:
                    pass
            return getattr(device_entry, "id", None)
        except Exception:
            return None

    def _collect_entity_ids(self, ha_device_id: str | None) -> list[str]:
        if not ha_device_id:
            return []
        try:
            ent_reg = er.async_get(self._hass)
            entries = er.async_entries_for_device(
                ent_reg, ha_device_id, include_disabled_entities=True
            )
            return [entry.entity_id for entry in entries if getattr(entry, "entity_id", None)]
        except Exception:
            return []

    def to_summary(
        self,
        record: dict[str, Any],
        ha_device_id: str | None = None,
    ) -> dict[str, Any]:
        """Build lightweight response summary expected by Hina Companion clients."""
        resolved_device_id = ha_device_id
        if resolved_device_id is None:
            try:
                dev_reg = dr.async_get(self._hass)
                device_entry = dev_reg.async_get_device(
                    identifiers={(DOMAIN, str(record["remote_id"]))}
                )
                resolved_device_id = getattr(device_entry, "id", None) if device_entry else None
            except Exception:
                resolved_device_id = None

        return {
            "remote_id": record["remote_id"],
            "ha_device_id": resolved_device_id,
            "entity_ids": self._collect_entity_ids(resolved_device_id),
            "name": record["name"],
            "category": record["category"],
            "signal_type": record["signal_type"],
            "area_id": record.get("area_id"),
            "blaster_device_id": record.get("blaster_device_id"),
            "blaster_remote_entity_id": record.get("blaster_remote_entity_id"),
            "created_at": record.get("created_at"),
        }

    async def async_create_remote(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate, persist, register device/entities, and return created remote summary."""
        name = str(payload.get("name") or "").strip()
        if not name:
            raise RemoteValidationError("name must not be empty.")

        category = str(payload.get("category") or "other").strip().lower() or "other"
        signal_type = str(payload.get("signal_type") or "ir").strip().lower()
        if signal_type not in ("ir", "rf"):
            raise RemoteValidationError("signal_type must be 'ir' or 'rf'.")

        blaster_remote_entity_id = str(
            payload.get("blaster_remote_entity_id") or ""
        ).strip()
        if not blaster_remote_entity_id:
            raise RemoteValidationError("blaster_remote_entity_id is required.")

        commands = _normalize_commands(payload.get("commands"))
        buttons = _normalize_buttons(payload.get("buttons"))
        climate = _normalize_climate(payload.get("climate"))

        source = str(payload.get("source") or "custom_learn").strip().lower()
        blaster_device_id = (
            str(payload["blaster_device_id"]).strip()
            if isinstance(payload.get("blaster_device_id"), str)
            and payload["blaster_device_id"].strip()
            else None
        )
        blaster_integration = (
            str(payload["blaster_integration"]).strip().lower()
            if isinstance(payload.get("blaster_integration"), str)
            and payload["blaster_integration"].strip()
            else None
        )
        area_id = (
            str(payload["area_id"]).strip()
            if isinstance(payload.get("area_id"), str) and payload["area_id"].strip()
            else None
        )
        brand_id = (
            str(payload["brand_id"]).strip()
            if isinstance(payload.get("brand_id"), str) and payload["brand_id"].strip()
            else None
        )
        brand = (
            str(payload["brand"]).strip()
            if isinstance(payload.get("brand"), str) and payload["brand"].strip()
            else None
        )
        profile_id = (
            str(payload["profile_id"]).strip()
            if isinstance(payload.get("profile_id"), str) and payload["profile_id"].strip()
            else None
        )

        safe_cat = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in category).strip("_") or "other"
        remote_id = f"{signal_type}_{safe_cat}_{uuid.uuid4().hex[:8]}"
        created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        record: dict[str, Any] = {
            "schema_version": REMOTES_SCHEMA_VERSION,
            "remote_id": remote_id,
            "name": name,
            "category": category,
            "signal_type": signal_type,
            "source": source,
            "blaster_device_id": blaster_device_id,
            "blaster_remote_entity_id": blaster_remote_entity_id,
            "blaster_integration": blaster_integration,
            "area_id": area_id,
            "brand_id": brand_id,
            "brand": brand,
            "profile_id": profile_id,
            "climate": climate,
            "buttons": buttons,
            "commands": commands,
            "created_at": created_at,
        }

        async with self._lock:
            self._remotes.append(record)
            await self._async_save_locked()

        ha_device_id = self._register_device_in_registry(record)
        async_dispatcher_send(self._hass, SIGNAL_REMOTE_ADDED, dict(record))
        await asyncio.sleep(0)
        return self.to_summary(record, ha_device_id=ha_device_id)

    async def async_delete_remote(self, remote_id: str) -> bool:
        """Delete a stored virtual remote and clean up its HA entities & device."""
        clean_id = remote_id.strip() if isinstance(remote_id, str) else ""
        if not REMOTE_ID_PATTERN.fullmatch(clean_id):
            raise RemoteValidationError("Invalid remote_id format.")

        async with self._lock:
            before_count = len(self._remotes)
            self._remotes = [
                item for item in self._remotes if item.get("remote_id") != clean_id
            ]
            if len(self._remotes) == before_count:
                return False
            await self._async_save_locked()

        async_dispatcher_send(self._hass, SIGNAL_REMOTE_REMOVED, clean_id)
        try:
            dev_reg = dr.async_get(self._hass)
            device_entry = dev_reg.async_get_device(identifiers={(DOMAIN, clean_id)})
            if device_entry is not None:
                try:
                    ent_reg = er.async_get(self._hass)
                    for ent in list(er.async_entries_for_device(ent_reg, device_entry.id, True)):
                        ent_reg.async_remove(ent.entity_id)
                except Exception:
                    pass
                dev_reg.async_remove_device(device_entry.id)
        except Exception:
            pass
        return True

    async def async_remove_by_device_id(self, ha_device_id: str) -> bool:
        """Remove the stored remote matching a deleted HA DeviceEntry, if any."""
        try:
            dev_reg = dr.async_get(self._hass)
            device_entry = dev_reg.async_get(ha_device_id)
        except Exception:
            device_entry = None

        if device_entry is None:
            return False

        matching_remote_id: str | None = None
        for domain, ident in getattr(device_entry, "identifiers", set()):
            if domain == DOMAIN and isinstance(ident, str):
                matching_remote_id = ident
                break

        if not matching_remote_id:
            return False

        async with self._lock:
            before = len(self._remotes)
            self._remotes = [
                item for item in self._remotes if item.get("remote_id") != matching_remote_id
            ]
            if len(self._remotes) == before:
                return False
            await self._async_save_locked()

        async_dispatcher_send(self._hass, SIGNAL_REMOTE_REMOVED, matching_remote_id)
        return True
