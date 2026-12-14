"""Monitor Home Assistant automation & script execution errors for `control_failed` push alerts."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import logging
import re
import time
from typing import TYPE_CHECKING, Any, Callable

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.event import async_call_later

from ..const import (
    DOMAIN,
    PUSH_CONTROL_FAILURE_MANUAL_INTENT_TTL_SECONDS,
    PUSH_CONTROL_FAILURE_SCENARIO_DEDUP_SECONDS,
    PUSH_SERVICE_SEND,
    UNASSIGNED_AREA_ID,
)
from .models import build_push_user_key

if TYPE_CHECKING:
    from .alert_engine import PushAlertEngine

_LOGGER = logging.getLogger(__name__)

_WATCHED_HA_LOGGERS: tuple[str, ...] = (
    "homeassistant.components.automation",
    "homeassistant.components.script",
    "homeassistant.helpers.script",
)

_ENTITY_ID_PAREN_RE = re.compile(r"\s*\(\s*[a-z][a-z0-9_]*\.[a-z0-9_]+\s*\)")
_RAW_ENTITY_ID_RE = re.compile(r"\b(?:automation|script|scene)\.[a-z0-9_]+\b", re.IGNORECASE)
_TRACE_LOG_ENTITY_RE = re.compile(r"\b((?:automation|script)\.[a-z0-9_]+)\b", re.IGNORECASE)


def classify_error_reason(raw_message: str | None) -> str:
    """Normalize a raw Home Assistant error string into one of 5 user-friendly reason codes."""
    msg = str(raw_message or "").strip().lower()
    if not msg:
        return "execution_error"
    if any(
        tok in msg
        for tok in ("unavailable", "offline", "not connected", "unreachable")
    ):
        return "device_offline"
    if any(
        tok in msg
        for tok in ("timeout", "timed out", "no response", "did not respond")
    ):
        return "no_response"
    if any(
        tok in msg
        for tok in ("unauthorized", "permission", "forbidden")
    ):
        return "permission_denied"
    if any(
        tok in msg
        for tok in ("service not found", "unable to find service", "not found")
    ):
        return "service_not_found"
    return "execution_error"


def sanitize_entity_name(raw_name: str, fallback: str = "") -> str:
    """Remove raw entity IDs from user-facing names/messages."""
    text = str(raw_name or "").strip()
    if not text:
        return fallback
    cleaned = _ENTITY_ID_PAREN_RE.sub("", text).strip()
    if "." in cleaned and " " not in cleaned and cleaned.split(".", 1)[0].isidentifier():
        return fallback or cleaned.split(".", 1)[1].replace("_", " ").strip().title()
    return cleaned or fallback


@dataclass(slots=True)
class _ManualTriggerIntent:
    user_key: str
    device_id: str | None
    expires_at: float


class ManualTriggerIntentRegistry:
    """Short-lived TTL map linking manual app script/scene runs to the triggering Family/HA user."""

    def __init__(self) -> None:
        self._intents: dict[str, _ManualTriggerIntent] = {}

    def register_intent(
        self,
        entity_id: str,
        user_key: str,
        device_id: str | None = None,
        *,
        ttl_seconds: float = PUSH_CONTROL_FAILURE_MANUAL_INTENT_TTL_SECONDS,
    ) -> None:
        clean_entity = str(entity_id or "").strip().lower()
        clean_user = str(user_key or "").strip()
        if not clean_entity or not clean_user:
            return
        now = time.time()
        self._prune_expired(now)
        self._intents[clean_entity] = _ManualTriggerIntent(
            user_key=clean_user,
            device_id=device_id.strip() if isinstance(device_id, str) and device_id.strip() else None,
            expires_at=now + max(1.0, float(ttl_seconds)),
        )

    def lookup_active_intent(self, entity_id: str) -> _ManualTriggerIntent | None:
        clean_entity = str(entity_id or "").strip().lower()
        if not clean_entity:
            return None
        now = time.time()
        self._prune_expired(now)
        return self._intents.get(clean_entity)

    def resolve_initiator(
        self,
        entity_id: str,
        ha_user_id: str | None,
    ) -> tuple[bool, str | None, str | None]:
        """Return `(is_manual, user_key, source_device_id)`."""
        intent = self.lookup_active_intent(entity_id)
        if intent is not None:
            return True, intent.user_key, intent.device_id
        clean_ha_uid = str(ha_user_id or "").strip() if ha_user_id else ""
        if clean_ha_uid:
            return True, build_push_user_key(clean_ha_uid, None), None
        return False, None, None

    def clear(self) -> None:
        self._intents.clear()

    def _prune_expired(self, now: float) -> None:
        expired = [k for k, v in self._intents.items() if v.expires_at <= now]
        for k in expired:
            self._intents.pop(k, None)


@dataclass(slots=True)
class FailedStepSummary:
    """Normalized summary of one failed action step inside an automation/script run."""

    ha_device_id: str
    entity_id: str
    device_name: str
    area_id: str
    room_name: str
    reason_code: str

    def to_dict(self) -> dict[str, str]:
        return {
            "ha_device_id": self.ha_device_id,
            "entity_id": self.entity_id,
            "device_name": self.device_name,
            "area_id": self.area_id,
            "room_name": self.room_name,
            "reason_code": self.reason_code,
        }


class _HaScriptErrorLogHandler(logging.Handler):
    """Lightweight logging fallback capturing script/automation errors when traces are off."""

    def __init__(self, monitor: ControlFailureMonitor) -> None:
        super().__init__(level=logging.WARNING)
        self._monitor = monitor

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg or "")
        lower = msg.lower()
        is_continue_on_error = "continuing execution after error" in lower
        if record.levelno < logging.ERROR and not is_continue_on_error:
            return
        if (
            DOMAIN in lower
            or "hina_companion" in lower
            or PUSH_SERVICE_SEND in lower
        ):
            return
        self._monitor._on_log_error(record.name, msg)


class ControlFailureMonitor:
    """Inspects HA script/automation traces and fallback logs to dispatch `control_failed` pushes."""

    def __init__(self, hass: HomeAssistant, engine: PushAlertEngine) -> None:
        self._hass = hass
        self._engine = engine
        self.intent_registry = ManualTriggerIntentRegistry()
        self._unsub_listeners: list[Callable[[], None]] = []
        self._log_handler: _HaScriptErrorLogHandler | None = None
        self._processed_run_ids: deque[tuple[str, str]] = deque(maxlen=500)
        self._processed_run_id_set: set[tuple[str, str]] = set()
        self._recent_trace_reported_entities: dict[str, float] = {}
        self._recent_contexts: dict[str, tuple[str | None, float]] = {}
        self._pending_timers: dict[str, Callable[[], None]] = {}
        self._log_debouncers: dict[str, Callable[[], None]] = {}

    def register_manual_intent(
        self,
        entity_id: str,
        user_key: str,
        device_id: str | None = None,
    ) -> None:
        self.intent_registry.register_intent(entity_id, user_key, device_id)

    def start(self) -> None:
        if not self._unsub_listeners:
            self._unsub_listeners.append(
                self._hass.bus.async_listen(
                    "automation_triggered",
                    self._handle_scenario_triggered,
                )
            )
            self._unsub_listeners.append(
                self._hass.bus.async_listen(
                    "script_started",
                    self._handle_scenario_triggered,
                )
            )
            self._unsub_listeners.append(
                self._hass.bus.async_listen(
                    EVENT_STATE_CHANGED,
                    self._handle_state_changed,
                )
            )
        if self._log_handler is None:
            handler = _HaScriptErrorLogHandler(self)
            for logger_name in _WATCHED_HA_LOGGERS:
                logging.getLogger(logger_name).addHandler(handler)
            self._log_handler = handler

    def stop(self) -> None:
        for unsub in self._unsub_listeners:
            try:
                unsub()
            except Exception:
                pass
        self._unsub_listeners.clear()

        if self._log_handler is not None:
            for logger_name in _WATCHED_HA_LOGGERS:
                logging.getLogger(logger_name).removeHandler(self._log_handler)
            self._log_handler = None

        for cancel in list(self._pending_timers.values()):
            cancel()
        self._pending_timers.clear()
        for cancel in list(self._log_debouncers.values()):
            cancel()
        self._log_debouncers.clear()
        self._recent_contexts.clear()
        self._recent_trace_reported_entities.clear()
        self._processed_run_ids.clear()
        self._processed_run_id_set.clear()
        self.intent_registry.clear()

    @callback
    def _handle_scenario_triggered(self, event: Event) -> None:
        data = event.data or {}
        entity_id = str(data.get("entity_id") or "").strip()
        if not entity_id or "." not in entity_id:
            return
        ctx = getattr(event, "context", None)
        ha_user_id = getattr(ctx, "user_id", None) if ctx is not None else None
        self._recent_contexts[entity_id] = (
            str(ha_user_id).strip() if ha_user_id else None,
            time.time(),
        )
        self._schedule_trace_inspection(entity_id, delay_seconds=1.5)

    @callback
    def _handle_state_changed(self, event: Event) -> None:
        data = event.data or {}
        entity_id = str(data.get("entity_id") or "").strip()
        if not entity_id.startswith(("automation.", "script.")):
            return
        old_state = data.get("old_state")
        new_state = data.get("new_state")
        if old_state is None or new_state is None:
            return
        old_attrs = getattr(old_state, "attributes", {}) or {}
        new_attrs = getattr(new_state, "attributes", {}) or {}
        try:
            old_current = int(old_attrs.get("current", 0) or 0)
            new_current = int(new_attrs.get("current", 0) or 0)
        except (TypeError, ValueError):
            return
        if old_current > 0 and new_current == 0:
            self._cancel_pending_timer(entity_id)
            self._hass.async_create_task(self.async_inspect_latest_trace(entity_id))

    def _schedule_trace_inspection(self, entity_id: str, *, delay_seconds: float) -> None:
        self._cancel_pending_timer(entity_id)

        @callback
        def _on_timer(_now: Any) -> None:
            self._pending_timers.pop(entity_id, None)
            self._hass.async_create_task(self.async_inspect_latest_trace(entity_id))

        self._pending_timers[entity_id] = async_call_later(
            self._hass,
            delay_seconds,
            _on_timer,
        )

    def _cancel_pending_timer(self, entity_id: str) -> None:
        cancel = self._pending_timers.pop(entity_id, None)
        if cancel is not None:
            cancel()

    def _mark_run_processed(self, run_key: tuple[str, str]) -> None:
        if run_key in self._processed_run_id_set:
            return
        if len(self._processed_run_ids) == self._processed_run_ids.maxlen:
            oldest = self._processed_run_ids.popleft()
            self._processed_run_id_set.discard(oldest)
        self._processed_run_ids.append(run_key)
        self._processed_run_id_set.add(run_key)

    def _resolve_trace_item_keys(self, entity_id: str) -> list[str]:
        domain, _, obj_id = entity_id.partition(".")
        keys: list[str] = []
        if domain == "automation":
            st = self._hass.states.get(entity_id)
            attrs = getattr(st, "attributes", {}) or {} if st is not None else {}
            attr_id = str(attrs.get("id") or "").strip()
            if attr_id:
                keys.append(f"automation.{attr_id}")
            try:
                ent_reg = er.async_get(self._hass)
                ent_entry = ent_reg.async_get(entity_id) if ent_reg else None
                if ent_entry is not None and getattr(ent_entry, "unique_id", None):
                    uid = str(ent_entry.unique_id).strip()
                    if uid and f"automation.{uid}" not in keys:
                        keys.append(f"automation.{uid}")
            except Exception:
                pass
        if entity_id not in keys:
            keys.append(entity_id)
        if domain == "script" and f"script.{obj_id}" not in keys:
            keys.append(f"script.{obj_id}")
        return keys

    def _extract_trace_payload(self, trace_obj: Any) -> dict[str, Any]:
        if isinstance(trace_obj, dict):
            return trace_obj
        for method_name in ("as_extended_dict", "as_dict"):
            fn = getattr(trace_obj, method_name, None)
            if callable(fn):
                try:
                    data = fn()
                    if isinstance(data, dict):
                        return data
                except Exception:
                    pass
        raw_trace = getattr(trace_obj, "_trace", None)
        raw_config = getattr(trace_obj, "_config", None)
        ctx = getattr(trace_obj, "context", None)
        return {
            "run_id": getattr(trace_obj, "run_id", ""),
            "trace": raw_trace if isinstance(raw_trace, dict) else {},
            "config": raw_config if isinstance(raw_config, dict) else {},
            "context": {"user_id": getattr(ctx, "user_id", None)} if ctx is not None else {},
            "script_execution": getattr(trace_obj, "_script_execution", None),
            "error": getattr(trace_obj, "_error", None),
        }

    def _extract_step_config(self, config: Any, path: str) -> dict[str, Any]:
        if not isinstance(config, dict) or not path:
            return {}
        cur: Any = config
        parts = [p for p in str(path).split("/") if p != ""]
        for idx, segment in enumerate(parts):
            if isinstance(cur, dict):
                if segment in cur:
                    cur = cur[segment]
                elif segment == "action" and "actions" in cur:
                    cur = cur["actions"]
                elif segment == "actions" and "action" in cur:
                    cur = cur["action"]
                else:
                    return {}
            elif isinstance(cur, list):
                try:
                    pos = int(segment)
                except ValueError:
                    return {}
                if 0 <= pos < len(cur):
                    cur = cur[pos]
                else:
                    return {}
            else:
                return {}
            # In HA trace paths, `sequence/0` or `action/0` lands directly on the dict step
            if idx == len(parts) - 1 and isinstance(cur, dict):
                return cur
        return cur if isinstance(cur, dict) else {}

    def _is_ignored_send_push_step(self, step_cfg: dict[str, Any]) -> bool:
        action = str(step_cfg.get("action") or step_cfg.get("service") or "").strip().lower()
        if not action:
            return False
        return action in {
            f"{DOMAIN}.{PUSH_SERVICE_SEND}",
            f"hina_companion.{PUSH_SERVICE_SEND}",
            f"hina_companion_dev.{PUSH_SERVICE_SEND}",
        }

    def _extract_step_targets(
        self,
        step_cfg: dict[str, Any],
        step_dict: dict[str, Any],
    ) -> tuple[list[str], list[str], list[str]]:
        entity_ids: list[str] = []
        device_ids: list[str] = []
        area_ids: list[str] = []

        def _add_str_or_list(raw: Any, dest: list[str]) -> None:
            if isinstance(raw, str) and raw.strip():
                if raw.strip() not in dest:
                    dest.append(raw.strip())
            elif isinstance(raw, (list, tuple)):
                for item in raw:
                    if isinstance(item, str) and item.strip() and item.strip() not in dest:
                        dest.append(item.strip())

        for source in (
            step_cfg.get("target"),
            step_cfg.get("data"),
            step_cfg.get("service_data"),
            step_cfg,
            step_dict.get("variables") if isinstance(step_dict.get("variables"), dict) else None,
        ):
            if not isinstance(source, dict):
                continue
            _add_str_or_list(source.get("entity_id"), entity_ids)
            _add_str_or_list(source.get("device_id"), device_ids)
            _add_str_or_list(source.get("area_id"), area_ids)
        return entity_ids, device_ids, area_ids

    def _resolve_target_summary(
        self,
        *,
        entity_ids: list[str],
        device_ids: list[str],
        area_ids: list[str],
        reason_code: str,
        scenario_name: str,
    ) -> list[FailedStepSummary]:
        summaries: list[FailedStepSummary] = []
        try:
            ent_reg = er.async_get(self._hass)
            dev_reg = dr.async_get(self._hass)
            area_reg = ar.async_get(self._hass)
        except Exception:
            ent_reg = dev_reg = area_reg = None

        def _area_name(aid: str) -> str:
            if not aid or aid == UNASSIGNED_AREA_ID or area_reg is None:
                return ""
            try:
                entry = area_reg.async_get_area(aid)
                return str(entry.name) if entry is not None and entry.name else ""
            except Exception:
                return ""

        for eid in entity_ids:
            ha_dev_id = ""
            area_id = ""
            st = self._hass.states.get(eid)
            attrs = getattr(st, "attributes", {}) or {} if st is not None else {}
            dev_name = str(attrs.get("friendly_name") or "").strip()
            if ent_reg is not None:
                ent_entry = ent_reg.async_get(eid)
                if ent_entry is not None:
                    if getattr(ent_entry, "area_id", None):
                        area_id = str(ent_entry.area_id)
                    if getattr(ent_entry, "device_id", None):
                        ha_dev_id = str(ent_entry.device_id)
                        if dev_reg is not None:
                            dev_entry = dev_reg.async_get(ha_dev_id)
                            if dev_entry is not None:
                                dev_name = (
                                    getattr(dev_entry, "name_by_user", None)
                                    or getattr(dev_entry, "name", None)
                                    or dev_name
                                )
                                if not area_id and getattr(dev_entry, "area_id", None):
                                    area_id = str(dev_entry.area_id)
            if not area_id and area_ids:
                area_id = area_ids[0]
            summaries.append(
                FailedStepSummary(
                    ha_device_id=ha_dev_id,
                    entity_id=eid,
                    device_name=sanitize_entity_name(dev_name, fallback=eid.split(".", 1)[-1].replace("_", " ").title()),
                    area_id=area_id,
                    room_name=_area_name(area_id),
                    reason_code=reason_code,
                )
            )

        if not summaries and device_ids:
            for did in device_ids:
                dev_name = ""
                area_id = area_ids[0] if area_ids else ""
                if dev_reg is not None:
                    dev_entry = dev_reg.async_get(did)
                    if dev_entry is not None:
                        dev_name = str(
                            getattr(dev_entry, "name_by_user", None)
                            or getattr(dev_entry, "name", None)
                            or ""
                        )
                        if not area_id and getattr(dev_entry, "area_id", None):
                            area_id = str(dev_entry.area_id)
                summaries.append(
                    FailedStepSummary(
                        ha_device_id=did,
                        entity_id="",
                        device_name=sanitize_entity_name(dev_name, fallback=scenario_name),
                        area_id=area_id,
                        room_name=_area_name(area_id),
                        reason_code=reason_code,
                    )
                )

        if not summaries and area_ids:
            for aid in area_ids:
                rname = _area_name(aid)
                summaries.append(
                    FailedStepSummary(
                        ha_device_id="",
                        entity_id="",
                        device_name=rname or scenario_name,
                        area_id=aid,
                        room_name=rname,
                        reason_code=reason_code,
                    )
                )

        if not summaries:
            summaries.append(
                FailedStepSummary(
                    ha_device_id="",
                    entity_id="",
                    device_name="",
                    area_id="",
                    room_name="",
                    reason_code=reason_code,
                )
            )
        return summaries

    def _resolve_scenario_name(self, entity_id: str) -> str:
        st = self._hass.states.get(entity_id)
        attrs = getattr(st, "attributes", {}) or {} if st is not None else {}
        friendly = str(attrs.get("friendly_name") or "").strip()
        if friendly:
            return sanitize_entity_name(friendly, fallback=entity_id)
        return entity_id.split(".", 1)[-1].replace("_", " ").strip().title()

    async def async_inspect_latest_trace(self, entity_id: str) -> bool:
        """Inspect HA Trace Store for the latest run of `entity_id` and dispatch errors."""
        trace_store = self._hass.data.get("trace")
        if not isinstance(trace_store, dict):
            return False

        item_keys = self._resolve_trace_item_keys(entity_id)
        matched_item_key = ""
        trace_bucket: Any = None
        for key in item_keys:
            bucket = trace_store.get(key)
            if isinstance(bucket, dict) and bucket:
                matched_item_key = key
                trace_bucket = bucket
                break
        if trace_bucket is None:
            return False

        traces = list(trace_bucket.values())
        if not traces:
            return False

        scenario_name = self._resolve_scenario_name(entity_id)
        domain = entity_id.split(".", 1)[0].lower()
        failure_kind = "automation_run" if domain == "automation" else "script_run"

        dispatched = False
        for trace_obj in reversed(traces):
            trace_dict = self._extract_trace_payload(trace_obj)
            run_id = str(trace_dict.get("run_id") or getattr(trace_obj, "run_id", "") or "").strip()
            if not run_id:
                continue
            run_key = (matched_item_key, run_id)
            if run_key in self._processed_run_id_set:
                continue

            config = trace_dict.get("config") or {}
            trace_steps = trace_dict.get("trace") or {}
            collected_items: list[FailedStepSummary] = []
            skipped_ignored_step = False

            if isinstance(trace_steps, dict):
                for path, entries in trace_steps.items():
                    if not entries:
                        continue
                    for step in entries:
                        if isinstance(step, dict):
                            raw_error = step.get("error")
                            step_dict = step
                        else:
                            raw_error = getattr(step, "_error", None) or getattr(step, "error", None)
                            step_dict = step.as_dict() if hasattr(step, "as_dict") else {}
                        if not raw_error:
                            continue
                        step_cfg = self._extract_step_config(config, str(path))
                        if self._is_ignored_send_push_step(step_cfg):
                            skipped_ignored_step = True
                            continue
                        reason_code = classify_error_reason(str(raw_error))
                        eids, dids, aids = self._extract_step_targets(step_cfg, step_dict)
                        collected_items.extend(
                            self._resolve_target_summary(
                                entity_ids=eids,
                                device_ids=dids,
                                area_ids=aids,
                                reason_code=reason_code,
                                scenario_name=scenario_name,
                            )
                        )

            top_error = trace_dict.get("error")
            script_execution = str(trace_dict.get("script_execution") or "").strip().lower()
            if (
                not collected_items
                and not skipped_ignored_step
                and (top_error or script_execution == "error")
            ):
                collected_items.append(
                    FailedStepSummary(
                        ha_device_id="",
                        entity_id="",
                        device_name="",
                        area_id="",
                        room_name="",
                        reason_code=classify_error_reason(str(top_error or "execution error")),
                    )
                )

            self._mark_run_processed(run_key)
            if not collected_items:
                # Only inspect the latest unprocessed run
                break

            ctx_dict = trace_dict.get("context") if isinstance(trace_dict.get("context"), dict) else {}
            ctx_user_id = ctx_dict.get("user_id")
            if not ctx_user_id:
                recent = self._recent_contexts.get(entity_id)
                if recent is not None and (time.time() - recent[1]) < 60.0:
                    ctx_user_id = recent[0]

            is_manual, initiator_user_key, source_device_id = self.intent_registry.resolve_initiator(
                entity_id,
                str(ctx_user_id) if ctx_user_id else None,
            )
            self._recent_trace_reported_entities[entity_id] = time.time()

            primary_reason = collected_items[0].reason_code
            first_with_area = next((it for it in collected_items if it.area_id), collected_items[0])
            await self._engine.async_dispatch_control_failure(
                failure_kind=failure_kind,
                reason_code=primary_reason,
                target_entity_id=entity_id,
                ha_device_id=first_with_area.ha_device_id if len(collected_items) == 1 else "",
                target_name=scenario_name,
                room_name=first_with_area.room_name if len(collected_items) == 1 else "",
                area_id=first_with_area.area_id,
                failed_items=[it.to_dict() for it in collected_items],
                is_manual=is_manual,
                initiator_user_key=initiator_user_key,
                source_device_id=source_device_id,
            )
            dispatched = True
            break

        return dispatched

    def _schedule_threadsafe(self, fn: Callable[[], None]) -> None:
        try:
            asyncio.get_running_loop()
            fn()
            return
        except RuntimeError:
            pass
        loop = getattr(self._hass, "loop", None)
        if loop is not None and hasattr(loop, "call_soon_threadsafe"):
            try:
                loop.call_soon_threadsafe(fn)
                return
            except Exception:
                pass
        fn()

    def _on_log_error(self, logger_name: str, message: str) -> None:
        match = _TRACE_LOG_ENTITY_RE.search(message)
        entity_id = match.group(1).lower() if match else ""
        if not entity_id:
            if "automation" in logger_name:
                entity_id = "automation.background"
            else:
                entity_id = "script.background"
        reason_code = classify_error_reason(message)

        def _schedule() -> None:
            old_cancel = self._log_debouncers.pop(entity_id, None)
            if old_cancel is not None:
                old_cancel()

            @callback
            def _on_debounced(_now: Any) -> None:
                self._log_debouncers.pop(entity_id, None)
                self._hass.async_create_task(
                    self._async_dispatch_log_fallback(entity_id, reason_code, message)
                )

            self._log_debouncers[entity_id] = async_call_later(
                self._hass,
                1.5,
                _on_debounced,
            )

        self._schedule_threadsafe(_schedule)

    async def _async_dispatch_log_fallback(
        self,
        entity_id: str,
        reason_code: str,
        raw_message: str,
    ) -> None:
        now = time.time()
        last_trace_at = self._recent_trace_reported_entities.get(entity_id, 0.0)
        if (now - last_trace_at) < PUSH_CONTROL_FAILURE_SCENARIO_DEDUP_SECONDS:
            return
        if entity_id not in ("automation.background", "script.background"):
            if await self.async_inspect_latest_trace(entity_id):
                return

        domain = entity_id.split(".", 1)[0].lower()
        failure_kind = "automation_run" if domain == "automation" else "script_run"
        scenario_name = (
            self._resolve_scenario_name(entity_id)
            if entity_id not in ("automation.background", "script.background")
            else ("Tự động hóa" if domain == "automation" else "Kịch bản")
        )
        recent = self._recent_contexts.get(entity_id)
        ctx_user_id = recent[0] if recent and (now - recent[1]) < 60.0 else None
        is_manual, initiator_user_key, source_device_id = self.intent_registry.resolve_initiator(
            entity_id,
            ctx_user_id,
        )
        await self._engine.async_dispatch_control_failure(
            failure_kind=failure_kind,
            reason_code=reason_code,
            target_entity_id="" if entity_id.endswith(".background") else entity_id,
            target_name=sanitize_entity_name(scenario_name),
            failed_items=[
                {
                    "ha_device_id": "",
                    "entity_id": "",
                    "device_name": "",
                    "area_id": "",
                    "room_name": "",
                    "reason_code": reason_code,
                }
            ],
            is_manual=is_manual,
            initiator_user_key=initiator_user_key,
            source_device_id=source_device_id,
        )
