"""Persistent storage and HA registry lifecycle manager for mobile trackers."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from ..const import (
    DOMAIN,
    MOBILE_TRACKER_STORAGE_KEY,
    MOBILE_TRACKER_STORAGE_VERSION,
    SIGNAL_MOBILE_TRACKER_ADDED,
    SIGNAL_MOBILE_TRACKER_REMOVED,
    SIGNAL_MOBILE_TRACKER_UPDATED,
)
from .models import (
    MobileTrackerDevice,
    MobileTrackerValidationError,
    build_tracker_device_identifier,
    parse_tracker_device_id_from_identifier,
    sanitize_location_name,
    sanitize_optional_text,
    validate_battery_level,
    validate_gps_accuracy,
    validate_latitude,
    validate_longitude,
    validate_non_negative_float,
    validate_tracker_device_id,
)


def _now_ms() -> int:
    return int(time.time() * 1000)


class MobileTrackerStoreManager:
    """Stores client mobile tracker devices and synchronizes HA Device/Entity entries."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._store: Store[dict[str, Any]] = Store(
            hass,
            MOBILE_TRACKER_STORAGE_VERSION,
            MOBILE_TRACKER_STORAGE_KEY,
        )
        self._lock = asyncio.Lock()
        self._devices: dict[str, MobileTrackerDevice] = {}

    async def async_load(self) -> None:
        """Load persisted mobile trackers and ensure their HA device entries exist."""
        async with self._lock:
            raw = await self._store.async_load()
            loaded: dict[str, MobileTrackerDevice] = {}
            if isinstance(raw, dict):
                items = raw.get("devices")
                if isinstance(items, dict):
                    for dev_id, entry_dict in items.items():
                        if isinstance(entry_dict, dict):
                            try:
                                dev = MobileTrackerDevice.from_dict(entry_dict)
                                loaded[dev.device_id] = dev
                            except Exception:
                                continue
                        elif isinstance(dev_id, str):
                            continue
            self._devices = loaded
            devices_snapshot = list(self._devices.values())

        for dev in devices_snapshot:
            self._register_device_in_registry(dev)

    async def _async_save_locked(self) -> None:
        await self._store.async_save(
            {
                "devices": {
                    dev_id: dev.to_storage_dict()
                    for dev_id, dev in self._devices.items()
                }
            }
        )

    def _register_device_in_registry(self, dev: MobileTrackerDevice) -> str | None:
        try:
            dev_reg = dr.async_get(self._hass)
            device_entry = dev_reg.async_get_or_create(
                config_entry_id=self._entry.entry_id,
                identifiers={build_tracker_device_identifier(dev.device_id)},
                name=dev.device_name,
                manufacturer=dev.manufacturer or "Sora Home",
                model=dev.model or ("iOS Mobile" if dev.platform == "ios" else "Android Mobile"),
                sw_version=dev.app_version or None,
            )
            return getattr(device_entry, "id", None)
        except Exception:
            return None

    def _resolve_ha_device_id(self, device_id: str) -> str | None:
        try:
            dev_reg = dr.async_get(self._hass)
            entry = dev_reg.async_get_device(
                identifiers={build_tracker_device_identifier(device_id)}
            )
            return getattr(entry, "id", None) if entry is not None else None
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
            return [e.entity_id for e in entries if getattr(e, "entity_id", None)]
        except Exception:
            return []

    def _cleanup_ha_registry(self, device_id: str) -> None:
        try:
            dev_reg = dr.async_get(self._hass)
            device_entry = dev_reg.async_get_device(
                identifiers={build_tracker_device_identifier(device_id)}
            )
            if device_entry is not None:
                try:
                    ent_reg = er.async_get(self._hass)
                    for ent in list(
                        er.async_entries_for_device(ent_reg, device_entry.id, True)
                    ):
                        ent_reg.async_remove(ent.entity_id)
                except Exception:
                    pass
                dev_reg.async_remove_device(device_entry.id)
        except Exception:
            pass

    def get_device(self, device_id: str) -> MobileTrackerDevice | None:
        clean = device_id.strip() if isinstance(device_id, str) else ""
        if not clean:
            return None
        return self._devices.get(clean)

    def list_devices(self, *, sora_account_id: str | None = None) -> list[MobileTrackerDevice]:
        if sora_account_id is not None:
            return [
                dev for dev in self._devices.values() if dev.sora_account_id == sora_account_id
            ]
        return list(self._devices.values())

    def to_summary(
        self,
        dev: MobileTrackerDevice,
        ha_device_id: str | None = None,
    ) -> dict[str, Any]:
        resolved_device_id = ha_device_id or self._resolve_ha_device_id(dev.device_id)
        entity_ids = self._collect_entity_ids(resolved_device_id)
        return dev.to_public_dict(
            ha_device_id=resolved_device_id,
            entity_ids=entity_ids,
        )

    async def async_register_or_update(
        self,
        *,
        device_id: str,
        device_name: str | None = None,
        manufacturer: str | None = None,
        model: str | None = None,
        platform: str = "android",
        app_version: str = "",
        ha_user_id: str | None = None,
        sora_account_id: str | None = None,
        sora_session_id: str | None = None,
        owner_name: str | None = None,
        latitude: Any = None,
        longitude: Any = None,
        gps_accuracy: Any = None,
        battery_level: Any = None,
        is_charging: Any = None,
        wifi_ssid: Any = None,
        location_name: Any = None,
        speed: Any = None,
        course: Any = None,
        altitude: Any = None,
    ) -> dict[str, Any]:
        """Register a mobile tracker device or update its metadata & telemetry."""
        clean_id = validate_tracker_device_id(device_id)
        lat = validate_latitude(latitude)
        lon = validate_longitude(longitude)
        if (lat is None) != (lon is None):
            raise MobileTrackerValidationError(
                "latitude and longitude must both be provided together."
            )
        acc = validate_gps_accuracy(gps_accuracy)
        batt = validate_battery_level(battery_level)
        spd = validate_non_negative_float(speed, "speed")
        crs = validate_non_negative_float(course, "course")
        alt = (
            float(altitude)
            if altitude is not None and not isinstance(altitude, bool) and isinstance(altitude, (int, float))
            else None
        )
        charging_val = bool(is_charging) if isinstance(is_charging, bool) else None
        ssid_val = sanitize_optional_text(wifi_ssid)
        loc_name_val = sanitize_location_name(location_name)
        clean_platform = (platform or "android").strip().lower() or "android"
        default_name = (
            "iOS Device" if clean_platform in {"ios", "apple", "ipados"} else "Android Device"
        )
        now = _now_ms()

        async with self._lock:
            existing = self._devices.get(clean_id)
            is_new = existing is None
            resolved_name = (
                sanitize_optional_text(device_name)
                or (existing.device_name if existing else None)
                or default_name
            )
            resolved_manuf = sanitize_optional_text(manufacturer) or (
                existing.manufacturer if existing else None
            )
            resolved_model = sanitize_optional_text(model) or (
                existing.model if existing else None
            )
            resolved_app_version = (app_version or "").strip() or (
                existing.app_version if existing else ""
            )
            resolved_lat = lat if lat is not None else (existing.latitude if existing else None)
            resolved_lon = lon if lon is not None else (existing.longitude if existing else None)
            resolved_acc = acc if acc is not None else (existing.gps_accuracy if existing else None)
            resolved_batt = batt if batt is not None else (existing.battery_level if existing else None)
            resolved_charging = (
                charging_val
                if charging_val is not None
                else (existing.is_charging if existing else None)
            )
            resolved_ssid = ssid_val if wifi_ssid is not None else (existing.wifi_ssid if existing else None)
            resolved_location_name = (
                loc_name_val
                if location_name is not None
                else (existing.location_name if existing else None)
            )
            resolved_speed = spd if spd is not None else (existing.speed if existing else None)
            resolved_course = crs if crs is not None else (existing.course if existing else None)
            resolved_alt = alt if alt is not None else (existing.altitude if existing else None)

            dev = MobileTrackerDevice(
                device_id=clean_id,
                device_name=resolved_name,
                manufacturer=resolved_manuf,
                model=resolved_model,
                platform=clean_platform,
                app_version=resolved_app_version,
                ha_user_id=ha_user_id,
                sora_account_id=sora_account_id,
                sora_session_id=sora_session_id if sora_account_id is not None else None,
                owner_name=sanitize_optional_text(owner_name) or (existing.owner_name if existing else None),
                latitude=resolved_lat,
                longitude=resolved_lon,
                gps_accuracy=resolved_acc,
                battery_level=resolved_batt,
                is_charging=resolved_charging,
                wifi_ssid=resolved_ssid,
                location_name=resolved_location_name,
                speed=resolved_speed,
                course=resolved_course,
                altitude=resolved_alt,
                registered_at=existing.registered_at if existing else now,
                updated_at=now,
                last_seen_at=now,
            )
            self._devices[clean_id] = dev
            await self._async_save_locked()

        ha_device_id = self._register_device_in_registry(dev)
        signal = SIGNAL_MOBILE_TRACKER_ADDED if is_new else SIGNAL_MOBILE_TRACKER_UPDATED
        async_dispatcher_send(self._hass, signal, dev)
        await asyncio.sleep(0)
        return self.to_summary(dev, ha_device_id=ha_device_id)

    async def async_update_location(
        self,
        *,
        device_id: str,
        latitude: Any = None,
        longitude: Any = None,
        gps_accuracy: Any = None,
        battery_level: Any = None,
        is_charging: Any = None,
        wifi_ssid: Any = None,
        location_name: Any = None,
        speed: Any = None,
        course: Any = None,
        altitude: Any = None,
        device_name: str | None = None,
        app_version: str | None = None,
    ) -> dict[str, Any]:
        """Update live telemetry on an existing mobile tracker device."""
        clean_id = validate_tracker_device_id(device_id)
        lat = validate_latitude(latitude)
        lon = validate_longitude(longitude)
        if (lat is None) != (lon is None):
            raise MobileTrackerValidationError(
                "latitude and longitude must both be provided together."
            )
        acc = validate_gps_accuracy(gps_accuracy)
        batt = validate_battery_level(battery_level)
        spd = validate_non_negative_float(speed, "speed")
        crs = validate_non_negative_float(course, "course")
        alt = (
            float(altitude)
            if altitude is not None and not isinstance(altitude, bool) and isinstance(altitude, (int, float))
            else None
        )
        charging_val = bool(is_charging) if isinstance(is_charging, bool) else None
        ssid_provided = wifi_ssid is not None
        ssid_val = sanitize_optional_text(wifi_ssid)
        location_name_provided = location_name is not None
        loc_name_val = sanitize_location_name(location_name)
        now = _now_ms()

        async with self._lock:
            dev = self._devices.get(clean_id)
            if dev is None:
                raise MobileTrackerValidationError(
                    f"Mobile tracker '{clean_id}' is not registered."
                )

            clean_name = sanitize_optional_text(device_name)
            if clean_name is not None:
                dev.device_name = clean_name
            if isinstance(app_version, str) and app_version.strip():
                dev.app_version = app_version.strip()
            if lat is not None and lon is not None:
                dev.latitude = lat
                dev.longitude = lon
            if acc is not None:
                dev.gps_accuracy = acc
            if batt is not None:
                dev.battery_level = batt
            if charging_val is not None:
                dev.is_charging = charging_val
            if ssid_provided:
                dev.wifi_ssid = ssid_val
            if location_name_provided:
                dev.location_name = loc_name_val
            if spd is not None:
                dev.speed = spd
            if crs is not None:
                dev.course = crs
            if alt is not None:
                dev.altitude = alt
            dev.updated_at = now
            dev.last_seen_at = now
            await self._async_save_locked()

        ha_device_id = self._register_device_in_registry(dev)
        async_dispatcher_send(self._hass, SIGNAL_MOBILE_TRACKER_UPDATED, dev)
        await asyncio.sleep(0)
        return self.to_summary(dev, ha_device_id=ha_device_id)

    async def async_unregister_device(self, device_id: str) -> bool:
        """Remove a registered mobile tracker device and clean up HA entities/device."""
        clean_id = validate_tracker_device_id(device_id)
        async with self._lock:
            removed = self._devices.pop(clean_id, None) is not None
            if removed:
                await self._async_save_locked()
        if not removed:
            return False

        async_dispatcher_send(self._hass, SIGNAL_MOBILE_TRACKER_REMOVED, clean_id)
        self._cleanup_ha_registry(clean_id)
        await asyncio.sleep(0)
        return True

    async def async_unregister_by_account(self, account_id: str) -> list[str]:
        """Remove all mobile trackers owned by a deleted Family account."""
        clean_account = account_id.strip() if isinstance(account_id, str) else ""
        if not clean_account:
            return []
        async with self._lock:
            to_remove = [
                dev_id
                for dev_id, dev in self._devices.items()
                if dev.sora_account_id == clean_account
            ]
            for dev_id in to_remove:
                self._devices.pop(dev_id, None)
            if to_remove:
                await self._async_save_locked()

        for dev_id in to_remove:
            async_dispatcher_send(self._hass, SIGNAL_MOBILE_TRACKER_REMOVED, dev_id)
            self._cleanup_ha_registry(dev_id)
        if to_remove:
            await asyncio.sleep(0)
        return to_remove

    async def async_unregister_by_session(self, session_id: str) -> list[str]:
        """Remove mobile trackers tied to a revoked Family session."""
        clean_session = session_id.strip() if isinstance(session_id, str) else ""
        if not clean_session:
            return []
        async with self._lock:
            to_remove = [
                dev_id
                for dev_id, dev in self._devices.items()
                if dev.sora_session_id == clean_session
            ]
            for dev_id in to_remove:
                self._devices.pop(dev_id, None)
            if to_remove:
                await self._async_save_locked()

        for dev_id in to_remove:
            async_dispatcher_send(self._hass, SIGNAL_MOBILE_TRACKER_REMOVED, dev_id)
            self._cleanup_ha_registry(dev_id)
        if to_remove:
            await asyncio.sleep(0)
        return to_remove

    async def async_remove_by_device_id(self, ha_device_id: str) -> bool:
        """Remove stored mobile tracker matching a deleted HA DeviceEntry, if any."""
        try:
            dev_reg = dr.async_get(self._hass)
            device_entry = dev_reg.async_get(ha_device_id)
        except Exception:
            device_entry = None

        if device_entry is None:
            return False

        matching_device_id: str | None = None
        for dom, ident in getattr(device_entry, "identifiers", set()):
            if dom == DOMAIN:
                parsed = parse_tracker_device_id_from_identifier(ident)
                if parsed:
                    matching_device_id = parsed
                    break

        if not matching_device_id:
            return False

        async with self._lock:
            removed = self._devices.pop(matching_device_id, None) is not None
            if removed:
                await self._async_save_locked()
        if not removed:
            return False

        async_dispatcher_send(self._hass, SIGNAL_MOBILE_TRACKER_REMOVED, matching_device_id)
        return True
