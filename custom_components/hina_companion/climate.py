"""Climate platform for Hina Companion virtual IR/RF air conditioner remotes."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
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

_HVAC_MAP: dict[str, Any] = {
    "off": HVACMode.OFF,
    "cool": HVACMode.COOL,
    "heat": HVACMode.HEAT,
    "dry": HVACMode.DRY,
    "fan_only": HVACMode.FAN_ONLY,
    "fan": HVACMode.FAN_ONLY,
    "heat_cool": HVACMode.HEAT_COOL,
    "auto": HVACMode.AUTO,
}


def _format_temp_token(temp: float) -> str:
    return str(int(round(temp))) if abs(temp - round(temp)) < 1e-3 else f"{temp:.1f}"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Hina Companion climate entities from stored remotes and live additions."""
    domain_data = hass.data.get(DOMAIN, {})
    manager = domain_data.get("remotes_manager") if isinstance(domain_data, dict) else None
    if manager is None:
        return

    entities: list[HinaRemoteClimate] = [
        HinaRemoteClimate(hass, record)
        for record in manager.list_remotes()
        if resolve_primary_platform(record) == "climate"
    ]
    if entities:
        async_add_entities(entities)

    @callback
    def _on_remote_added(record: dict[str, Any]) -> None:
        if resolve_primary_platform(record) == "climate":
            async_add_entities([HinaRemoteClimate(hass, record)])

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_REMOTE_ADDED, _on_remote_added)
    )


