"""Server-side neonplan3d floor plan filtering and service-call enforcement."""

from __future__ import annotations

import copy
import re
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import UNASSIGNED_AREA_ID

NEONPLAN3D_DOMAIN = "neonplan3d"
NEONPLAN3D_SIGNAL_BUILDING_UPDATED = "neonplan3d_building_updated"

ENTITY_ID_PATTERN = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

SAFE_CONTROL_DOMAINS: frozenset[str] = frozenset(
    {
        "light",
        "switch",
        "fan",
        "cover",
        "climate",
        "media_player",
        "lock",
        "scene",
        "script",
        "input_boolean",
        "vacuum",
        "humidifier",
        "valve",
        "button",
        "number",
        "select",
        "water_heater",
        "siren",
    }
)

SAFE_HOMEASSISTANT_SERVICES: frozenset[str] = frozenset(
    {"turn_on", "turn_off", "toggle"}
)

# Entity keys inside neonplan3d room/opening/furniture dicts that reference HA entities.
_KNOWN_ENTITY_FIELD_KEYS: frozenset[str] = frozenset(
    {
        "entity",
        "entity_id",
        "entities",
        "sensor",
        "cover",
        "light",
        "switch",
        "climate",
        "media_player",
        "camera",
        "cleaning",
        "panel",
        "hidden",
        "no_state",
    }
)


def is_neonplan3d_available(hass: HomeAssistant) -> bool:
    """Return True when neonplan3d integration data is loaded in Home Assistant."""
    return hass.data.get(NEONPLAN3D_DOMAIN) is not None


def get_neonplan3d_plan(
    hass: HomeAssistant, plan_id: str = "main"
) -> tuple[dict[str, Any], int] | None:
    """Read a deep copy of a neonplan3d building and its revision, or None if missing."""
    fp_data = hass.data.get(NEONPLAN3D_DOMAIN)
    if fp_data is None:
        return None

    target = str(plan_id or "main").strip().lower() or "main"
    building: dict[str, Any] | None = None
    revision = 0

    if target == "main":
        building = getattr(fp_data, "building", None)
        revision = int(getattr(fp_data, "revision", 0) or 0)
    else:
        plan_fn = getattr(fp_data, "plan", None)
        if callable(plan_fn):
            plan_obj = plan_fn(target)
            if plan_obj is None:
                return None
            building = getattr(plan_obj, "building", None)
            revision = int(getattr(plan_obj, "revision", 0) or 0)
        elif isinstance(fp_data, dict):
            plans = fp_data.get("plans") or {}
            plan_obj = plans.get(target)
            if plan_obj is None:
                return None
            building = plan_obj.get("building") if isinstance(plan_obj, dict) else getattr(plan_obj, "building", None)
            revision = int(
                (plan_obj.get("revision", 0) if isinstance(plan_obj, dict) else getattr(plan_obj, "revision", 0))
                or 0
            )

    if isinstance(fp_data, dict) and target == "main" and building is None:
        building = fp_data.get("building")
        revision = int(fp_data.get("revision", 0) or 0)

    if not isinstance(building, dict):
        return None

    return copy.deepcopy(building), revision


def normalize_area_id(area_id: str | None) -> str:
    """Normalize empty/None area IDs to UNASSIGNED_AREA_ID."""
    if area_id is None:
        return UNASSIGNED_AREA_ID
    cleaned = str(area_id).strip()
    if not cleaned or cleaned == UNASSIGNED_AREA_ID:
        return UNASSIGNED_AREA_ID
    return cleaned


def resolve_entity_area_id(hass: HomeAssistant, entity_id: str) -> str:
    """Resolve an entity's effective HA area_id (entity override -> parent device -> UNASSIGNED)."""
    try:
        from homeassistant.helpers import device_registry as dr, entity_registry as er

        er_reg = er.async_get(hass)
        entry = er_reg.async_get(entity_id) if er_reg is not None and hasattr(er_reg, "async_get") else None
        if entry is not None:
            entry_area = getattr(entry, "area_id", None)
            if entry_area:
                return normalize_area_id(entry_area)
            dev_id = getattr(entry, "device_id", None)
            if dev_id:
                dr_reg = dr.async_get(hass)
                device = dr_reg.async_get(dev_id) if dr_reg is not None and hasattr(dr_reg, "async_get") else None
                if device is not None and getattr(device, "area_id", None):
                    return normalize_area_id(device.area_id)
    except Exception:
        pass
    return UNASSIGNED_AREA_ID


def resolve_device_area_id(hass: HomeAssistant, device_id: str) -> str:
    """Resolve a device's HA area_id (or UNASSIGNED_AREA_ID)."""
    try:
        from homeassistant.helpers import device_registry as dr

        dr_reg = dr.async_get(hass)
        device = dr_reg.async_get(device_id) if dr_reg is not None and hasattr(dr_reg, "async_get") else None
        if device is not None:
            return normalize_area_id(getattr(device, "area_id", None))
    except Exception:
        pass
    return UNASSIGNED_AREA_ID


