"""Shared helpers and entity mixin for Hina Companion virtual IR/RF remotes."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from ..const import DOMAIN, SIGNAL_REMOTE_REMOVED

try:
    from homeassistant.helpers.device_registry import DeviceInfo
except ImportError:  # pragma: no cover - stub fallback
    DeviceInfo = dict  # type: ignore[assignment,misc]

_PRIMARY_CATEGORIES_TO_PLATFORM: dict[str, str] = {
    "climate": "climate",
    "fan": "fan",
    "light": "light",
    "tv": "media_player",
    "audio": "media_player",
    "media": "media_player",
    "projector": "media_player",
    "media_player": "media_player",
    "cover": "cover",
}

_PRIMARY_COVERED_BUTTON_IDS: dict[str, set[str]] = {
    "climate": {"off", "power", "power_toggle", "on", "cool", "heat", "dry", "fan_only", "auto"},
    "fan": {"power", "on", "off", "power_toggle", "speed", "low", "medium", "mid", "high", "fan_off", "swing", "oscillate"},
    "light": {"on", "off", "power", "toggle", "power_toggle"},
    "media_player": {"power", "on", "off", "power_toggle", "vol_up", "volume_up", "vol_down", "volume_down", "mute", "play_pause", "play", "pause", "next", "prev", "previous"},
    "cover": {"open", "close", "stop"},
}


def find_command_entry(commands: dict[str, Any], *candidates: str) -> Any | None:
    """Find a command payload in commands dict using case-insensitive candidate keys."""
    if not isinstance(commands, dict) or not commands:
        return None

    for candidate in candidates:
        if not candidate:
            continue
        if candidate in commands:
            return commands[candidate]

    lower_map = {str(k).lower(): v for k, v in commands.items()}
    for candidate in candidates:
        if not candidate:
            continue
        val = lower_map.get(candidate.lower())
        if val is not None:
            return val
    return None


def resolve_primary_platform(record: dict[str, Any]) -> str:
    """Determine which HA entity platform represents this remote's main control."""
    category = str(record.get("category") or "other").strip().lower()
    mapped = _PRIMARY_CATEGORIES_TO_PLATFORM.get(category)
    if mapped is not None:
        return mapped

    commands = record.get("commands") or {}
    if isinstance(commands, dict):
        has_open = find_command_entry(commands, "open") is not None
        has_close = find_command_entry(commands, "close") is not None
        if has_open and has_close:
            return "cover"

    return "button"


def resolve_button_specs(
    record: dict[str, Any],
    primary_platform: str | None = None,
) -> list[dict[str, str]]:
    """Return button entity specs for standalone button remotes or unmapped extra buttons."""
    platform = primary_platform or resolve_primary_platform(record)
    commands = record.get("commands") if isinstance(record.get("commands"), dict) else {}
    raw_buttons = record.get("buttons") if isinstance(record.get("buttons"), list) else []

    specs: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    covered = _PRIMARY_COVERED_BUTTON_IDS.get(platform, set())

    for btn in raw_buttons:
        if not isinstance(btn, dict):
            continue
        btn_id = str(btn.get("id") or "").strip()
        if not btn_id:
            continue
        lower_id = btn_id.lower()
        if lower_id in seen_ids:
            continue
        if find_command_entry(commands, btn_id) is None:
            continue
        if platform != "button" and lower_id in covered:
            continue
        seen_ids.add(lower_id)
        label = str(btn.get("label") or btn_id).strip() or btn_id
        icon_key = str(btn.get("icon_key") or "power").strip() or "power"
        specs.append({"id": btn_id, "label": label, "icon_key": icon_key})

    if platform == "button" and not specs and commands:
        for idx, cmd_key in enumerate(commands.keys()):
            if idx >= 32:
                break
            clean_key = str(cmd_key).strip()
            if not clean_key or clean_key.lower() in seen_ids:
                continue
            seen_ids.add(clean_key.lower())
            specs.append(
                {
                    "id": clean_key,
                    "label": clean_key.replace(".", " ").replace("_", " ").title(),
                    "icon_key": "power",
                }
            )

    return specs