class HinaRemoteClimate(HinaRemoteEntityMixin, ClimateEntity, RestoreEntity):
    """Virtual IR/RF Climate entity backed by Hina Companion remote commands."""

    _enable_turn_on_off_backwards_compatibility = False
    _attr_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(self, hass: HomeAssistant, record: dict[str, Any]) -> None:
        self._init_remote_entity(hass, record, unique_suffix="climate")
        climate_cfg = record.get("climate") or {}
        commands = record.get("commands") or {}

        self._attr_min_temp = float(climate_cfg.get("min_temp") or 16.0)
        self._attr_max_temp = float(climate_cfg.get("max_temp") or 30.0)
        self._attr_target_temperature_step = float(climate_cfg.get("precision") or 1.0)

        modes: list[Any] = [HVACMode.OFF]
        for raw_mode in climate_cfg.get("operation_modes") or []:
            mapped = _HVAC_MAP.get(str(raw_mode).strip().lower())
            if mapped is not None and mapped not in modes:
                modes.append(mapped)

        if len(modes) == 1:
            for cmd_key in commands:
                prefix = str(cmd_key).split(".", 1)[0].strip().lower()
                mapped = _HVAC_MAP.get(prefix)
                if mapped is not None and mapped not in modes:
                    modes.append(mapped)
        if len(modes) == 1:
            modes.extend([HVACMode.COOL, HVACMode.HEAT])

        self._attr_hvac_modes = modes
        self._last_active_hvac_mode = next(
            (m for m in modes if m != HVACMode.OFF), HVACMode.COOL
        )
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_target_temperature = min(
            max(24.0, self._attr_min_temp), self._attr_max_temp
        )

        fan_modes = [str(f) for f in (climate_cfg.get("fan_modes") or []) if f]
        swing_modes = [str(s) for s in (climate_cfg.get("swing_modes") or []) if s]
        self._attr_fan_modes = fan_modes or None
        self._attr_fan_mode = fan_modes[0] if fan_modes else None
        self._attr_swing_modes = swing_modes or None
        self._attr_swing_mode = swing_modes[0] if swing_modes else None

        features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        if fan_modes:
            features |= ClimateEntityFeature.FAN_MODE
        if swing_modes:
            features |= ClimateEntityFeature.SWING_MODE
        self._attr_supported_features = features

    async def async_added_to_hass(self) -> None:
        """Restore previous HVAC mode and target temperature across HA restarts."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        if last_state.state in self.hvac_modes:
            self._attr_hvac_mode = last_state.state
            if last_state.state != HVACMode.OFF:
                self._last_active_hvac_mode = last_state.state
        attrs = getattr(last_state, "attributes", {}) or {}
        if isinstance(attrs.get(ATTR_TEMPERATURE), (int, float)):
            self._attr_target_temperature = float(attrs[ATTR_TEMPERATURE])
        if attrs.get("fan_mode") and self.fan_modes and attrs["fan_mode"] in self.fan_modes:
            self._attr_fan_mode = attrs["fan_mode"]
        if attrs.get("swing_mode") and self.swing_modes and attrs["swing_mode"] in self.swing_modes:
            self._attr_swing_mode = attrs["swing_mode"]

    def _build_candidate_keys(
        self,
        mode_val: str,
        fan_val: str | None,
        temp_val: float,
    ) -> list[str]:
        temp_str = _format_temp_token(temp_val)
        candidates: list[str] = []
        if fan_val:
            candidates.append(f"{mode_val}.{fan_val}.{temp_str}")
        candidates.append(f"{mode_val}.{temp_str}")
        if self.fan_modes:
            for fallback_fan in self.fan_modes:
                candidates.append(f"{mode_val}.{fallback_fan}.{temp_str}")
        if fan_val:
            candidates.append(f"{mode_val}.{fan_val}.24")
        candidates.extend([mode_val, "power", "on"])
        return candidates

    async def _async_dispatch_current_state(self) -> None:
        mode = self._attr_hvac_mode
        if mode == HVACMode.OFF:
            await async_send_remote_command(
                self.hass, self._remote_record, "off", "power_off", "power"
            )
            return

        candidates = self._build_candidate_keys(
            mode_val=str(mode),
            fan_val=self._attr_fan_mode,
            temp_val=self._attr_target_temperature or 24.0,
        )
        sent = await async_send_remote_command(
            self.hass, self._remote_record, *candidates
        )
        if not sent:
            # Fallback to any command starting with active mode prefix (e.g., cool.auto.24)
            commands = self._remote_record.get("commands") or {}
            prefix = f"{str(mode).lower()}."
            first_match = next(
                (k for k in commands if str(k).lower().startswith(prefix)),
                None,
            )
            if first_match:
                await async_send_remote_command(self.hass, self._remote_record, first_match)

    async def async_set_hvac_mode(self, hvac_mode: Any) -> None:
        """Set new HVAC operation mode and transmit matching IR/RF command."""
        self._attr_hvac_mode = hvac_mode
        if hvac_mode != HVACMode.OFF:
            self._last_active_hvac_mode = hvac_mode
        await self._async_dispatch_current_state()
        self.async_write_ha_state()

    async def async_turn_on(self) -> None:
        """Turn on climate unit using the last active HVAC mode."""
        await self.async_set_hvac_mode(self._last_active_hvac_mode)

    async def async_turn_off(self) -> None:
        """Turn off climate unit."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set target temperature and transmit IR command."""
        if ATTR_TEMPERATURE in kwargs and kwargs[ATTR_TEMPERATURE] is not None:
            self._attr_target_temperature = float(kwargs[ATTR_TEMPERATURE])
        if self._attr_hvac_mode == HVACMode.OFF:
            self._attr_hvac_mode = self._last_active_hvac_mode
        await self._async_dispatch_current_state()
        self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode and transmit IR command."""
        self._attr_fan_mode = fan_mode
        if self._attr_hvac_mode != HVACMode.OFF:
            await self._async_dispatch_current_state()
        self.async_write_ha_state()

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set swing mode and transmit IR command."""
        self._attr_swing_mode = swing_mode
        swing_cmd = find_command_entry(
            self._remote_record.get("commands") or {},
            f"swing.{swing_mode}",
            "swing",
            "oscillate",
        )
        if swing_cmd is not None:
            await async_send_remote_command(
                self.hass,
                self._remote_record,
                f"swing.{swing_mode}",
                "swing",
                "oscillate",
            )
        elif self._attr_hvac_mode != HVACMode.OFF:
            await self._async_dispatch_current_state()
        self.async_write_ha_state()
