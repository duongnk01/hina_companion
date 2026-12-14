"""Fan platform for Hina Companion virtual IR/RF fan remotes."""

from __future__ import annotations

from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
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

_SPEED_CANDIDATES: tuple[str, ...] = (
    "low",
    "speed_low",
    "speed_1",
    "medium",
    "mid",
    "speed_medium",
    "speed_2",
    "high",
    "speed_high",
    "speed_3",
    "speed",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Hina Companion fan entities."""
    domain_data = hass.data.get(DOMAIN, {})
    manager = domain_data.get("remotes_manager") if isinstance(domain_data, dict) else None
    if manager is None:
        return

    entities = [
        HinaRemoteFan(hass, record)
        for record in manager.list_remotes()
        if resolve_primary_platform(record) == "fan"
    ]
    if entities:
        async_add_entities(entities)

    @callback
    def _on_remote_added(record: dict[str, Any]) -> None:
        if resolve_primary_platform(record) == "fan":
            async_add_entities([HinaRemoteFan(hass, record)])

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_REMOTE_ADDED, _on_remote_added)
    )


class HinaRemoteFan(HinaRemoteEntityMixin, FanEntity, RestoreEntity):
    """Virtual IR/RF Fan entity backed by Hina Companion remote commands."""

    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, hass: HomeAssistant, record: dict[str, Any]) -> None:
        self._init_remote_entity(hass, record, unique_suffix="fan")
        commands = record.get("commands") or {}

        self._speed_keys = [
            key
            for key in _SPEED_CANDIDATES
            if find_command_entry(commands, key) is not None
        ]
        # Avoid duplicate mid/medium if only one exists; deduplicate case-insensitively
        seen_lower: set[str] = set()
        unique_speeds: list[str] = []
        for k in self._speed_keys:
            kl = k.lower()
            if kl not in seen_lower:
                seen_lower.add(kl)
                unique_speeds.append(k)
        self._speed_keys = unique_speeds

        self._has_oscillate = (
            find_command_entry(commands, "swing", "oscillate", "oscillation") is not None
        )

        features = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
        if self._speed_keys:
            features |= FanEntityFeature.SET_SPEED
            self._attr_speed_count = len(self._speed_keys)
        if self._has_oscillate:
            features |= FanEntityFeature.OSCILLATE

        self._attr_supported_features = features
        self._attr_is_on = False
        self._attr_percentage = 0
        self._attr_oscillating = False

    async def async_added_to_hass(self) -> None:
        """Restore previous fan power & speed state across HA restarts."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        self._attr_is_on = last_state.state == "on"
        attrs = getattr(last_state, "attributes", {}) or {}
        if isinstance(attrs.get("percentage"), int):
            self._attr_percentage = attrs["percentage"]
        if isinstance(attrs.get("oscillating"), bool):
            self._attr_oscillating = attrs["oscillating"]

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn on the fan and optionally set speed percentage."""
        self._attr_is_on = True
        if percentage is not None:
            await self.async_set_percentage(percentage)
            return
        if self._attr_percentage == 0:
            self._attr_percentage = 100
        await async_send_remote_command(
            self.hass, self._remote_record, "on", "power", "power_toggle"
        )
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the fan."""
        self._attr_is_on = False
        self._attr_percentage = 0
        await async_send_remote_command(
            self.hass, self._remote_record, "fan_off", "off", "power", "power_toggle"
        )
        self.async_write_ha_state()

    async def async_set_percentage(self, percentage: int) -> None:
        """Set fan speed percentage using ordered learned/catalog speed keys."""
        if percentage <= 0:
            await self.async_turn_off()
            return
        self._attr_is_on = True
        self._attr_percentage = min(100, max(1, percentage))
        if self._speed_keys:
            idx = min(
                len(self._speed_keys) - 1,
                int((self._attr_percentage - 1) * len(self._speed_keys) / 100),
            )
            await async_send_remote_command(
                self.hass, self._remote_record, self._speed_keys[idx]
            )
        else:
            await async_send_remote_command(
                self.hass, self._remote_record, "speed", "on", "power"
            )
        self.async_write_ha_state()

    async def async_oscillate(self, oscillating: bool) -> None:
        """Toggle fan oscillation."""
        self._attr_oscillating = oscillating
        await async_send_remote_command(
            self.hass, self._remote_record, "swing", "oscillate", "oscillation"
        )
        self.async_write_ha_state()
