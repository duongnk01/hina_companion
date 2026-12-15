"""Device tracker platform for Hina Companion registered mobile devices."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

try:
    from homeassistant.components.device_tracker import SourceType, TrackerEntity
except ImportError:  # pragma: no cover - test stub fallback
    from homeassistant.components.device_tracker import TrackerEntity  # type: ignore[no-redef]

    class SourceType:  # type: ignore[no-redef]
        GPS = "gps"

try:
    from homeassistant.helpers.device_registry import DeviceInfo
except ImportError:  # pragma: no cover - stub fallback
    DeviceInfo = dict  # type: ignore[assignment,misc]

from .const import (
    DOMAIN,
    SIGNAL_MOBILE_TRACKER_ADDED,
    SIGNAL_MOBILE_TRACKER_REMOVED,
    SIGNAL_MOBILE_TRACKER_UPDATED,
)
from .mobile_tracker.models import (
    MobileTrackerDevice,
    build_tracker_device_identifier,
)
from .mobile_tracker.store import MobileTrackerStoreManager


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Hina Companion mobile device_tracker entities."""
    domain_data = hass.data.get(DOMAIN, {})
    manager = (
        domain_data.get("mobile_tracker_manager")
        if isinstance(domain_data, dict)
        else None
    )
    if not isinstance(manager, MobileTrackerStoreManager):
        return

    added_ids: set[str] = set()
    initial_entities: list[HinaMobileDeviceTracker] = []
    for dev in manager.list_devices():
        added_ids.add(dev.device_id)
        initial_entities.append(HinaMobileDeviceTracker(hass, manager, dev))
    if initial_entities:
        async_add_entities(initial_entities)

    @callback
    def _on_tracker_added(device: MobileTrackerDevice) -> None:
        if device.device_id in added_ids:
            return
        added_ids.add(device.device_id)
        async_add_entities([HinaMobileDeviceTracker(hass, manager, device)])

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_MOBILE_TRACKER_ADDED, _on_tracker_added)
    )


class HinaMobileDeviceTracker(TrackerEntity):
    """GPS device_tracker entity representing a Sora/Hina mobile phone or tablet."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False

    def __init__(
        self,
        hass: HomeAssistant,
        manager: MobileTrackerStoreManager,
        device: MobileTrackerDevice,
    ) -> None:
        self.hass = hass
        self._manager = manager
        self._device_id = device.device_id
        self._device = device
        self._attr_unique_id = f"{DOMAIN}_mobile_tracker_{device.device_id}_location"
        self._attr_device_info = DeviceInfo(
            identifiers={build_tracker_device_identifier(device.device_id)},
            name=device.device_name,
            manufacturer=device.manufacturer or "Sora Home",
            model=device.model or ("iOS Mobile" if device.platform == "ios" else "Android Mobile"),
            sw_version=device.app_version or None,
        )

    def _current(self) -> MobileTrackerDevice:
        return self._manager.get_device(self._device_id) or self._device

    @property
    def source_type(self) -> Any:
        return SourceType.GPS

    @property
    def latitude(self) -> float | None:
        return self._current().latitude

    @property
    def longitude(self) -> float | None:
        return self._current().longitude

    @property
    def location_accuracy(self) -> int:
        acc = self._current().gps_accuracy
        return int(acc) if acc is not None else 0

    @property
    def battery_level(self) -> int | None:
        return self._current().battery_level

    @property
    def location_name(self) -> str | None:
        return self._current().location_name

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        dev = self._current()
        attrs: dict[str, Any] = {
            "hina_device_id": dev.device_id,
            "platform": dev.platform,
            "app_version": dev.app_version,
            "owner_user_key": dev.owner_user_key,
            "owner_account_id": dev.sora_account_id,
            "owner_name": dev.owner_name,
        }
        if dev.wifi_ssid:
            attrs["essid"] = dev.wifi_ssid
            attrs["wifi_ssid"] = dev.wifi_ssid
        if dev.is_charging is not None:
            attrs["is_charging"] = dev.is_charging
        if dev.speed is not None:
            attrs["speed"] = dev.speed
        if dev.course is not None:
            attrs["course"] = dev.course
        if dev.last_seen_at is not None:
            attrs["last_seen_at"] = dev.last_seen_at
        return attrs

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        @callback
        def _on_tracker_updated(device: MobileTrackerDevice) -> None:
            if device.device_id != self._device_id:
                return
            self._device = device
            self.async_write_ha_state()

        @callback
        def _on_tracker_removed(removed_device_id: str) -> None:
            if removed_device_id == self._device_id:
                self.hass.async_create_task(self.async_remove(force_remove=True))

        self.async_on_remove(
            async_dispatcher_connect(hass=self.hass, signal=SIGNAL_MOBILE_TRACKER_UPDATED, target=_on_tracker_updated)
        )
        self.async_on_remove(
            async_dispatcher_connect(hass=self.hass, signal=SIGNAL_MOBILE_TRACKER_REMOVED, target=_on_tracker_removed)
        )
