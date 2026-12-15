"""Binary sensor platform for Hina Companion registered mobile devices."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

try:
    from homeassistant.components.binary_sensor import BinarySensorDeviceClass
except ImportError:  # pragma: no cover
    BinarySensorDeviceClass = None  # type: ignore[assignment,misc]

try:
    from homeassistant.const import EntityCategory
except ImportError:  # pragma: no cover
    EntityCategory = None  # type: ignore[assignment,misc]

try:
    from homeassistant.helpers.device_registry import DeviceInfo
except ImportError:  # pragma: no cover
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
    """Set up Hina Companion mobile charging binary_sensor entities."""
    domain_data = hass.data.get(DOMAIN, {})
    manager = (
        domain_data.get("mobile_tracker_manager")
        if isinstance(domain_data, dict)
        else None
    )
    if not isinstance(manager, MobileTrackerStoreManager):
        return

    added_ids: set[str] = set()
    initial_entities: list[HinaMobileChargingBinarySensor] = []
    for dev in manager.list_devices():
        added_ids.add(dev.device_id)
        initial_entities.append(HinaMobileChargingBinarySensor(hass, manager, dev))
    if initial_entities:
        async_add_entities(initial_entities)

    @callback
    def _on_tracker_added(device: MobileTrackerDevice) -> None:
        if device.device_id in added_ids:
            return
        added_ids.add(device.device_id)
        async_add_entities([HinaMobileChargingBinarySensor(hass, manager, device)])

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_MOBILE_TRACKER_ADDED, _on_tracker_added)
    )


class HinaMobileChargingBinarySensor(BinarySensorEntity):
    """Binary sensor indicating whether the registered mobile phone is charging."""

    _attr_has_entity_name = True
    _attr_name = "Battery charging"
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
        self._attr_unique_id = f"{DOMAIN}_mobile_tracker_{device.device_id}_battery_charging"
        if BinarySensorDeviceClass is not None:
            self._attr_device_class = getattr(
                BinarySensorDeviceClass, "BATTERY_CHARGING", "battery_charging"
            )
        if EntityCategory is not None:
            self._attr_entity_category = getattr(EntityCategory, "DIAGNOSTIC", "diagnostic")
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
    def is_on(self) -> bool | None:
        return self._current().is_charging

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
            async_dispatcher_connect(self.hass, SIGNAL_MOBILE_TRACKER_UPDATED, _on_tracker_updated)
        )
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_MOBILE_TRACKER_REMOVED, _on_tracker_removed)
        )
