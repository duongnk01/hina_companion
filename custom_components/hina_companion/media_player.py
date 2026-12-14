"""Media player platform for Hina Companion virtual TV/Audio/Projector IR remotes."""

from __future__ import annotations

from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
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
    """Set up Hina Companion media_player entities."""
    domain_data = hass.data.get(DOMAIN, {})
    manager = domain_data.get("remotes_manager") if isinstance(domain_data, dict) else None
    if manager is None:
        return

    entities = [
        HinaRemoteMediaPlayer(hass, record)
        for record in manager.list_remotes()
        if resolve_primary_platform(record) == "media_player"
    ]
    if entities:
        async_add_entities(entities)

    @callback
    def _on_remote_added(record: dict[str, Any]) -> None:
        if resolve_primary_platform(record) == "media_player":
            async_add_entities([HinaRemoteMediaPlayer(hass, record)])

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_REMOTE_ADDED, _on_remote_added)
    )


class HinaRemoteMediaPlayer(HinaRemoteEntityMixin, MediaPlayerEntity, RestoreEntity):
    """Virtual IR Media Player entity backed by Hina Companion remote commands."""

    def __init__(self, hass: HomeAssistant, record: dict[str, Any]) -> None:
        self._init_remote_entity(hass, record, unique_suffix="media_player")
        commands = record.get("commands") or {}

        features = MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF
        if find_command_entry(commands, "vol_up", "volume_up", "vol_down", "volume_down") is not None:
            features |= MediaPlayerEntityFeature.VOLUME_STEP
        if find_command_entry(commands, "mute", "mute_toggle") is not None:
            features |= MediaPlayerEntityFeature.VOLUME_MUTE
        if find_command_entry(commands, "play_pause", "play", "pause") is not None:
            features |= MediaPlayerEntityFeature.PLAY | MediaPlayerEntityFeature.PAUSE
        if find_command_entry(commands, "next", "ch_up") is not None:
            features |= MediaPlayerEntityFeature.NEXT_TRACK
        if find_command_entry(commands, "prev", "previous", "ch_down") is not None:
            features |= MediaPlayerEntityFeature.PREVIOUS_TRACK

        self._attr_supported_features = features
        self._attr_state = MediaPlayerState.OFF
        self._attr_is_volume_muted = False

    async def async_added_to_hass(self) -> None:
        """Restore previous media player state across HA restarts."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        if last_state.state in (MediaPlayerState.ON, MediaPlayerState.PLAYING, MediaPlayerState.PAUSED):
            self._attr_state = last_state.state

    async def async_turn_on(self) -> None:
        """Turn on the media device."""
        self._attr_state = MediaPlayerState.ON
        await async_send_remote_command(
            self.hass, self._remote_record, "on", "power", "power_toggle"
        )
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        """Turn off the media device."""
        self._attr_state = MediaPlayerState.OFF
        await async_send_remote_command(
            self.hass, self._remote_record, "off", "power", "power_toggle"
        )
        self.async_write_ha_state()

    async def async_volume_up(self) -> None:
        """Send volume up command."""
        await async_send_remote_command(
            self.hass, self._remote_record, "vol_up", "volume_up", "vol+"
        )

    async def async_volume_down(self) -> None:
        """Send volume down command."""
        await async_send_remote_command(
            self.hass, self._remote_record, "vol_down", "volume_down", "vol-"
        )

    async def async_mute_volume(self, mute: bool) -> None:
        """Toggle mute command."""
        self._attr_is_volume_muted = mute
        await async_send_remote_command(
            self.hass, self._remote_record, "mute", "mute_toggle"
        )
        self.async_write_ha_state()

    async def async_media_play(self) -> None:
        """Send play command."""
        self._attr_state = MediaPlayerState.PLAYING
        await async_send_remote_command(
            self.hass, self._remote_record, "play", "play_pause"
        )
        self.async_write_ha_state()

    async def async_media_pause(self) -> None:
        """Send pause command."""
        self._attr_state = MediaPlayerState.PAUSED
        await async_send_remote_command(
            self.hass, self._remote_record, "pause", "play_pause"
        )
        self.async_write_ha_state()

    async def async_media_next_track(self) -> None:
        """Send next track / channel up command."""
        await async_send_remote_command(
            self.hass, self._remote_record, "next", "ch_up"
        )

    async def async_media_previous_track(self) -> None:
        """Send previous track / channel down command."""
        await async_send_remote_command(
            self.hass, self._remote_record, "prev", "previous", "ch_down"
        )
