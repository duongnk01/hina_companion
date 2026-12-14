"""Resolve raw learned IR command payloads from Home Assistant storage or runtime entities."""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any

from homeassistant.core import HomeAssistant

_MAX_STORAGE_FILE_BYTES = 5 * 1024 * 1024
_RECENT_WINDOW_SECONDS = 600
_SKIP_STORAGE_EXACT = {"auth", "http", "onboarding", "hassio", "repairs.issue_registry"}
_SKIP_STORAGE_PREFIXES = ("core.", "lovelace", "hina_companion.", "hina_companion_dev.", "sora_home.", "auth_")


def _is_skipped_storage_file(name: str) -> bool:
    if name in _SKIP_STORAGE_EXACT:
        return True
    return any(name.startswith(prefix) for prefix in _SKIP_STORAGE_PREFIXES)


def _normalize_raw_code_value(value: Any) -> Any | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if isinstance(value, list) and value:
        # Handle either list of raw ints or list of encoded code strings (pick first code string)
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
            return [int(round(v)) for v in value]
        for item in value:
            if isinstance(item, str) and item.strip():
                return item.strip()
    if isinstance(value, dict):
        for k in ("code", "ir_code", "data", "raw"):
            inner = value.get(k)
            if inner is not None:
                res = _normalize_raw_code_value(inner)
                if res is not None:
                    return res
    return None


def _extract_device_commands_from_obj(
    node: Any,
    device_key: str,
    depth: int = 0,
) -> dict[str, Any] | None:
    if depth > 4:
        return None
    if isinstance(node, dict):
        if device_key in node and isinstance(node[device_key], dict):
            return node[device_key]
        # Case-insensitive fallback on device_key
        lower_target = device_key.lower()
        for k, v in node.items():
            if isinstance(k, str) and k.lower() == lower_target and isinstance(v, dict):
                return v
        for v in node.values():
            found = _extract_device_commands_from_obj(v, device_key, depth + 1)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _extract_device_commands_from_obj(item, device_key, depth + 1)
            if found is not None:
                return found
    return None


def _match_commands_in_dict(
    cmd_map: dict[str, Any],
    command_names: list[str],
) -> list[tuple[str, Any]]:
    resolved: list[tuple[str, Any]] = []
    lower_map = {str(k).lower(): v for k, v in cmd_map.items()}
    targets = command_names if command_names else [str(k) for k in cmd_map.keys()]
    for cmd in targets:
        raw_val = cmd_map.get(cmd)
        if raw_val is None:
            raw_val = lower_map.get(cmd.lower())
        normalized = _normalize_raw_code_value(raw_val)
        if normalized is not None:
            resolved.append((cmd, normalized))
    return resolved


def resolve_learned_ir_codes_sync(
    config_dir: Path,
    device_key: str | None,
    command_names: list[str],
    integration: str | None = None,
) -> tuple[list[tuple[str, Any]], str | None]:
    """Scan `/config/.storage/` synchronously for learned IR codes matching `device_key`."""
    storage_dir = config_dir / ".storage"
    if not storage_dir.is_dir() or not device_key:
        return [], None

    clean_device_key = device_key.strip()
    if not clean_device_key:
        return [], None

    norm_int = (integration or "").strip().lower()
    priority_hints = ["tuya_local", "localtuya", "broadlink_remote", "remote", "codes"]
    if norm_int and norm_int not in priority_hints:
        priority_hints.insert(0, norm_int)

    now = time.time()
    priority_files: list[tuple[float, Path]] = []
    recent_files: list[tuple[float, Path]] = []

    try:
        entries = list(storage_dir.iterdir())
    except OSError:
        return [], None

    for path in entries:
        if not path.is_file() or _is_skipped_storage_file(path.name):
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        if st.st_size <= 2 or st.st_size > _MAX_STORAGE_FILE_BYTES:
            continue
        lower_name = path.name.lower()
        if any(hint in lower_name for hint in priority_hints):
            priority_files.append((st.st_mtime, path))
        elif now - st.st_mtime <= _RECENT_WINDOW_SECONDS:
            recent_files.append((st.st_mtime, path))

    priority_files.sort(key=lambda item: item[0], reverse=True)
    recent_files.sort(key=lambda item: item[0], reverse=True)

    for _, candidate in [*priority_files, *recent_files]:
        try:
            raw_text = candidate.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
        except (OSError, ValueError):
            continue

        root = parsed.get("data", parsed) if isinstance(parsed, dict) else parsed
        cmd_map = _extract_device_commands_from_obj(root, clean_device_key)
        if cmd_map is None:
            continue
        matched = _match_commands_in_dict(cmd_map, command_names)
        if matched:
            return matched, f"ha_storage:{candidate.name}"

    return [], None


