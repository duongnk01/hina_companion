"""Unit tests for Hina Companion notification history store, WS APIs, and system events."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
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
from homeassistant.core import Event, State  # noqa: E402
from homeassistant.helpers import (  # noqa: E402
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from custom_components.hina_companion.auth.models import SoraPermissions  # noqa: E402
from custom_components.hina_companion.auth.store import SoraAuthStoreManager  # noqa: E402
from custom_components.hina_companion.const import (  # noqa: E402
    DOMAIN,
    EVENT_AUTH_UPDATED,
    EVENT_HOME_CONFIG_UPDATED,
    EVENT_NOTIFICATION_HISTORY_UPDATED,
    PUSH_HISTORY_MAX_ITEMS,
    PUSH_HISTORY_STORAGE_KEY,
    PUSH_SCOPE_ALL_USERS,
    PUSH_SCOPE_ROOM_SCOPED,
)
from custom_components.hina_companion.push.alert_engine import PushAlertEngine  # noqa: E402
from custom_components.hina_companion.push.fcm_client import FcmHttpV1Client, FcmSendResult  # noqa: E402
from custom_components.hina_companion.push.history_store import (  # noqa: E402
    NotificationHistoryEntry,
    PushHistoryStoreManager,
)
from custom_components.hina_companion.push.models import (  # noqa: E402
    FcmServiceAccountConfig,
    HomePushPolicy,
)
from custom_components.hina_companion.push.store import PushStoreManager  # noqa: E402
from custom_components.hina_companion.push.system_events_collector import (  # noqa: E402
    SystemEventsCollector,
)
from custom_components.hina_companion.push.websocket import (  # noqa: E402
    WS_TYPE_PUSH_HISTORY_DELETE,
    WS_TYPE_PUSH_HISTORY_LIST,
    WS_TYPE_PUSH_HISTORY_MARK_READ,
    async_register_push_commands,
)


def _dummy_sa_json() -> str:
    return json.dumps(
        {
            "type": "service_account",
            "project_id": "sora-history-test",
            "client_email": "fcm@sora-history-test.iam.gserviceaccount.com",
            "private_key": "-----BEGIN PRIVATE KEY-----\nMIIBVwIBADANBgkqhkiG9w0BAQEF\n-----END PRIVATE KEY-----\n",
        }
    )


class _RecordingFcmClient(FcmHttpV1Client):
    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(hass)
        self.sent_messages: list[dict[str, Any]] = []

    async def async_send_data_message(
        self,
        config: FcmServiceAccountConfig,
        *,
        fcm_token: str,
        data: dict[str, str],
        high_priority: bool = True,
        ttl_seconds: int = 300,
        platform: str = "android",
        locale: str = "vi",
        apns_title: str | None = None,
        apns_body: str | None = None,
        collapse_key: str | None = None,
    ) -> FcmSendResult:
        self.sent_messages.append(
            {"token": fcm_token, "data": dict(data), "platform": platform, "locale": locale}
        )
        return FcmSendResult(success=True, message_id=f"projects/p/messages/{len(self.sent_messages)}")


class _MockServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.registered: dict[tuple[str, str], Any] = {}

    def async_register(self, domain: str, service: str, handler: Any, **kwargs: Any) -> None:
        self.registered[(domain, service)] = handler

    def async_remove(self, domain: str, service: str) -> None:
        self.registered.pop((domain, service), None)

    async def async_call(self, domain: str, service: str, service_data: dict[str, Any] | None = None) -> None:
        self.calls.append((domain, service, dict(service_data or {})))


class HinaCompanionPushHistoryTests(unittest.TestCase):
    def _create_hass(self) -> HomeAssistant:
        hass = HomeAssistant(location_name="Nha Sora", instance_id="ha-history-001")
        hass.services = _MockServices()  # type: ignore[attr-defined]
        return hass

    def test_ring_buffer_retention_dedup_and_per_user_isolation(self) -> None:
        async def _run() -> None:
            hass = self._create_hass()
            hs = PushHistoryStoreManager(hass)
            await hs.async_load()
            now_ms = int(time.time() * 1000)

            # Expired > 30 days ignored
            expired_ok = await hs.async_record(
                NotificationHistoryEntry(
                    event_id="evt_expired",
                    alert_type="door",
                    severity="security",
                    triggered_at_epoch_ms=now_ms - (31 * 24 * 60 * 60 * 1000),
                )
            )
            self.assertFalse(expired_ok)

            # Insert 205 items -> capped at 200 newest
            for idx in range(PUSH_HISTORY_MAX_ITEMS + 5):
                added = await hs.async_record(
                    NotificationHistoryEntry(
                        event_id=f"evt_{idx:03d}",
                        alert_type="temp",
                        severity="environment",
                        triggered_at_epoch_ms=now_ms - (210 - idx) * 1000,
                    ),
                    fire_event=False,
                )
                self.assertTrue(added)

            # Duplicate event_id ignored
            dup = await hs.async_record(
                NotificationHistoryEntry(
                    event_id=f"evt_{PUSH_HISTORY_MAX_ITEMS + 4:03d}",
                    alert_type="temp",
                    severity="environment",
                    triggered_at_epoch_ms=now_ms,
                )
            )
            self.assertFalse(dup)

            admin_page = hs.list_for_caller(
                user_key="ha:admin_1",
                is_admin=True,
                all_rooms=True,
                allowed_area_ids=set(),
                policy=HomePushPolicy(),
                limit=200,
            )
            self.assertEqual(admin_page["total_count"], PUSH_HISTORY_MAX_ITEMS)
            self.assertEqual(admin_page["items"][0]["event_id"], "evt_204")

            # Admin marks evt_204 read & deletes evt_203 -> Family still sees both as unread!
            await hs.async_mark_read("ha:admin_1", event_ids=["evt_204"], is_read=True)
            await hs.async_delete("ha:admin_1", event_ids=["evt_203"])

            admin_after = hs.list_for_caller(
                user_key="ha:admin_1",
                is_admin=True,
                all_rooms=True,
                allowed_area_ids=set(),
                policy=HomePushPolicy(),
                limit=5,
            )
            fam_after = hs.list_for_caller(
                user_key="sora:acc_fam",
                is_admin=False,
                all_rooms=True,
                allowed_area_ids=set(),
                policy=HomePushPolicy(),
                limit=5,
            )
            self.assertEqual(admin_after["total_count"], PUSH_HISTORY_MAX_ITEMS - 1)
            self.assertTrue(admin_after["items"][0]["is_read"])
            self.assertEqual(fam_after["total_count"], PUSH_HISTORY_MAX_ITEMS)
            self.assertEqual(fam_after["unread_count"], PUSH_HISTORY_MAX_ITEMS)
            self.assertFalse(fam_after["items"][0]["is_read"])

        asyncio.run(_run())

    def test_engine_dedups_multi_device_and_enforces_live_family_policy(self) -> None:
        async def _run() -> None:
            hass = self._create_hass()
            area_reg = ar.async_get(hass)
            area_reg.areas["living_room"] = ar.AreaEntry(id="living_room", name="Phòng khách")
            area_reg.areas["kitchen"] = ar.AreaEntry(id="kitchen", name="Nhà bếp")

            dev_reg = dr.async_get(hass)
            ent_reg = er.async_get(hass)

            dev_siren = dev_reg.async_get_or_create(identifiers={("test", "siren")}, name="Còi phòng bếp")
            dev_reg.async_update_device(dev_siren.id, area_id="kitchen")
            ent_reg.async_get_or_create(
                "siren",
                "test",
                "kitchen_siren",
                device_id=dev_siren.id,
                suggested_entity_id="siren.kitchen_siren",
                area_id="kitchen",
            )

            dev_door = dev_reg.async_get_or_create(identifiers={("test", "door")}, name="Cửa bếp")
            dev_reg.async_update_device(dev_door.id, area_id="kitchen")
            ent_reg.async_get_or_create(
                "binary_sensor",
                "test",
                "kitchen_door",
                device_id=dev_door.id,
                suggested_entity_id="binary_sensor.kitchen_door",
                area_id="kitchen",
                device_class="door",
            )

            auth_mgr = SoraAuthStoreManager(hass)
            await auth_mgr.async_load()
            fam_acc = await auth_mgr.async_create_account(
                "member",
                "Member",
                "Pass1234",
                permissions=SoraPermissions(all_rooms=False, allowed_area_ids=["living_room"]),
            )
            fam_login = await auth_mgr.async_login("member", "Pass1234", "Pixel")
            fam_token = fam_login["sora_token"]

            store = PushStoreManager(hass)
            await store.async_load()
            await store.async_set_config(
                FcmServiceAccountConfig.from_service_account_json(_dummy_sa_json(), now_ms=1000),
                verified_at=1000,
            )
            history_store = PushHistoryStoreManager(hass)
            await history_store.async_load()
            fcm = _RecordingFcmClient(hass)
            engine = PushAlertEngine(hass, store, fcm, history_store=history_store)

            hass.data[DOMAIN] = {
                "auth_manager": auth_mgr,
                "push_store": store,
                "push_history_store": history_store,
                "push_fcm_client": fcm,
                "push_engine": engine,
            }
            async_register_push_commands(hass)

            await store.async_register_device(
                device_id="admin_phone",
                device_name="Admin Phone",
                app_version="2.20.0",
                platform="android",
                fcm_token="tok_admin",
                enabled=True,
                alert_types=["siren", "door"],
                cooldown_seconds=300,
                ha_user_id="ha_admin",
            )
            await store.async_register_device(
                device_id="fam_phone",
                device_name="Fam Phone",
                app_version="2.20.0",
                platform="android",
                fcm_token="tok_fam",
                enabled=True,
                alert_types=["siren", "door"],
                cooldown_seconds=300,
                sora_account_id=fam_acc["account_id"],
                sora_session_id=fam_login["session_id"],
                all_rooms=False,
                allowed_area_ids=["living_room"],
            )

            # Siren in kitchen -> pushes to BOTH devices with same shared event_id, stored ONCE on server
            await engine.async_evaluate_state_change(
                "siren.kitchen_siren",
                State("siren.kitchen_siren", "off"),
                State("siren.kitchen_siren", "on"),
            )
            self.assertEqual(len(fcm.sent_messages), 2)
            self.assertEqual(
                fcm.sent_messages[0]["data"]["event_id"],
                fcm.sent_messages[1]["data"]["event_id"],
            )

            # Custom room-scoped door alert in kitchen
            await engine.async_send_custom_push(
                alert_type="door",
                title="Cửa bếp mở",
                body="Cửa bếp vừa mở",
                ha_device_id=dev_door.id,
                entity_id="binary_sensor.kitchen_door",
                scope=PUSH_SCOPE_ROOM_SCOPED,
            )

            # Test alert
            await engine.async_send_test_push("admin_phone")

            admin_conn = ActiveConnection("ha_admin")
            admin_resp = await dispatch_ws(
                hass,
                {"id": 1, "type": WS_TYPE_PUSH_HISTORY_LIST, "limit": 50},
                connection=admin_conn,
            )
            self.assertTrue(admin_resp["success"])
            # Admin sees: test_push, custom door, kitchen siren -> 3 items
            self.assertEqual(admin_resp["result"]["total_count"], 3)
            siren_admin = next(i for i in admin_resp["result"]["items"] if i["alert_type"] == "siren")
            self.assertTrue(siren_admin["area_access"])
            self.assertEqual(siren_admin["action_kind"], "turn_off_siren")

            # Family queries WS history -> sees ONLY siren (all_users), with area_access=False & action stripped!
            fam_resp = await dispatch_ws(
                hass,
                {"id": 2, "type": WS_TYPE_PUSH_HISTORY_LIST, "limit": 50, "sora_token": fam_token},
                connection=ActiveConnection("ha_bridge"),
            )
            self.assertTrue(fam_resp["success"])
            self.assertEqual(fam_resp["result"]["total_count"], 1)
            siren_fam = fam_resp["result"]["items"][0]
            self.assertEqual(siren_fam["alert_type"], "siren")
            self.assertFalse(siren_fam["area_access"])
            self.assertEqual(siren_fam["action_kind"], "")
            self.assertEqual(siren_fam["action_entity_id"], "")

        asyncio.run(_run())

    def test_deprecated_system_alert_types_pruned_on_load_and_rejected(self) -> None:
        async def _run() -> None:
            hass = self._create_hass()
            now_ms = int(time.time() * 1000)
            hass._storage[PUSH_HISTORY_STORAGE_KEY] = json.dumps(
                {
                    "items": [
                        {
                            "event_id": "legacy_pn_1",
                            "alert_type": "ha_persistent",
                            "severity": "system",
                            "source": "ha_system",
                            "title": "Legacy HACS",
                            "body": "Old persistent notification",
                            "triggered_at_epoch_ms": now_ms - 1000,
                            "visibility": "admin_only",
                        },
                        {
                            "event_id": "legacy_upd_1",
                            "alert_type": "ha_update",
                            "severity": "system",
                            "source": "ha_system",
                            "title": "Legacy Update",
                            "body": "Old firmware update",
                            "triggered_at_epoch_ms": now_ms - 2000,
                            "visibility": "admin_only",
                        },
                        {
                            "event_id": "keep_auth_1",
                            "alert_type": "auth_security",
                            "severity": "security",
                            "source": "ha_system",
                            "title": "Đăng nhập mới",
                            "body": "Thành viên vừa đăng nhập.",
                            "triggered_at_epoch_ms": now_ms - 3000,
                            "visibility": "user_or_admin",
                            "target_user_key": "sora:acc_1",
                        },
                    ]
                }
            )

            hs = PushHistoryStoreManager(hass)
            await hs.async_load()

            page = hs.list_for_caller(
                user_key="ha:admin_1",
                is_admin=True,
                all_rooms=True,
                allowed_area_ids=set(),
                policy=HomePushPolicy(),
                limit=50,
            )
            self.assertEqual(page["total_count"], 1)
            self.assertEqual([i["event_id"] for i in page["items"]], ["keep_auth_1"])

            persisted = json.loads(hass._storage[PUSH_HISTORY_STORAGE_KEY])["items"]
            self.assertEqual([i["event_id"] for i in persisted], ["keep_auth_1"])

            self.assertFalse(
                await hs.async_record(
                    NotificationHistoryEntry(
                        event_id="reject_pn",
                        alert_type="ha_persistent",
                        severity="system",
                        source="ha_system",
                        triggered_at_epoch_ms=now_ms,
                    )
                )
            )
            self.assertFalse(
                await hs.async_record(
                    NotificationHistoryEntry(
                        event_id="reject_upd",
                        alert_type="ha_update",
                        severity="system",
                        source="ha_system",
                        triggered_at_epoch_ms=now_ms,
                    )
                )
            )

        asyncio.run(_run())

    def test_system_events_collector_permissions_and_ws_mutations(self) -> None:
        async def _run() -> None:
            hass = self._create_hass()
            entry = ConfigEntry(domain=DOMAIN, title="Hina Companion", data={})
            hass._entries.append(entry)
            self.assertTrue(await async_setup_entry(hass, entry))

            domain_data = hass.data[DOMAIN]
            auth_mgr: SoraAuthStoreManager = domain_data["auth_manager"]
            history_store: PushHistoryStoreManager = domain_data["push_history_store"]
            push_engine = domain_data["push_engine"]
            push_engine._startup_grace_seconds = 0.0
            push_engine._offline_batch_window_seconds = 0.0

            # Prepare rooms & devices
            area_reg = ar.async_get(hass)
            area_reg.areas["living_room"] = ar.AreaEntry(id="living_room", name="Phòng khách")
            area_reg.areas["kitchen"] = ar.AreaEntry(id="kitchen", name="Nhà bếp")
            dev_reg = dr.async_get(hass)
            ent_reg = er.async_get(hass)

            dev_lock_living = dev_reg.async_get_or_create(identifiers={("test", "lock1")}, name="Khóa phòng khách")
            dev_reg.async_update_device(dev_lock_living.id, area_id="living_room")
            ent_reg.async_get_or_create(
                "sensor",
                "test",
                "lock1_bat",
                device_id=dev_lock_living.id,
                suggested_entity_id="sensor.living_lock_battery",
                area_id="living_room",
                device_class="battery",
            )
            ent_reg.async_get_or_create(
                "lock",
                "zigbee2mqtt",
                "living_front_door",
                device_id=dev_lock_living.id,
                suggested_entity_id="lock.living_front_door",
                area_id="living_room",
            )

            dev_cam_living = dev_reg.async_get_or_create(identifiers={("test", "cam1")}, name="Camera phòng khách")
            dev_reg.async_update_device(dev_cam_living.id, area_id="living_room")
            ent_reg.async_get_or_create(
                "camera",
                "rtsp",
                "living_cam",
                device_id=dev_cam_living.id,
                suggested_entity_id="camera.living_cam",
                area_id="living_room",
            )

            dev_kitchen = dev_reg.async_get_or_create(identifiers={("test", "ktemp")}, name="Cảm biến bếp")
            dev_reg.async_update_device(dev_kitchen.id, area_id="kitchen")
            ent_reg.async_get_or_create(
                "sensor",
                "test",
                "kitchen_bat",
                device_id=dev_kitchen.id,
                suggested_entity_id="sensor.kitchen_temp_battery",
                area_id="kitchen",
                device_class="battery",
            )
            ent_reg.async_get_or_create(
                "binary_sensor",
                "zigbee2mqtt",
                "kitchen_smoke",
                device_id=dev_kitchen.id,
                suggested_entity_id="binary_sensor.kitchen_smoke",
                area_id="kitchen",
                device_class="smoke",
            )

            dev_phone = dev_reg.async_get_or_create(identifiers={("mobile_app", "pixel8")}, name="Pixel 8")
            ent_reg.async_get_or_create(
                "sensor",
                "mobile_app",
                "pixel8_battery",
                device_id=dev_phone.id,
                suggested_entity_id="sensor.pixel8_battery",
                device_class="battery",
            )
            ent_reg.async_get_or_create(
                "sensor",
                "template",
                "orphan_battery",
                device_id=None,
                suggested_entity_id="sensor.orphan_battery",
                device_class="battery",
            )
            dev_lamp = dev_reg.async_get_or_create(identifiers={("hue", "lamp1")}, name="Đèn phòng khách")
            dev_reg.async_update_device(dev_lamp.id, area_id="living_room")
            ent_reg.async_get_or_create(
                "light",
                "hue",
                "living_lamp",
                device_id=dev_lamp.id,
                suggested_entity_id="light.living_lamp",
                area_id="living_room",
            )

            # Create 2 Family accounts (fam1: living_room; fam2: kitchen)
            fam1 = await auth_mgr.async_create_account(
                "fam1", "Fam One", "Pass1234",
                permissions=SoraPermissions(all_rooms=False, allowed_area_ids=["living_room"]),
            )
            fam1_tok = (await auth_mgr.async_login("fam1", "Pass1234", "Phone A"))["sora_token"]

            fam2 = await auth_mgr.async_create_account(
                "fam2", "Fam Two", "Pass1234",
                permissions=SoraPermissions(all_rooms=False, allowed_area_ids=["kitchen"]),
            )
            fam2_tok = (await auth_mgr.async_login("fam2", "Pass1234", "Phone B"))["sora_token"]

            # Track emitted history update events
            history_events: list[dict[str, Any]] = []
            hass.bus.async_listen(
                EVENT_NOTIFICATION_HISTORY_UPDATED,
                lambda ev: history_events.append(dict(ev.data or {})),
            )

            # 1. HA persistent notification & update.* -> completely ignored (Sora-first)
            hass.bus.async_fire(
                "persistent_notification_updated",
                {
                    "type": "added",
                    "notifications": {
                        "http_login": {
                            "title": "Login attempt failed",
                            "message": "Invalid login from 192.168.1.99",
                        }
                    },
                },
            )
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "update.home_assistant_core_update",
                    "old_state": State("update.home_assistant_core_update", "off"),
                    "new_state": State(
                        "update.home_assistant_core_update",
                        "on",
                        {"title": "Home Assistant Core", "latest_version": "2026.12.0"},
                    ),
                },
            )
            # 2. Mobile phone & orphan low batteries -> ignored (no mobile_app/host/orphan spam)
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "sensor.pixel8_battery",
                    "old_state": State("sensor.pixel8_battery", "20", {"device_class": "battery"}),
                    "new_state": State("sensor.pixel8_battery", "10", {"device_class": "battery"}),
                },
            )
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "sensor.orphan_battery",
                    "old_state": State("sensor.orphan_battery", "20", {"device_class": "battery"}),
                    "new_state": State("sensor.orphan_battery", "8", {"device_class": "battery"}),
                },
            )
            # 3. Non-eligible device offline (light, lock) -> does NOT schedule offline timer
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "light.living_lamp",
                    "old_state": State("light.living_lamp", "on"),
                    "new_state": State("light.living_lamp", "unavailable"),
                },
            )
            hass.states.async_set("lock.living_front_door", "unavailable")
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "lock.living_front_door",
                    "old_state": State("lock.living_front_door", "locked"),
                    "new_state": State("lock.living_front_door", "unavailable"),
                },
            )
            await asyncio.sleep(0.02)
            self.assertEqual(len(hass._scheduled_timers), 0)

            # 4. Eligible CAMERA device offline -> schedules PushAlertEngine timer (records history even without FCM)
            hass.states.async_set("camera.living_cam", "unavailable")
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "camera.living_cam",
                    "old_state": State("camera.living_cam", "idle"),
                    "new_state": State("camera.living_cam", "unavailable"),
                },
            )
            await asyncio.sleep(0.02)
            self.assertEqual(len(hass._scheduled_timers), 1)
            _delay, cam_expired_cb = hass._scheduled_timers.pop(0)
            cam_expired_cb(None)
            await asyncio.sleep(0.02)
            if hass._scheduled_timers:
                _, batch_cb = hass._scheduled_timers.pop(0)
                batch_cb(None)
                await asyncio.sleep(0.02)

            # 5. Eligible SAFETY smoke sensor offline then recovers before timer -> timer cancelled, no offline record
            hass.states.async_set("binary_sensor.kitchen_smoke", "unavailable")
            hass.states.async_set("sensor.kitchen_temp_battery", "unavailable")
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "binary_sensor.kitchen_smoke",
                    "old_state": State("binary_sensor.kitchen_smoke", "off"),
                    "new_state": State("binary_sensor.kitchen_smoke", "unavailable", {"device_class": "smoke"}),
                },
            )
            await asyncio.sleep(0.02)
            self.assertEqual(len(hass._scheduled_timers), 1)
            hass.states.async_set("binary_sensor.kitchen_smoke", "off")
            hass.states.async_set("sensor.kitchen_temp_battery", "18", {"device_class": "battery"})
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "binary_sensor.kitchen_smoke",
                    "old_state": State("binary_sensor.kitchen_smoke", "unavailable", {"device_class": "smoke"}),
                    "new_state": State("binary_sensor.kitchen_smoke", "off", {"device_class": "smoke"}),
                },
            )
            await asyncio.sleep(0.02)
            self.assertEqual(len(hass._scheduled_timers), 0)

            # 6. Smart-home battery low in living_room & kitchen -> recorded once by PushAlertEngine (no SystemEventsCollector duplicate)
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "sensor.living_lock_battery",
                    "old_state": State("sensor.living_lock_battery", "20", {"device_class": "battery"}),
                    "new_state": State("sensor.living_lock_battery", "12", {"device_class": "battery"}),
                },
            )
            hass.bus.async_fire(
                "state_changed",
                {
                    "entity_id": "sensor.kitchen_temp_battery",
                    "old_state": State("sensor.kitchen_temp_battery", "18", {"device_class": "battery"}),
                    "new_state": State("sensor.kitchen_temp_battery", "10", {"device_class": "battery"}),
                },
            )
            # 7. Notable home config reset event -> Admin only
            hass.bus.async_fire(
                EVENT_HOME_CONFIG_UPDATED,
                {"revision": 0, "source_device_id": "admin_panel"},
            )
            await asyncio.sleep(0.05)

            # Verify Admin sees ONLY Sora-relevant events: 2 logins + device_offline (cam) + 2 battery_low + 1 cloud_sync = 6 (zero device_health duplicates)
            admin_conn = ActiveConnection("ha_admin_1")
            admin_res = await dispatch_ws(
                hass,
                {"id": 10, "type": WS_TYPE_PUSH_HISTORY_LIST, "limit": 50},
                connection=admin_conn,
            )
            admin_items = admin_res["result"]["items"]
            admin_types = [item["error_code"] for item in admin_items]
            self.assertEqual(len(admin_items), 6)
            self.assertNotIn("ha_persistent", admin_types)
            self.assertNotIn("ha_update", admin_types)
            self.assertNotIn("device_health", admin_types)
            self.assertIn("cloud_sync", admin_types)
            self.assertEqual(admin_types.count("auth_security"), 2)
            self.assertEqual(admin_types.count("device_offline"), 1)
            self.assertEqual(admin_types.count("battery_low"), 2)

            # Verify Fam1 sees ONLY fam1's login + living_room battery + living_room camera offline (3 items)
            fam1_res = await dispatch_ws(
                hass,
                {"id": 11, "type": WS_TYPE_PUSH_HISTORY_LIST, "limit": 50, "family_token": fam1_tok},
            )
            fam1_items = fam1_res["result"]["items"]
            self.assertEqual(len(fam1_items), 3)
            self.assertEqual({i["error_code"] for i in fam1_items}, {"auth_security", "device_offline", "battery_low"})
            self.assertTrue(any(i["room_name"] == "Phòng khách" for i in fam1_items))

            # Verify Fam2 sees ONLY fam2's login + kitchen battery (no kitchen smoke offline since it recovered)
            fam2_res = await dispatch_ws(
                hass,
                {"id": 12, "type": WS_TYPE_PUSH_HISTORY_LIST, "limit": 50, "sora_token": fam2_tok},
            )
            fam2_items = fam2_res["result"]["items"]
            self.assertEqual(len(fam2_items), 2)
            self.assertTrue(any(i["room_name"] == "Nhà bếp" for i in fam2_items))

            # Verify WS mark_read & delete on cloud_sync item
            sync_item = next(i for i in admin_items if i["alert_type"] == "cloud_sync")
            mr = await dispatch_ws(
                hass,
                {
                    "id": 13,
                    "type": WS_TYPE_PUSH_HISTORY_MARK_READ,
                    "event_ids": [sync_item["event_id"]],
                    "is_read": True,
                },
                connection=admin_conn,
            )
            self.assertEqual(mr["result"]["updated_count"], 1)

            del_res = await dispatch_ws(
                hass,
                {
                    "id": 14,
                    "type": WS_TYPE_PUSH_HISTORY_DELETE,
                    "event_ids": [sync_item["event_id"]],
                },
                connection=admin_conn,
            )
            self.assertEqual(del_res["result"]["deleted_count"], 1)
            self.assertTrue(any(ev.get("action") == "deleted" for ev in history_events))

            await async_unload_entry(hass, entry)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
