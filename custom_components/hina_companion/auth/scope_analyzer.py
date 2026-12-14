"""Analyze referenced areas for HA scenes, scripts, and automations."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import UNASSIGNED_AREA_ID

_ENTITY_ID_RE = re.compile(r"\b[a-z0-9_]+\.[a-z0-9_]+\b")


def _extract_entity_ids(value: Any, found: set[str]) -> None:
    """Recursively extract entity_id strings from nested config/attribute structures."""
    if isinstance(value, str):
        for match in _ENTITY_ID_RE.findall(value):
            found.add(match)
        return
    if isinstance(value, (list, tuple, set)):
        for item in value:
            _extract_entity_ids(item, found)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "entity_id":
                _extract_entity_ids(item, found)
            elif key in (
                "entities",
                "target",
                "action",
                "actions",
                "sequence",
                "trigger",
                "triggers",
                "condition",
                "conditions",
                "service_data",
                "data",
                "then",
                "else",
                "choose",
                "default",
            ):
                _extract_entity_ids(item, found)


def _resolve_entity_area_id(
    entity_id: str,
    entity_reg: Any,
    device_reg: Any,
) -> str:
    """Resolve an entity's effective area_id (falling back to device area or __UNASSIGNED__)."""
    if entity_reg is not None and hasattr(entity_reg, "async_get"):
        ent_entry = entity_reg.async_get(entity_id)
        if ent_entry is not None:
            area_id = getattr(ent_entry, "area_id", None)
            if area_id:
                return str(area_id)
            device_id = getattr(ent_entry, "device_id", None)
            if device_id and device_reg is not None and hasattr(device_reg, "async_get"):
                dev_entry = device_reg.async_get(device_id)
                dev_area = getattr(dev_entry, "area_id", None) if dev_entry is not None else None
                if dev_area:
                    return str(dev_area)
    return UNASSIGNED_AREA_ID


class ScopeAnalyzer:
    """Compute referenced area IDs for scenes, scripts, and automations."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    def analyze_entity_referenced_areas(self) -> dict[str, list[str]]:
        """Return mapping { entity_id: [area_id, ...] } for scene/script/automation entities."""
        try:
            from homeassistant.helpers import device_registry as dr
            from homeassistant.helpers import entity_registry as er

            entity_reg = er.async_get(self._hass)
            device_reg = dr.async_get(self._hass)
        except Exception:  # pragma: no cover - fallback when registries unavailable in minimal mocks
            entity_reg = None
            device_reg = None

        result: dict[str, list[str]] = {}
        states_obj = getattr(self._hass, "states", None)
        all_states = states_obj.async_all() if states_obj is not None and hasattr(states_obj, "async_all") else []

        for state in all_states:
            entity_id = getattr(state, "entity_id", "")
            if not entity_id or "." not in entity_id:
                continue
            domain = entity_id.split(".", 1)[0]
            if domain not in ("scene", "script", "automation"):
                continue

            referenced_entities: set[str] = set()
            attrs = getattr(state, "attributes", None)
            if isinstance(attrs, dict):
                _extract_entity_ids(attrs, referenced_entities)

            # Remove self-reference
            referenced_entities.discard(entity_id)

            # Also include the script/scene/automation's own area if no targets found or alongside targets
            areas: set[str] = set()
            for target_eid in referenced_entities:
                areas.add(_resolve_entity_area_id(target_eid, entity_reg, device_reg))

            if not areas:
                areas.add(_resolve_entity_area_id(entity_id, entity_reg, device_reg))

            result[entity_id] = sorted(areas)

        return result
