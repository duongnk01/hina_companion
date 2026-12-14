"""Cover platform for Hina Companion virtual RF/IR curtain and gate remotes."""

from __future__ import annotations

from typing import Any

from homeassistant.components.cover import CoverEntity, CoverEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN, SIGNAL_REMOTE_ADDED
from .remotes.helpers import (
    HinaRemoteEntityMixin,
    async_send_remote_command,
    find_command_entry,
    resolve_primary_platform,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Hina Companion cover entities."""
    domain_data = hass.data.get(DOMAIN, {})
    manager = domain_data.get("remotes_manager") if isinstance(domain_data, dict) else None
    if manager is None:
        return

    entities = [
        HinaRemoteCover(hass, record)
        for record in manager.list_remotes()
        if resolve_primary_platform(record) == "cover"
    ]
    if entities:
        async_add_entities(entities)

    @callback
    def _on_remote_added(record: dict[str, Any]) -> None:
        if resolve_primary_platform(record) == "cover":
            async_add_entities([HinaRemoteCover(hass, record)])

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_REMOTE_ADDED, _on_remote_added)
    )


class HinaRemoteCover(HinaRemoteEntityMixin, CoverEntity, RestoreEntity):
    """Virtual RF/IR Cover entity backed by Hina Companion remote commands."""

    def __init__(self, hass: HomeAssistant, record: dict[str, Any]) -> None:
        self._init_remote_entity(hass, record, unique_suffix="cover")
        commands = record.get("commands") or {}

        features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
        if find_command_entry(commands, "stop") is not None:
            features |= CoverEntityFeature.STOP

        self._attr_supported_features = features
        self._attr_is_closed = True

    async def async_added_to_hass(self) -> None:
        """Restore previous cover open/closed state across HA restarts."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None:
            self._attr_is_closed = last_state.state == "closed"

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open curtain or gate."""
        self._attr_is_closed = False
        await async_send_remote_command(self.hass, self._remote_record, "open")
        self.async_write_ha_state()

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close curtain or gate."""
        self._attr_is_closed = True
        await async_send_remote_command(self.hass, self._remote_record, "close", "lock")
        self.async_write_ha_state()

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop curtain or gate movement."""
        await async_send_remote_command(self.hass, self._remote_record, "stop")