def resolve_parent_via_device(
    hass: HomeAssistant,
    blaster_device_id: str | None,
) -> tuple[str, str] | None:
    """Resolve an identifier tuple on the parent IR blaster device for DeviceInfo.via_device."""
    if not blaster_device_id:
        return None
    try:
        dev_reg = dr.async_get(hass)
        parent = dev_reg.async_get(blaster_device_id)
    except Exception:
        return None
    if parent is None:
        return None
    identifiers = getattr(parent, "identifiers", None)
    if not identifiers:
        return None
    return next(iter(identifiers), None)


def build_remote_model_label(record: dict[str, Any]) -> str:
    """Build a descriptive model string containing explicit IR/RF signal token."""
    signal_label = str(record.get("signal_type") or "ir").strip().upper()
    if signal_label not in ("IR", "RF"):
        signal_label = "IR"
    category = str(record.get("category") or "other").strip().replace("_", " ").title()
    return f"Hina {signal_label} {category}"


def build_remote_device_info(
    hass: HomeAssistant,
    record: dict[str, Any],
) -> Any:
    """Build Home Assistant DeviceInfo linking the virtual remote to its IR blaster hub."""
    remote_id = str(record["remote_id"])
    manufacturer = str(record.get("brand") or "").strip() or "Hina Companion"
    model = build_remote_model_label(record)
    via_device = resolve_parent_via_device(hass, record.get("blaster_device_id"))

    info_kwargs: dict[str, Any] = {
        "identifiers": {(DOMAIN, remote_id)},
        "name": str(record["name"]),
        "manufacturer": manufacturer,
        "model": model,
    }
    if via_device is not None:
        info_kwargs["via_device"] = via_device
    return DeviceInfo(**info_kwargs)


async def async_send_remote_command(
    hass: HomeAssistant,
    record: dict[str, Any],
    *candidate_keys: str,
) -> bool:
    """Look up a command entry in record['commands'] and dispatch remote.send_command."""
    commands = record.get("commands") if isinstance(record.get("commands"), dict) else {}
    entry = find_command_entry(commands, *candidate_keys)
    if entry is None:
        return False

    blaster_entity_id = str(record.get("blaster_remote_entity_id") or "").strip()
    if not blaster_entity_id:
        return False

    service_data: dict[str, Any] = {"entity_id": blaster_entity_id}
    if isinstance(entry, dict):
        cmd_val = str(entry.get("command") or "").strip()
        if not cmd_val:
            return False
        service_data["command"] = cmd_val
        device_val = entry.get("device")
        if isinstance(device_val, str) and device_val.strip():
            service_data["device"] = device_val.strip()
    elif isinstance(entry, str) and entry.strip():
        service_data["command"] = entry.strip()
    else:
        return False

    await hass.services.async_call(
        "remote",
        "send_command",
        service_data,
        blocking=False,
    )
    return True


class HinaRemoteEntityMixin:
    """Common identity, availability, device link, and removal handling for virtual remote entities."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def _init_remote_entity(
        self,
        hass: HomeAssistant,
        record: dict[str, Any],
        unique_suffix: str,
        entity_name: str | None = None,
    ) -> None:
        self.hass = hass
        self._remote_record = record
        self._remote_id = str(record["remote_id"])
        self._attr_unique_id = f"{DOMAIN}_{self._remote_id}_{unique_suffix}"
        self._attr_name = entity_name
        self._attr_device_info = build_remote_device_info(hass, record)

    @property
    def available(self) -> bool:
        """Follow availability of the parent remote.* blaster entity when present."""
        blaster_eid = str(self._remote_record.get("blaster_remote_entity_id") or "").strip()
        if not blaster_eid or self.hass is None:
            return True
        states_mgr = getattr(self.hass, "states", None)
        if states_mgr is None:
            return True
        state_obj = states_mgr.get(blaster_eid)
        if state_obj is None:
            return True
        return getattr(state_obj, "state", None) != "unavailable"

    async def async_added_to_hass(self) -> None:
        """Subscribe to virtual remote removal events."""
        await super().async_added_to_hass()  # type: ignore[misc]

        @callback
        def _on_remote_removed(removed_remote_id: str) -> None:
            if removed_remote_id == self._remote_id:
                self.hass.async_create_task(self.async_remove(force_remove=True))

        unsub = async_dispatcher_connect(
            self.hass,
            SIGNAL_REMOTE_REMOVED,
            _on_remote_removed,
        )
        self.async_on_remove(unsub)