def _collect_entity_ids_from_value(val: Any, out: set[str]) -> None:
    if isinstance(val, str):
        candidate = val.strip()
        if ENTITY_ID_PATTERN.fullmatch(candidate):
            out.add(candidate)
    elif isinstance(val, list):
        for item in val:
            _collect_entity_ids_from_value(item, out)
    elif isinstance(val, dict):
        for k, v in val.items():
            if k in _KNOWN_ENTITY_FIELD_KEYS or isinstance(v, (dict, list)):
                _collect_entity_ids_from_value(v, out)
            elif isinstance(v, str) and ENTITY_ID_PATTERN.fullmatch(v.strip()):
                out.add(v.strip())


def extract_building_entity_ids(building: dict[str, Any]) -> set[str]:
    """Extract all Home Assistant entity IDs referenced anywhere in a neonplan3d building."""
    found: set[str] = set()
    if not isinstance(building, dict):
        return found

    for floor in building.get("floors") or []:
        if not isinstance(floor, dict):
            continue
        for placement in floor.get("placements") or []:
            if isinstance(placement, dict):
                _collect_entity_ids_from_value(placement, found)
        for room in floor.get("rooms") or []:
            if not isinstance(room, dict):
                continue
            for key in ("panel", "hidden", "no_state", "cleaning", "mods"):
                if key in room:
                    _collect_entity_ids_from_value(room.get(key), found)
        for outdoor in floor.get("outdoor") or []:
            if not isinstance(outdoor, dict):
                continue
            for key in ("panel", "hidden", "no_state", "cleaning", "mods"):
                if key in outdoor:
                    _collect_entity_ids_from_value(outdoor.get(key), found)
        for opening in floor.get("openings") or []:
            if isinstance(opening, dict):
                _collect_entity_ids_from_value(opening, found)
        for furn in floor.get("furniture") or []:
            if isinstance(furn, dict):
                _collect_entity_ids_from_value(furn, found)

    settings = building.get("settings")
    if isinstance(settings, dict):
        for key in ("energy", "weather", "sun", "presence", "roof"):
            if key in settings:
                _collect_entity_ids_from_value(settings.get(key), found)

    return found


def _scrub_disallowed_entities(obj: Any, allowed_area_ids: set[str], hass: HomeAssistant) -> Any:
    """Recursively drop entity references that belong to areas outside allowed_area_ids."""
    if isinstance(obj, str):
        candidate = obj.strip()
        if ENTITY_ID_PATTERN.fullmatch(candidate):
            if resolve_entity_area_id(hass, candidate) not in allowed_area_ids:
                return None
        return obj
    if isinstance(obj, list):
        cleaned = []
        for item in obj:
            res = _scrub_disallowed_entities(item, allowed_area_ids, hass)
            if res is not None:
                cleaned.append(res)
        return cleaned
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in _KNOWN_ENTITY_FIELD_KEYS:
                res = _scrub_disallowed_entities(v, allowed_area_ids, hass)
                if res is not None:
                    out[k] = res
            elif isinstance(v, (dict, list)):
                out[k] = _scrub_disallowed_entities(v, allowed_area_ids, hass)
            else:
                out[k] = v
        return out
    return obj


def _zone_polygon_allowed_fields(zone: dict[str, Any]) -> dict[str, Any]:
    """Strip all identifying metadata and entity refs from a non-allowed room polygon.

    Keeping only bare geometry (`id`, `points`) lets `<neonplan3d-card>`'s `roomsOnly()`
    keep shared interior wall thicknesses and door hinges accurate without leaking the
    forbidden room's name, area_id, devices, or panel entities over the wire.
    """
    return {
        "id": zone.get("id", ""),
        "name": "",
        "area_id": None,
        "points": copy.deepcopy(zone.get("points") or []),
        "floor_material": zone.get("floor_material", "wood"),
        "panel": [],
        "hidden": [],
        "no_state": [],
        "wall_thickness": copy.deepcopy(zone.get("wall_thickness")),
    }


