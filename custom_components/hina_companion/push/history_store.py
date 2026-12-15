"""Persistent per-home notification history ring buffer for Hina Companion."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..const import (
    EVENT_NOTIFICATION_HISTORY_UPDATED,
    PUSH_HISTORY_MAX_ITEMS,
    PUSH_HISTORY_RETENTION_DAYS,
    PUSH_HISTORY_STORAGE_KEY,
    PUSH_SCOPE_ROOM_SCOPED,
    PUSH_STORAGE_VERSION,
)
from .models import HomePushPolicy, canonicalize_error_code, error_code_to_group

RETENTION_MS = PUSH_HISTORY_RETENTION_DAYS * 24 * 60 * 60 * 1000
_DEPRECATED_SYSTEM_ALERT_TYPES: frozenset[str] = frozenset({"ha_persistent", "ha_update"})


def _now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(slots=True)
class NotificationHistoryEntry:
    """Single notification history record persisted in `.storage/{domain}.push_history`."""

    event_id: str
    alert_type: str = ""
    severity: str = "environment"
    source: str = "push_device"
    alert_group: str = ""
    error_code: str = ""
    error_detail: str = ""
    title: str = ""
    body: str = ""
    ha_device_id: str = ""
    device_name: str = ""
    room_name: str = ""
    area_id: str = ""
    entity_id: str = ""
    action_kind: str = ""
    action_entity_id: str = ""
    metric_value: str = ""
    metric_unit: str = ""
    safety_kind: str = ""
    triggered_at_epoch_ms: int = 0
    is_test: bool = False
    visibility: str = "policy"
    target_user_key: str = ""
    persistent_notification_id: str = ""
    area_ids: list[str] = field(default_factory=list)
    scoped_items: list[dict[str, str]] = field(default_factory=list)
    read_by: set[str] = field(default_factory=set)
    dismissed_by: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        raw_error = (self.error_code or self.alert_type or "custom").strip().lower()
        raw_detail = (self.error_detail or self.safety_kind or "").strip()
        if raw_error == "safety":
            canonical = canonicalize_error_code("safety", detail=raw_detail)
            self.error_code = canonical or "smoke"
        else:
            self.error_code = raw_error
        self.error_detail = raw_detail
        self.alert_type = self.error_code
        self.safety_kind = self.error_detail
        if not self.alert_group:
            grp = error_code_to_group(self.error_code)
            if grp:
                self.alert_group = grp
            elif self.severity == "critical":
                self.alert_group = "safety"
            elif self.severity == "security":
                self.alert_group = "security"
            elif self.severity == "maintenance":
                self.alert_group = "maintenance"
            elif self.severity == "system":
                self.alert_group = "system"
            elif self.source == "automation":
                self.alert_group = "custom"
            else:
                self.alert_group = "environment"
        else:
            self.alert_group = self.alert_group.strip().lower()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NotificationHistoryEntry | None:
        event_id = str(data.get("event_id") or "").strip()
        if not event_id:
            return None
        raw_area_ids = data.get("area_ids")
        area_ids = (
            [str(a).strip() for a in raw_area_ids if isinstance(a, str) and a.strip()]
            if isinstance(raw_area_ids, list)
            else []
        )
        raw_scoped = data.get("scoped_items")
        scoped_items: list[dict[str, str]] = []
        if isinstance(raw_scoped, list):
            for it in raw_scoped:
                if not isinstance(it, dict):
                    continue
                name = str(it.get("name") or "").strip()
                area = str(it.get("area_id") or "").strip()
                if name or area:
                    scoped_items.append({"name": name, "area_id": area})
        return cls(
            event_id=event_id,
            alert_type=str(data.get("alert_type") or data.get("error_code") or "custom").strip().lower(),
            severity=str(data.get("severity") or "environment").strip().lower(),
            source=str(data.get("source") or "push_device").strip().lower(),
            alert_group=str(data.get("alert_group") or "").strip().lower(),
            error_code=str(data.get("error_code") or data.get("alert_type") or "").strip().lower(),
            error_detail=str(data.get("error_detail") or data.get("safety_kind") or ""),
            title=str(data.get("title") or ""),
            body=str(data.get("body") or ""),
            ha_device_id=str(data.get("ha_device_id") or ""),
            device_name=str(data.get("device_name") or ""),
            room_name=str(data.get("room_name") or ""),
            area_id=str(data.get("area_id") or ""),
            entity_id=str(data.get("entity_id") or ""),
            action_kind=str(data.get("action_kind") or ""),
            action_entity_id=str(data.get("action_entity_id") or ""),
            metric_value=str(data.get("metric_value") or ""),
            metric_unit=str(data.get("metric_unit") or ""),
            safety_kind=str(data.get("safety_kind") or ""),
            triggered_at_epoch_ms=int(data.get("triggered_at_epoch_ms") or 0),
            is_test=bool(data.get("is_test", False)),
            visibility=str(data.get("visibility") or "policy").strip().lower(),
            target_user_key=str(data.get("target_user_key") or "").strip(),
            persistent_notification_id=str(data.get("persistent_notification_id") or "").strip(),
            area_ids=area_ids,
            scoped_items=scoped_items,
            read_by={
                str(u).strip()
                for u in (data.get("read_by") or ())
                if isinstance(u, str) and u.strip()
            },
            dismissed_by={
                str(u).strip()
                for u in (data.get("dismissed_by") or ())
                if isinstance(u, str) and u.strip()
            },
        )

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "alert_group": self.alert_group,
            "error_code": self.error_code,
            "error_detail": self.error_detail,
            "alert_type": self.alert_type,
            "severity": self.severity,
            "source": self.source,
            "title": self.title,
            "body": self.body,
            "ha_device_id": self.ha_device_id,
            "device_name": self.device_name,
            "room_name": self.room_name,
            "area_id": self.area_id,
            "entity_id": self.entity_id,
            "action_kind": self.action_kind,
            "action_entity_id": self.action_entity_id,
            "metric_value": self.metric_value,
            "metric_unit": self.metric_unit,
            "safety_kind": self.safety_kind,
            "triggered_at_epoch_ms": self.triggered_at_epoch_ms,
            "is_test": self.is_test,
            "visibility": self.visibility,
            "target_user_key": self.target_user_key,
            "persistent_notification_id": self.persistent_notification_id,
            "area_ids": list(self.area_ids),
            "scoped_items": [dict(it) for it in self.scoped_items],
            "read_by": sorted(self.read_by),
            "dismissed_by": sorted(self.dismissed_by),
        }

    def to_public_dict(
        self,
        *,
        user_key: str,
        area_access: bool,
        is_admin: bool = True,
        all_rooms: bool = True,
        allowed_area_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        metric_value = self.metric_value
        metric_unit = self.metric_unit
        if (
            self.scoped_items
            and not (is_admin or all_rooms)
            and allowed_area_ids is not None
        ):
            visible_names = [
                it.get("name", "")
                for it in self.scoped_items
                if it.get("area_id") in allowed_area_ids and it.get("name")
            ]
            if visible_names:
                deduped_names = list(dict.fromkeys(visible_names))
                metric_value = str(len(deduped_names))
                metric_unit = ", ".join(deduped_names)[:120]
        return {
            "event_id": self.event_id,
            "alert_group": self.alert_group,
            "error_code": self.error_code,
            "error_detail": self.error_detail,
            "alert_type": self.alert_type,
            "severity": self.severity,
            "source": self.source,
            "title": self.title,
            "body": self.body,
            "ha_device_id": self.ha_device_id,
            "device_name": self.device_name,
            "room_name": self.room_name,
            "entity_id": self.entity_id,
            "action_kind": self.action_kind if area_access else "",
            "action_entity_id": self.action_entity_id if area_access else "",
            "metric_value": metric_value,
            "metric_unit": metric_unit,
            "safety_kind": self.safety_kind,
            "triggered_at_epoch_ms": self.triggered_at_epoch_ms,
            "is_read": user_key in self.read_by,
            "is_test": self.is_test,
            "area_access": bool(area_access),
        }


class PushHistoryStoreManager:
    """Manages persistent ring-buffer notification history with per-user read/dismiss states."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, PUSH_STORAGE_VERSION, PUSH_HISTORY_STORAGE_KEY
        )
        self._lock = asyncio.Lock()
        self._entries: list[NotificationHistoryEntry] = []

    async def async_load(self) -> None:
        async with self._lock:
            raw = await self._store.async_load()
            loaded: list[NotificationHistoryEntry] = []
            seen: set[str] = set()
            if isinstance(raw, dict):
                items = raw.get("items")
                if isinstance(items, list):
                    for raw_entry in items:
                        if not isinstance(raw_entry, dict):
                            continue
                        entry = NotificationHistoryEntry.from_dict(raw_entry)
                        if entry is not None and entry.event_id not in seen:
                            seen.add(entry.event_id)
                            loaded.append(entry)
            self._entries = loaded
            trimmed = self._trim_locked(_now_ms())
            if trimmed:
                await self._async_save_locked()

    def _is_expired(self, triggered_at_epoch_ms: int, now_ms: int) -> bool:
        return triggered_at_epoch_ms < (now_ms - RETENTION_MS)

    def _trim_locked(self, now_ms: int) -> bool:
        before = len(self._entries)
        self._entries = [
            entry
            for entry in self._entries
            if entry.alert_type not in _DEPRECATED_SYSTEM_ALERT_TYPES
            and not self._is_expired(entry.triggered_at_epoch_ms, now_ms)
        ]
        self._entries.sort(key=lambda e: e.triggered_at_epoch_ms, reverse=True)
        changed = len(self._entries) != before
        if len(self._entries) > PUSH_HISTORY_MAX_ITEMS:
            self._entries = self._entries[:PUSH_HISTORY_MAX_ITEMS]
            changed = True
        return changed

    async def _async_save_locked(self) -> None:
        await self._store.async_save(
            {
                "items": [entry.to_storage_dict() for entry in self._entries],
            }
        )

    def _fire_history_event(self, payload: dict[str, Any]) -> None:
        bus = getattr(self._hass, "bus", None)
        if bus is not None and hasattr(bus, "async_fire"):
            bus.async_fire(EVENT_NOTIFICATION_HISTORY_UPDATED, payload)

    async def async_record(
        self,
        entry: NotificationHistoryEntry,
        *,
        fire_event: bool = True,
    ) -> bool:
        clean_id = str(entry.event_id or "").strip()
        if not clean_id:
            return False
        clean_alert_type = str(entry.alert_type or "").strip().lower()
        if clean_alert_type in _DEPRECATED_SYSTEM_ALERT_TYPES:
            return False
        now_ms = _now_ms()
        if entry.triggered_at_epoch_ms <= 0:
            entry.triggered_at_epoch_ms = now_ms
        if self._is_expired(entry.triggered_at_epoch_ms, now_ms):
            return False

        async with self._lock:
            if any(existing.event_id == clean_id for existing in self._entries):
                return False
            entry.event_id = clean_id
            self._entries.append(entry)
            self._trim_locked(now_ms)
            await self._async_save_locked()

        if fire_event:
            self._fire_history_event(
                {
                    "action": "added",
                    "event_id": entry.event_id,
                    "alert_group": entry.alert_group,
                    "error_code": entry.error_code,
                    "alert_type": entry.alert_type,
                    "source": entry.source,
                    "updated_at": now_ms,
                }
            )
        return True

    def _evaluate_visibility(
        self,
        entry: NotificationHistoryEntry,
        *,
        user_key: str,
        is_admin: bool,
        all_rooms: bool,
        allowed_area_ids: set[str],
        policy: HomePushPolicy,
        now_ms: int,
    ) -> tuple[bool, bool]:
        if user_key in entry.dismissed_by or self._is_expired(entry.triggered_at_epoch_ms, now_ms):
            return False, False

        if entry.area_ids:
            area_allowed = (
                is_admin
                or all_rooms
                or any(aid in allowed_area_ids for aid in entry.area_ids)
            )
        else:
            area_allowed = (
                is_admin
                or all_rooms
                or (not entry.area_id)
                or (entry.area_id in allowed_area_ids)
            )
        vis = (entry.visibility or "policy").strip().lower()
        if vis == "admin_only":
            return (True, True) if is_admin else (False, False)
        if vis == "admin_or_all_rooms":
            return (True, True) if (is_admin or all_rooms) else (False, False)
        if vis == "user_or_admin":
            if is_admin or (bool(entry.target_user_key) and entry.target_user_key == user_key):
                return True, True
            return False, False
        if vis == "user_only":
            allowed = (entry.target_user_key == user_key) if entry.target_user_key else is_admin
            return (True, True) if allowed else (False, False)
        if vis == "room_scoped":
            return (True, True) if area_allowed else (False, False)
        if vis == "all_users":
            return True, area_allowed

        # Default "policy"
        scope = policy.scope_for(entry.alert_group or entry.error_code or entry.alert_type)
        if scope == PUSH_SCOPE_ROOM_SCOPED and not area_allowed:
            return False, False
        return True, area_allowed

    def list_visible_ids(
        self,
        *,
        user_key: str,
        is_admin: bool,
        all_rooms: bool,
        allowed_area_ids: set[str],
        policy: HomePushPolicy,
    ) -> set[str]:
        now_ms = _now_ms()
        visible: set[str] = set()
        for entry in self._entries:
            is_vis, _ = self._evaluate_visibility(
                entry,
                user_key=user_key,
                is_admin=is_admin,
                all_rooms=all_rooms,
                allowed_area_ids=allowed_area_ids,
                policy=policy,
                now_ms=now_ms,
            )
            if is_vis:
                visible.add(entry.event_id)
        return visible

    def list_for_caller(
        self,
        *,
        user_key: str,
        is_admin: bool,
        all_rooms: bool,
        allowed_area_ids: set[str],
        policy: HomePushPolicy,
        limit: int = 50,
        before_epoch_ms: int | None = None,
        alert_group: str | None = None,
        alert_type: str | None = None,
        unread_only: bool = False,
    ) -> dict[str, Any]:
        now_ms = _now_ms()
        clamped_limit = max(1, min(PUSH_HISTORY_MAX_ITEMS, int(limit or 50)))
        clean_alert_group = (
            alert_group.strip().lower()
            if isinstance(alert_group, str) and alert_group.strip()
            else None
        )
        clean_alert_type = (
            alert_type.strip().lower()
            if isinstance(alert_type, str) and alert_type.strip()
            else None
        )

        total_count = 0
        unread_count = 0
        matching: list[dict[str, Any]] = []

        for entry in self._entries:
            visible, area_access = self._evaluate_visibility(
                entry,
                user_key=user_key,
                is_admin=is_admin,
                all_rooms=all_rooms,
                allowed_area_ids=allowed_area_ids,
                policy=policy,
                now_ms=now_ms,
            )
            if not visible:
                continue

            total_count += 1
            is_read = user_key in entry.read_by
            if not is_read:
                unread_count += 1

            if clean_alert_group is not None and entry.alert_group != clean_alert_group:
                continue
            if clean_alert_type is not None and entry.error_code != clean_alert_type and entry.alert_type != clean_alert_type:
                continue
            if unread_only and is_read:
                continue
            if before_epoch_ms is not None and entry.triggered_at_epoch_ms >= before_epoch_ms:
                continue

            matching.append(
                entry.to_public_dict(
                    user_key=user_key,
                    area_access=area_access,
                    is_admin=is_admin,
                    all_rooms=all_rooms,
                    allowed_area_ids=allowed_area_ids,
                )
            )

        has_more = len(matching) > clamped_limit
        page_items = matching[:clamped_limit]
        next_before_epoch_ms = (
            page_items[-1]["triggered_at_epoch_ms"]
            if has_more and page_items
            else None
        )
        return {
            "items": page_items,
            "total_count": total_count,
            "unread_count": unread_count,
            "has_more": has_more,
            "next_before_epoch_ms": next_before_epoch_ms,
        }

    async def async_mark_read(
        self,
        user_key: str,
        *,
        event_ids: list[str] | None = None,
        mark_all: bool = False,
        is_read: bool = True,
        visible_ids: set[str] | None = None,
    ) -> int:
        target_ids = {eid.strip() for eid in (event_ids or ()) if isinstance(eid, str) and eid.strip()}
        if not mark_all and not target_ids:
            return 0

        updated = 0
        updated_ids: list[str] = []
        now_ms = _now_ms()
        async with self._lock:
            for entry in self._entries:
                if user_key in entry.dismissed_by or self._is_expired(entry.triggered_at_epoch_ms, now_ms):
                    continue
                if visible_ids is not None and entry.event_id not in visible_ids:
                    continue
                if not mark_all and entry.event_id not in target_ids:
                    continue

                if is_read:
                    if user_key not in entry.read_by:
                        entry.read_by.add(user_key)
                        updated += 1
                        updated_ids.append(entry.event_id)
                else:
                    if user_key in entry.read_by:
                        entry.read_by.discard(user_key)
                        updated += 1
                        updated_ids.append(entry.event_id)

            if updated > 0:
                await self._async_save_locked()

        if updated > 0:
            self._fire_history_event(
                {
                    "action": "read_updated",
                    "user_key": user_key,
                    "event_ids": updated_ids,
                    "is_read": bool(is_read),
                    "mark_all": bool(mark_all),
                    "updated_at": now_ms,
                }
            )
        return updated

    async def async_delete(
        self,
        user_key: str,
        *,
        event_ids: list[str] | None = None,
        clear_read: bool = False,
        clear_all: bool = False,
        is_admin: bool = False,
        dismiss_persistent: bool = False,
        visible_ids: set[str] | None = None,
    ) -> int:
        target_ids = {eid.strip() for eid in (event_ids or ()) if isinstance(eid, str) and eid.strip()}
        if not clear_read and not clear_all and not target_ids:
            return 0

        deleted = 0
        deleted_ids: list[str] = []
        persistent_ids_to_dismiss: list[str] = []
        now_ms = _now_ms()
        async with self._lock:
            for entry in self._entries:
                if user_key in entry.dismissed_by or self._is_expired(entry.triggered_at_epoch_ms, now_ms):
                    continue
                if visible_ids is not None and entry.event_id not in visible_ids:
                    continue

                matched = False
                if clear_all:
                    matched = True
                elif clear_read:
                    matched = user_key in entry.read_by
                else:
                    matched = entry.event_id in target_ids

                if not matched:
                    continue

                entry.dismissed_by.add(user_key)
                deleted += 1
                deleted_ids.append(entry.event_id)
                if is_admin and dismiss_persistent and entry.persistent_notification_id:
                    persistent_ids_to_dismiss.append(entry.persistent_notification_id)

            if deleted > 0:
                await self._async_save_locked()

        for pn_id in persistent_ids_to_dismiss:
            services = getattr(self._hass, "services", None)
            if services is not None and hasattr(services, "async_call"):
                try:
                    await services.async_call(
                        "persistent_notification",
                        "dismiss",
                        {"notification_id": pn_id},
                    )
                except Exception:
                    pass

        if deleted > 0:
            self._fire_history_event(
                {
                    "action": "deleted",
                    "user_key": user_key,
                    "event_ids": deleted_ids,
                    "clear_read": bool(clear_read),
                    "clear_all": bool(clear_all),
                    "updated_at": now_ms,
                }
            )
        return deleted