def _resolve_from_runtime_states(
    hass: HomeAssistant,
    remote_entity_id: str | None,
    device_key: str | None,
    command_names: list[str],
    integration: str | None,
) -> tuple[list[tuple[str, Any]], str | None]:
    clean_entity = (remote_entity_id or "").strip()
    if clean_entity:
        state_obj = hass.states.get(clean_entity)
        attrs = getattr(state_obj, "attributes", None)
        if isinstance(attrs, dict):
            if device_key:
                cmd_map = _extract_device_commands_from_obj(attrs, device_key)
                if cmd_map is not None:
                    matched = _match_commands_in_dict(cmd_map, command_names)
                    if matched:
                        return matched, f"entity_attr:{clean_entity}"
            for attr_key in ("learned_ir_code", "last_learned_code", "learned_code", "ir_code"):
                val = _normalize_raw_code_value(attrs.get(attr_key))
                if val is not None:
                    label = command_names[-1] if command_names else attr_key
                    return [(label, val)], f"entity_attr:{clean_entity}.{attr_key}"

        # Check live entity instance inside remote component (e.g. cached in-memory _codes before Store flush)
        entity_components = getattr(hass, "data", {}).get("entity_components", {})
        remote_comp = entity_components.get("remote") if isinstance(entity_components, dict) else None
        get_entity = getattr(remote_comp, "get_entity", None)
        entity_obj = get_entity(clean_entity) if callable(get_entity) else None
        if entity_obj is not None and device_key:
            for mem_attr in ("_codes", "_learned_codes", "codes", "_storage"):
                mem_val = getattr(entity_obj, mem_attr, None)
                if mem_val is None:
                    continue
                cmd_map = _extract_device_commands_from_obj(mem_val, device_key)
                if cmd_map is not None:
                    matched = _match_commands_in_dict(cmd_map, command_names)
                    if matched:
                        return matched, f"entity_memory:{clean_entity}"

    # Zigbee2MQTT fallback: sensor.<name>_learned_ir_code
    norm_int = (integration or "").strip().lower()
    if norm_int in ("mqtt", "zigbee2mqtt", "") or "z2m" in clean_entity.lower():
        all_states_fn = getattr(hass.states, "async_all", None)
        states_iter = (
            all_states_fn("sensor")
            if callable(all_states_fn)
            else list(getattr(hass.states, "_states", {}).values())
        )
        base_token = clean_entity.split(".", 1)[-1].replace("_ir_blaster", "").replace("_remote", "")
        for st in states_iter:
            eid = getattr(st, "entity_id", "")
            if not isinstance(eid, str) or not eid.startswith("sensor."):
                continue
            if "learned_ir_code" not in eid:
                continue
            if base_token and base_token not in eid and norm_int not in ("mqtt", "zigbee2mqtt"):
                continue
            val = _normalize_raw_code_value(getattr(st, "state", None))
            if val is not None and str(val).lower() not in ("unknown", "unavailable", "none", ""):
                label = command_names[-1] if command_names else "learned_ir_code"
                return [(label, val)], f"z2m_sensor:{eid}"

    return [], None


async def async_resolve_learned_ir_codes(
    hass: HomeAssistant,
    *,
    remote_entity_id: str | None,
    integration: str | None,
    device_key: str | None,
    command_names: list[str],
    raw_codes: list[Any] | None = None,
) -> tuple[list[tuple[str, Any]], str | None]:
    """Resolve learned IR code strings/timings for Smart-Match."""
    direct_pairs: list[tuple[str, Any]] = []
    if raw_codes:
        for idx, rc in enumerate(raw_codes):
            norm = _normalize_raw_code_value(rc)
            if norm is not None:
                label = command_names[idx] if idx < len(command_names) else f"raw_{idx}"
                direct_pairs.append((label, norm))
    if direct_pairs:
        return direct_pairs, "request_raw_codes"

    config_dir = Path(hass.config.path("."))
    resolved, source = await hass.async_add_executor_job(
        resolve_learned_ir_codes_sync,
        config_dir,
        device_key,
        command_names,
        integration,
    )
    if resolved:
        return resolved, source

    return _resolve_from_runtime_states(
        hass=hass,
        remote_entity_id=remote_entity_id,
        device_key=device_key,
        command_names=command_names,
        integration=integration,
    )
