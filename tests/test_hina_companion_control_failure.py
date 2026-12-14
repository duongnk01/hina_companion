"""Unit tests for Home Assistant `control_failed` push reporting & trace monitoring."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
import sys
import tempfile
import time
import unittest
from typing import Any

COMPONENT_ROOT = Path(__file__).resolve().parents[1]
if str(COMPONENT_ROOT) not in sys.path:
    sys.path.insert(0, str(COMPONENT_ROOT))

from tests.ha_test_harness import (  # noqa: E402
    ConfigEntry,
    HomeAssistant,
    async_setup_entry,
    async_unload_entry,
    dispatch_ws,
)
from homeassistant.components.websocket_api import ActiveConnection  # noqa: E402
from homeassistant.helpers import (  # noqa: E402
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from custom_components.hina_companion.const import DOMAIN  # noqa: E402
from custom_components.hina_companion.push.fcm_client import FcmSendResult  # noqa: E402
from custom_components.hina_companion.push.models import FcmServiceAccountConfig  # noqa: E402
from custom_components.hina_companion.push.store import PushStoreManager  # noqa: E402


class _FakeFcmClient:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def async_send_data_message(
        self,
        config: Any,
        *,
        fcm_token: str,
        data: dict[str, Any],
        high_priority: bool = True,
        ttl_seconds: int = 300,
        platform: str = "android",
        locale: str = "vi",
        apns_title: str | None = None,
        apns_body: str | None = None,
    ) -> FcmSendResult:
        self.sent.append(
            {
                "token": fcm_token,
                "data": dict(data),
                "high_priority": high_priority,
                "platform": platform,
                "locale": locale,
            }
        )
        return FcmSendResult(success=True, message_id=f"msg_{len(self.sent)}")


@dataclass
class _FakeContext:
    user_id: str | None = None


class _FakeTraceObj:
    def __init__(
        self,
        *,
        run_id: str,
        config: dict[str, Any],
        trace: dict[str, list[dict[str, Any]]],
        script_execution: str = "finished",
        error: str | None = None,
        user_id: str | None = None,
    ) -> None:
        self.run_id = run_id
        self._config = config
        self._trace = trace
        self._script_execution = script_execution
        self._error = error
        self.context = _FakeContext(user_id=user_id)

    def as_extended_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "config": self._config,
            "trace": self._trace,
            "script_execution": self._script_execution,
            "error": self._error,
            "context": {"user_id": self.context.user_id},
        }


class TestHinaCompanionControlFailure(unittest.IsolatedAsyncioTestCase):
    """Verify `control_failed` WS commands, Trace monitoring, Family scoping, cooldown & fallback."""

    async def asyncSetUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(config_dir=self._tmp_dir.name)
        self.entry = ConfigEntry(entry_id="test_ctrl_fail_entry")
        self._msg_id = 0
        await async_setup_entry(self.hass, self.entry)

        # Swap FCM client with fake recorder
        self.fcm = _FakeFcmClient()
        self.engine = self.hass.data[DOMAIN]["push_engine"]
        self.engine._fcm_client = self.fcm
        self.store: PushStoreManager = self.hass.data[DOMAIN]["push_store"]
        self.monitor = self.hass.data[DOMAIN]["push_control_failure_monitor"]
        await self.store.async_set_config(
            FcmServiceAccountConfig(
                project_id="sora-test-project",
                client_email="bot@sora-test.iam.gserviceaccount.com",
                private_key="dummy-key",
            )
        )

        # Create areas & devices: Living Room + Bedroom
        area_reg = ar.async_get(self.hass)
        area_reg.areas["living_room"] = ar.AreaEntry(id="living_room", name="Phòng khách")
        area_reg.areas["bedroom"] = ar.AreaEntry(id="bedroom", name="Phòng ngủ")
        self.living_area_id = "living_room"
        self.bed_area_id = "bedroom"

        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        dev_living = dev_reg.async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={("zigbee", "living_light_1")},
            name="Đèn phòng khách",
            area_id=self.living_area_id,
        )
        dev_bed = dev_reg.async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={("zigbee", "bed_ac_1")},
            name="Máy lạnh phòng ngủ",
            area_id=self.bed_area_id,
        )
        dev_bed_fan = dev_reg.async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={("zigbee", "bed_fan_1")},
            name="Quạt phòng ngủ",
            area_id=self.bed_area_id,
        )
        self.living_dev_id = dev_living.id
        self.bed_dev_id = dev_bed.id
        self.bed_fan_dev_id = dev_bed_fan.id

        ent_reg.async_get_or_create(
            "light",
            "zigbee2mqtt",
            "uid_living_light",
            device_id=self.living_dev_id,
            area_id=self.living_area_id,
            suggested_entity_id="light.living_room",
        )
        ent_reg.async_get_or_create(
            "climate",
            "zigbee2mqtt",
            "uid_bed_ac",
            device_id=self.bed_dev_id,
            area_id=self.bed_area_id,
            suggested_entity_id="climate.bedroom_ac",
        )
        ent_reg.async_get_or_create(
            "fan",
            "zigbee2mqtt",
            "uid_bed_fan",
            device_id=self.bed_fan_dev_id,
            area_id=self.bed_area_id,
            suggested_entity_id="fan.bedroom_fan",
        )
        self.hass.states.async_set(
            "light.living_room", "off", {"friendly_name": "Đèn phòng khách"}
        )
        self.hass.states.async_set(
            "climate.bedroom_ac", "off", {"friendly_name": "Máy lạnh phòng ngủ"}
        )
        self.hass.states.async_set(
            "fan.bedroom_fan", "off", {"friendly_name": "Quạt phòng ngủ"}
        )

    async def asyncTearDown(self) -> None:
        await async_unload_entry(self.hass, self.entry)
        self._tmp_dir.cleanup()

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def _create_family_user(
        self,
        *,
        username: str,
        all_rooms: bool,
        allowed_area_ids: list[str],
    ) -> tuple[str, str]:
        create_acc = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": username,
                "display_name": username.title(),
                "password": "secret123",
                "enabled": True,
                "permissions": {
                    "all_rooms": all_rooms,
                    "allowed_area_ids": allowed_area_ids,
                    "modify_devices": True,
                    "manage_devices": False,
                    "modify_automations": True,
                },
            },
        )
        self.assertTrue(create_acc["success"])
        account_id = create_acc["result"]["account"]["account_id"]

        login_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/login",
                "username": username,
                "password": "secret123",
                "device_name": f"Phone {username}",
                "app_version": "2.29.0",
            },
        )
        self.assertTrue(login_res["success"])
        return account_id, login_res["result"]["sora_token"]

    async def _register_device(
        self,
        *,
        device_id: str,
        fcm_token: str,
        sora_token: str | None = None,
        ha_user_id: str = "ha_admin_1",
        alert_types: list[str] | None = None,
        cooldown_seconds: int = 300,
    ) -> None:
        msg: dict[str, Any] = {
            "id": self._next_id(),
            "type": f"{DOMAIN}/push/register",
            "device_id": device_id,
            "fcm_token": fcm_token,
            "enabled": True,
            "alert_types": alert_types if alert_types is not None else ["control_failed"],
            "cooldown_seconds": cooldown_seconds,
        }
        if sora_token:
            msg["sora_token"] = sora_token
        conn = ActiveConnection(user_id=ha_user_id)
        resp = await dispatch_ws(self.hass, msg, connection=conn)
        self.assertTrue(resp["success"], resp)

    async def test_manual_report_control_failure_user_only_bypasses_cooldown_dedups_and_respects_mute(
        self,
    ) -> None:
        _, fam_token = await self._create_family_user(
            username="minh", all_rooms=False, allowed_area_ids=[self.living_area_id]
        )
        await self._register_device(
            device_id="admin_phone", fcm_token="tok_admin", ha_user_id="ha_admin_1"
        )
        await self._register_device(
            device_id="minh_phone", fcm_token="tok_minh", sora_token=fam_token
        )

        # Minh reports a manual multi-gang failure
        resp1 = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/report_control_failure",
                "failure_kind": "device_control",
                "reason_code": "no_response",
                "ha_device_id": self.living_dev_id,
                "entity_id": "light.living_room",
                "failed_items": [
                    {"entity_id": "light.living_room", "device_name": "Nút 1", "reason_code": "no_response"},
                    {"entity_id": "light.living_room", "device_name": "Nút 2", "reason_code": "no_response"},
                ],
                "source_device_id": "minh_phone",
                "sora_token": fam_token,
            },
        )
        self.assertTrue(resp1["success"])
        self.assertTrue(resp1["result"]["sent"])
        self.assertEqual(resp1["result"]["sent_count"], 1)
        self.assertFalse(resp1["result"]["deduplicated"])
        self.assertTrue(resp1["result"]["history_recorded"])
        self.assertEqual(len(self.fcm.sent), 1)
        self.assertEqual(self.fcm.sent[0]["token"], "tok_minh")
        data = self.fcm.sent[0]["data"]
        self.assertEqual(data["error_code"], "control_failed")
        self.assertEqual(data["alert_group"], "system")
        self.assertEqual(data["alert_type"], "control_failed")
        self.assertEqual(data["severity"], "system")
        self.assertEqual(data["safety_kind"], "device_control:no_response")
        self.assertEqual(data["metric_value"], "2")
        self.assertEqual(data["metric_unit"], "Nút 1, Nút 2")
        self.assertEqual(data["action_kind"], "")

        # Immediate repeat within 3s is deduplicated
        resp_dup = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/report_control_failure",
                "failure_kind": "device_control",
                "reason_code": "no_response",
                "entity_id": "light.living_room",
                "sora_token": fam_token,
            },
        )
        self.assertTrue(resp_dup["success"])
        self.assertTrue(resp_dup["result"]["deduplicated"])
        self.assertEqual(len(self.fcm.sent), 1)

        # Simulate elapsed > 3s (still well inside 300s cooldown) -> manual push MUST still send!
        for k in list(self.engine._control_failure_dedup.keys()):
            self.engine._control_failure_dedup[k] = time.time() - 5.0

        resp2 = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/report_control_failure",
                "failure_kind": "device_control",
                "reason_code": "device_offline",
                "entity_id": "light.living_room",
                "sora_token": fam_token,
            },
        )
        self.assertTrue(resp2["success"])
        self.assertTrue(resp2["result"]["sent"])
        self.assertEqual(len(self.fcm.sent), 2)
        self.assertEqual(self.fcm.sent[1]["token"], "tok_minh")

        # Admin history must NOT contain Minh's manual failure
        admin_hist = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/push/history/list"},
            connection=ActiveConnection(user_id="ha_admin_1"),
        )
        self.assertEqual(admin_hist["result"]["total_count"], 0)
        minh_hist = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/push/history/list", "sora_token": fam_token},
        )
        self.assertEqual(minh_hist["result"]["total_count"], 2)

        # User mutes control_failed -> blocked
        await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/user_prefs_set",
                "sora_token": fam_token,
                "alert_types": ["door"],
            },
        )
        for k in list(self.engine._control_failure_dedup.keys()):
            self.engine._control_failure_dedup[k] = time.time() - 5.0
        resp_muted = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/report_control_failure",
                "failure_kind": "device_control",
                "reason_code": "no_response",
                "entity_id": "light.living_room",
                "sora_token": fam_token,
            },
        )
        self.assertTrue(resp_muted["success"])
        self.assertFalse(resp_muted["result"]["sent"])
        self.assertFalse(resp_muted["result"]["history_recorded"])
        self.assertEqual(len(self.fcm.sent), 2)

    async def test_register_manual_intent_routes_script_trace_failure_only_to_caller(self) -> None:
        _, fam_token = await self._create_family_user(
            username="lan", all_rooms=True, allowed_area_ids=[]
        )
        await self._register_device(
            device_id="admin_phone", fcm_token="tok_admin", ha_user_id="ha_admin_1"
        )
        await self._register_device(
            device_id="lan_phone", fcm_token="tok_lan", sora_token=fam_token
        )

        intent_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/register_manual_intent",
                "entity_id": "script.good_night",
                "device_id": "lan_phone",
                "sora_token": fam_token,
            },
        )
        self.assertTrue(intent_resp["success"])
        self.assertTrue(intent_resp["result"]["registered"])

        self.hass.states.async_set(
            "script.good_night", "off", {"friendly_name": "Chúc ngủ ngon"}
        )
        self.hass.data["trace"] = {
            "script.good_night": {
                "run_1": _FakeTraceObj(
                    run_id="run_1",
                    config={
                        "sequence": [
                            {
                                "action": "light.turn_off",
                                "target": {"entity_id": "light.living_room"},
                            }
                        ]
                    },
                    trace={
                        "sequence/0": [{"path": "sequence/0", "error": "Entity unavailable"}]
                    },
                    script_execution="error",
                )
            }
        }
        handled = await self.monitor.async_inspect_latest_trace("script.good_night")
        self.assertTrue(handled)
        self.assertEqual(len(self.fcm.sent), 1)
        self.assertEqual(self.fcm.sent[0]["token"], "tok_lan")
        self.assertEqual(self.fcm.sent[0]["data"]["entity_id"], "script.good_night")
        self.assertEqual(self.fcm.sent[0]["data"]["safety_kind"], "script_run:device_offline")

    async def test_background_automation_single_and_multi_room_batch_with_continue_on_error_and_scoping(
        self,
    ) -> None:
        _, token_living = await self._create_family_user(
            username="user_living", all_rooms=False, allowed_area_ids=[self.living_area_id]
        )
        _, token_bed = await self._create_family_user(
            username="user_bed", all_rooms=False, allowed_area_ids=[self.bed_area_id]
        )
        _, token_other = await self._create_family_user(
            username="user_other", all_rooms=False, allowed_area_ids=["kitchen_only"]
        )
        await self._register_device(
            device_id="admin_dev", fcm_token="tok_admin", ha_user_id="ha_admin_1"
        )
        await self._register_device(
            device_id="living_dev", fcm_token="tok_living", sora_token=token_living
        )
        await self._register_device(
            device_id="bed_dev", fcm_token="tok_bed", sora_token=token_bed
        )
        await self._register_device(
            device_id="other_dev", fcm_token="tok_other", sora_token=token_other
        )

        # Case A: 1 failed action in Living Room
        self.hass.states.async_set(
            "automation.morning_light",
            "on",
            {"id": "morning_light", "friendly_name": "Bật đèn sáng"},
        )
        self.hass.data["trace"] = {
            "automation.morning_light": {
                "run_a1": _FakeTraceObj(
                    run_id="run_a1",
                    config={
                        "actions": [
                            {
                                "action": "light.turn_on",
                                "target": {"entity_id": "light.living_room"},
                            }
                        ]
                    },
                    trace={"action/0": [{"path": "action/0", "error": "Service timed out"}]},
                    script_execution="error",
                )
            }
        }
        await self.monitor.async_inspect_latest_trace("automation.morning_light")
        tokens_a = {m["token"] for m in self.fcm.sent}
        self.assertEqual(tokens_a, {"tok_admin", "tok_living"})

        # Case B: 3 failed actions across Living Room (1) + Bedroom (2) with continue_on_error: true
        self.fcm.sent.clear()
        self.hass.states.async_set(
            "automation.bedtime_routine",
            "on",
            {"id": "bedtime_routine", "friendly_name": "Ngủ ngon"},
        )
        self.hass.data["trace"] = {
            "automation.bedtime_routine": {
                "run_b1": _FakeTraceObj(
                    run_id="run_b1",
                    config={
                        "actions": [
                            {"action": "light.turn_off", "target": {"entity_id": "light.living_room"}},
                            {"action": "climate.turn_off", "target": {"entity_id": "climate.bedroom_ac"}},
                            {"action": "fan.turn_off", "target": {"entity_id": "fan.bedroom_fan"}},
                        ]
                    },
                    trace={
                        "action/0": [{"path": "action/0", "error": "Entity unavailable"}],
                        "action/1": [{"path": "action/1", "error": "Timed out waiting for response"}],
                        "action/2": [{"path": "action/2", "error": "Device offline"}],
                    },
                    script_execution="finished",
                )
            }
        }
        await self.monitor.async_inspect_latest_trace("automation.bedtime_routine")

        # 1 push per allowed user (Admin, Living, Bed) — NOT Other
        by_token = {m["token"]: m["data"] for m in self.fcm.sent}
        self.assertEqual(set(by_token.keys()), {"tok_admin", "tok_living", "tok_bed"})
        self.assertEqual(by_token["tok_admin"]["metric_value"], "3")
        self.assertIn("Đèn phòng khách", by_token["tok_admin"]["metric_unit"])
        self.assertIn("Máy lạnh phòng ngủ", by_token["tok_admin"]["metric_unit"])
        self.assertIn("Quạt phòng ngủ", by_token["tok_admin"]["metric_unit"])

        # Family with Bedroom only sees ONLY Bedroom devices, NOT Living Room!
        self.assertEqual(by_token["tok_bed"]["metric_value"], "2")
        self.assertIn("Máy lạnh phòng ngủ", by_token["tok_bed"]["metric_unit"])
        self.assertIn("Quạt phòng ngủ", by_token["tok_bed"]["metric_unit"])
        self.assertNotIn("Đèn phòng khách", by_token["tok_bed"]["metric_unit"])

        # History endpoint also filters scoped_items for Bedroom-only user
        bed_hist = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/push/history/list", "sora_token": token_bed},
        )
        bed_items = bed_hist["result"]["items"]
        self.assertEqual(len(bed_items), 1)
        self.assertEqual(bed_items[0]["metric_value"], "2")
        self.assertNotIn("Đèn phòng khách", bed_items[0]["metric_unit"])

    async def test_background_automation_without_room_and_cooldown_enforcement(self) -> None:
        _, token_all = await self._create_family_user(
            username="all_rooms_fam", all_rooms=True, allowed_area_ids=[]
        )
        _, token_restricted = await self._create_family_user(
            username="restricted_fam", all_rooms=False, allowed_area_ids=[self.living_area_id]
        )
        await self._register_device(
            device_id="admin_dev", fcm_token="tok_admin", ha_user_id="ha_admin_1", cooldown_seconds=300
        )
        await self._register_device(
            device_id="all_dev", fcm_token="tok_all", sora_token=token_all, cooldown_seconds=300
        )
        await self._register_device(
            device_id="rest_dev", fcm_token="tok_rest", sora_token=token_restricted, cooldown_seconds=300
        )

        self.hass.states.async_set(
            "automation.template_err",
            "on",
            {"id": "template_err", "friendly_name": "Template Check"},
        )
        self.hass.data["trace"] = {
            "automation.template_err": {
                "run_t1": _FakeTraceObj(
                    run_id="run_t1",
                    config={"actions": [{"action": "notify.mobile_app"}]},
                    trace={"action/0": [{"path": "action/0", "error": "Service not found"}]},
                    script_execution="error",
                )
            }
        }
        await self.monitor.async_inspect_latest_trace("automation.template_err")
        self.assertEqual({m["token"] for m in self.fcm.sent}, {"tok_admin", "tok_all"})

        # Second run inside 300s cooldown (even outside 5s dedup) must be suppressed by cooldown
        for k in list(self.engine._control_failure_dedup.keys()):
            self.engine._control_failure_dedup[k] = time.time() - 10.0
        self.hass.data["trace"]["automation.template_err"]["run_t2"] = _FakeTraceObj(
            run_id="run_t2",
            config={"actions": [{"action": "notify.mobile_app"}]},
            trace={"action/0": [{"path": "action/0", "error": "Service not found"}]},
            script_execution="error",
        )
        await self.monitor.async_inspect_latest_trace("automation.template_err")
        self.assertEqual(len(self.fcm.sent), 2)

    async def test_log_fallback_dedup_anti_loop_and_live_auth_revocation(self) -> None:
        acc_id, fam_token = await self._create_family_user(
            username="revoked_fam", all_rooms=True, allowed_area_ids=[]
        )
        await self._register_device(
            device_id="admin_dev", fcm_token="tok_admin", ha_user_id="ha_admin_1"
        )
        await self._register_device(
            device_id="fam_dev", fcm_token="tok_fam", sora_token=fam_token
        )

        # Anti-infinite-loop: send_push failure inside trace must be ignored
        self.hass.states.async_set(
            "automation.push_loop",
            "on",
            {"id": "push_loop", "friendly_name": "Push Loop"},
        )
        self.hass.data["trace"] = {
            "automation.push_loop": {
                "run_loop": _FakeTraceObj(
                    run_id="run_loop",
                    config={"actions": [{"action": f"{DOMAIN}.send_push"}]},
                    trace={"action/0": [{"path": "action/0", "error": "FCM error"}]},
                    script_execution="error",
                )
            }
        }
        handled_loop = await self.monitor.async_inspect_latest_trace("automation.push_loop")
        self.assertFalse(handled_loop)
        self.assertEqual(len(self.fcm.sent), 0)

        # Disable Sora account live -> family user must NOT receive fallback log failure
        await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/update",
                "account_id": acc_id,
                "enabled": False,
            },
        )
        logger = logging.getLogger("homeassistant.helpers.script")
        logger.error("Error executing script script.no_trace_script: Device is unavailable")
        # Fire scheduled debounce timer
        self.assertTrue(self.hass._scheduled_timers)
        _, cb = self.hass._scheduled_timers.pop()
        cb(None)
        await asyncio.sleep(0.05)

        self.assertEqual(len(self.fcm.sent), 1)
        self.assertEqual(self.fcm.sent[0]["token"], "tok_admin")

        # Dedup check: if trace already reported script.no_trace_script, log fallback skips it
        self.fcm.sent.clear()
        self.monitor._recent_trace_reported_entities["script.no_trace_script"] = time.time()
        await self.monitor._async_dispatch_log_fallback(
            "script.no_trace_script", "device_offline", "Device is unavailable"
        )
        self.assertEqual(len(self.fcm.sent), 0)

    async def test_family_token_accepted_by_control_failure_and_history_endpoints(self) -> None:
        """Neutral family_token works for control failure reporting, manual intent, and push history."""
        _, fam_token = await self._create_family_user(
            username="cf_family", all_rooms=True, allowed_area_ids=[]
        )
        reg = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/register",
                "device_id": "cf_ios_dev",
                "fcm_token": "tok_cf_ios",
                "platform": "ios",
                "family_token": fam_token,
            },
        )
        self.assertTrue(reg["success"])

        intent_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/register_manual_intent",
                "entity_id": "scene.evening",
                "device_id": "cf_ios_dev",
                "family_token": fam_token,
            },
        )
        self.assertTrue(intent_res["success"])
        self.assertTrue(intent_res["result"]["registered"])

        rep_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/report_control_failure",
                "failure_kind": "device_control",
                "reason_code": "device_offline",
                "ha_device_id": self.living_dev_id,
                "entity_id": "light.living_room",
                "device_name": "Living Light",
                "source_device_id": "cf_ios_dev",
                "family_token": fam_token,
            },
        )
        self.assertTrue(rep_res["success"])
        self.assertTrue(rep_res["result"]["sent"])

        hist = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/history/list",
                "family_token": fam_token,
            },
        )
        self.assertTrue(hist["success"])
        items = hist["result"]["items"]
        self.assertGreaterEqual(len(items), 1)
        event_id = items[0]["event_id"]

        mark_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/history/mark_read",
                "event_ids": [event_id],
                "is_read": True,
                "family_token": fam_token,
            },
        )
        self.assertTrue(mark_res["success"])
        self.assertEqual(mark_res["result"]["updated_count"], 1)

        del_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/history/delete",
                "event_ids": [event_id],
                "family_token": fam_token,
            },
        )
        self.assertTrue(del_res["success"])
        self.assertEqual(del_res["result"]["deleted_count"], 1)
