"""Light platform for Hina Companion virtual IR/RF light remotes."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN, SIGNAL_REMOTE_ADDED
from .remotes.helpers import (
    HinaRemoteEntityMixin,
    async_send_remote_command,
    resolve_primary_platform,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Hina Companion light entities."""
    domain_data = hass.data.get(DOMAIN, {})
    manager = domain_data.get("remotes_manager") if isinstance(domain_data, dict) else None
    if manager is None:
        return

    entities = [
        HinaRemoteLight(hass, record)
        for record in manager.list_remotes()
        if resolve_primary_platform(record) == "light"
    ]
    if entities:
        async_add_entities(entities)

    @callback
    def _on_remote_added(record: dict[str, Any]) -> None:
        if resolve_primary_platform(record) == "light":
            async_add_entities([HinaRemoteLight(hass, record)])

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_REMOTE_ADDED, _on_remote_added)
    )


class HinaRemoteLight(HinaRemoteEntityMixin, LightEntity, RestoreEntity):
    """Virtual IR/RF Light entity backed by Hina Companion remote commands."""

    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF

    def __init__(self, hass: HomeAssistant, record: dict[str, Any]) -> None:
        self._init_remote_entity(hass, record, unique_suffix="light")
        self._attr_is_on = False

    async def async_added_to_hass(self) -> None:
        """Restore previous light on/off state across HA restarts."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None:
            self._attr_is_on = last_state.state == "on"

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn light on."""
        self._attr_is_on = True
        await async_send_remote_command(
            self.hass, self._remote_record, "on", "power", "toggle", "power_toggle"
        )
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn light off."""
        self._attr_is_on = False
        await async_send_remote_command(
            self.hass, self._remote_record, "off", "power", "toggle", "power_toggle"
        )
        self.async_write_ha_state()