def filter_building_for_scope(
    hass: HomeAssistant,
    building: dict[str, Any],
    *,
    all_rooms: bool,
    allowed_area_ids: set[str],
    view_only: bool,
) -> dict[str, Any]:
    """Filter and sanitize a neonplan3d building dict strictly for the caller's scope."""
    norm_allowed = {normalize_area_id(a) for a in allowed_area_ids}
    allowed_room_ids: list[str] = []

    for floor in building.get("floors") or []:
        if not isinstance(floor, dict):
            continue
        for zone in (*(floor.get("rooms") or []), *(floor.get("outdoor") or [])):
            if not isinstance(zone, dict):
                continue
            zid = str(zone.get("id") or "").strip()
            if not zid:
                continue
            if all_rooms or normalize_area_id(zone.get("area_id")) in norm_allowed:
                allowed_room_ids.append(zid)

    # Zero-room guard: never return building geometry when a scoped user has 0 allowed rooms.
    if not all_rooms and not allowed_room_ids:
        return {
            "has_access": False,
            "all_rooms": False,
            "view_only": True,
            "allowed_room_ids": [],
            "allowed_entity_ids": [],
            "building": None,
        }

    sanitized = copy.deepcopy(building)
    allowed_room_set = set(allowed_room_ids)

    if not all_rooms:
        sanitized_floors: list[dict[str, Any]] = []
        for floor in sanitized.get("floors") or []:
            if not isinstance(floor, dict):
                continue
            new_rooms = []
            for room in floor.get("rooms") or []:
                if not isinstance(room, dict):
                    continue
                if str(room.get("id") or "").strip() in allowed_room_set:
                    new_rooms.append(_scrub_disallowed_entities(room, norm_allowed, hass))
                else:
                    new_rooms.append(_zone_polygon_allowed_fields(room))

            new_outdoor = []
            for area in floor.get("outdoor") or []:
                if not isinstance(area, dict):
                    continue
                if str(area.get("id") or "").strip() in allowed_room_set:
                    new_outdoor.append(_scrub_disallowed_entities(area, norm_allowed, hass))

            new_placements = []
            for placement in floor.get("placements") or []:
                if not isinstance(placement, dict):
                    continue
                eid = str(placement.get("entity_id") or "").strip()
                if not eid:
                    continue
                if resolve_entity_area_id(hass, eid) in norm_allowed:
                    new_placements.append(placement)

            new_openings = []
            for opening in floor.get("openings") or []:
                if not isinstance(opening, dict):
                    continue
                if str(opening.get("room_id") or "").strip() in allowed_room_set:
                    new_openings.append(_scrub_disallowed_entities(opening, norm_allowed, hass))
                else:
                    # Keep bare opening geometry on shared walls so door hinges work,
                    # but strip all HA entity references.
                    bare_opening = {
                        k: v
                        for k, v in opening.items()
                        if k not in _KNOWN_ENTITY_FIELD_KEYS
                    }
                    new_openings.append(bare_opening)

            new_furniture = []
            for furn in floor.get("furniture") or []:
                if not isinstance(furn, dict):
                    continue
                new_furniture.append(_scrub_disallowed_entities(furn, norm_allowed, hass))

            floor_copy = dict(floor)
            floor_copy["rooms"] = new_rooms
            floor_copy["outdoor"] = new_outdoor
            floor_copy["placements"] = new_placements
            floor_copy["openings"] = new_openings
            floor_copy["furniture"] = new_furniture
            sanitized_floors.append(floor_copy)

        sanitized["floors"] = sanitized_floors
        settings = sanitized.get("settings")
        if isinstance(settings, dict):
            # Remove house-wide energy/presence/surroundings entity bindings for scoped users.
            for strip_key in ("energy", "presence", "surroundings"):
                settings.pop(strip_key, None)

    all_entities = extract_building_entity_ids(sanitized)
    if all_rooms:
        allowed_entities = sorted(all_entities)
    else:
        allowed_entities = sorted(
            eid for eid in all_entities if resolve_entity_area_id(hass, eid) in norm_allowed
        )

    return {
        "has_access": True,
        "all_rooms": bool(all_rooms),
        "view_only": bool(view_only),
        "allowed_room_ids": allowed_room_ids,
        "allowed_entity_ids": allowed_entities,
        "building": sanitized,
    }


def _to_str_list(val: Any) -> list[str]:
    if isinstance(val, str):
        cleaned = val.strip()
        return [cleaned] if cleaned else []
    if isinstance(val, list):
        return [str(item).strip() for item in val if str(item).strip()]
    return []


def validate_service_call(
    hass: HomeAssistant,
    domain: str,
    service: str,
    service_data: dict[str, Any] | None,
    *,
    all_rooms: bool,
    allowed_area_ids: set[str],
) -> tuple[bool, str]:
    """Verify domain/service allowlist and confirm all target entities are inside allowed areas."""
    norm_domain = str(domain or "").strip().lower()
    norm_service = str(service or "").strip().lower()

    if norm_domain == "homeassistant":
        if norm_service not in SAFE_HOMEASSISTANT_SERVICES:
            return False, f"Service '{norm_domain}.{norm_service}' is not permitted on Kiosk."
    elif norm_domain not in SAFE_CONTROL_DOMAINS:
        return False, f"Domain '{norm_domain}' is not permitted on Kiosk."

    data = service_data if isinstance(service_data, dict) else {}
    entity_ids = _to_str_list(data.get("entity_id"))
    area_ids = _to_str_list(data.get("area_id"))
    device_ids = _to_str_list(data.get("device_id"))

    if not entity_ids and not area_ids and not device_ids:
        return False, "Service call must specify target entity_id, area_id, or device_id."

    if all_rooms:
        return True, ""

    norm_allowed = {normalize_area_id(a) for a in allowed_area_ids}

    for eid in entity_ids:
        if resolve_entity_area_id(hass, eid) not in norm_allowed:
            return False, f"Access denied for entity '{eid}'."
    for aid in area_ids:
        if normalize_area_id(aid) not in norm_allowed:
            return False, f"Access denied for area '{aid}'."
    for did in device_ids:
        if resolve_device_area_id(hass, did) not in norm_allowed:
            return False, f"Access denied for device '{did}'."

    return True, ""
