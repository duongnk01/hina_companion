"""Unit tests for the Sora Home FCM push notification module."""

from __future__ import annotations

import asyncio
import base64
import json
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
    HomeAssistant,
    dispatch_ws,
)
from homeassistant.components.websocket_api import ActiveConnection  # noqa: E402
from homeassistant.core import ServiceCall, State  # noqa: E402
from homeassistant.helpers import (  # noqa: E402
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from custom_components.hina_companion.auth.models import SoraPermissions  # noqa: E402
from custom_components.hina_companion.auth.store import SoraAuthStoreManager  # noqa: E402
from custom_components.hina_companion.const import DOMAIN, PUSH_SERVICE_SEND  # noqa: E402
from custom_components.hina_companion.push.alert_engine import PushAlertEngine  # noqa: E402
from custom_components.hina_companion.push.fcm_client import (  # noqa: E402
    FCM_SCOPE,
    FcmHttpV1Client,
    FcmSendResult,
    build_apns_fallback_alert,
    build_fcm_v1_payload,
    build_google_jwt_assertion,
)
from custom_components.hina_companion.push.models import FcmServiceAccountConfig  # noqa: E402
from custom_components.hina_companion.push.service import (  # noqa: E402
    SEND_PUSH_SCHEMA,
    async_register_push_service,
    async_unregister_push_service,
)
from custom_components.hina_companion.push.store import PushStoreManager  # noqa: E402
from custom_components.hina_companion.push.websocket import (  # noqa: E402
    WS_TYPE_PUSH_ADMIN_CONFIG_CLEAR,
    WS_TYPE_PUSH_ADMIN_CONFIG_GET,
    WS_TYPE_PUSH_ADMIN_CONFIG_SET,
    WS_TYPE_PUSH_ADMIN_DEVICE_DELETE,
    WS_TYPE_PUSH_ADMIN_DEVICES_LIST,
    WS_TYPE_PUSH_ADMIN_POLICY_GET,
    WS_TYPE_PUSH_ADMIN_POLICY_SET,
    WS_TYPE_PUSH_REGISTER,
    WS_TYPE_PUSH_STATUS,
    WS_TYPE_PUSH_TEST,
    WS_TYPE_PUSH_THRESHOLDS_GET,
    WS_TYPE_PUSH_THRESHOLDS_SET,
    WS_TYPE_PUSH_UNREGISTER,
    WS_TYPE_PUSH_USER_PREFS_GET,
    WS_TYPE_PUSH_USER_PREFS_SET,
    async_register_push_commands,
)


def _build_test_private_key_pem() -> str:
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        return key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("ascii")
    except Exception:
        return "-----BEGIN PRIVATE KEY-----\nMIIBVwIBADANBgkqhkiG9w0BAQEF\n-----END PRIVATE KEY-----\n"


VALID_SA_JSON = json.dumps(
    {
        "type": "service_account",
        "project_id": "sora-home-test",
        "client_email": "fcm@sora-home-test.iam.gserviceaccount.com",
        "private_key": _build_test_private_key_pem(),
    }
)


def _decode_jwt_segment(segment: str) -> dict[str, Any]:
    padded = segment + "=" * ((4 - len(segment) % 4) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))


class _FakeFcmClient(FcmHttpV1Client):
    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(hass)
        self.sent_messages: list[dict[str, Any]] = []
        self.verify_should_fail = False
        self.next_result = FcmSendResult(success=True, message_id="projects/p/messages/1")

    def invalidate_token_cache(self) -> None:
        pass

    async def async_verify_credentials(self, config: FcmServiceAccountConfig) -> None:
        if self.verify_should_fail:
            raise RuntimeError("Invalid credentials")

    async def async_send_data_message(
        self,
        config: FcmServiceAccountConfig,
        *,
        fcm_token: str,
        data: dict[str, Any],
        high_priority: bool = True,
        ttl_seconds: int = 300,
        platform: str = "android",
        locale: str = "vi",
        apns_title: str | None = None,
        apns_body: str | None = None,
        collapse_key: str | None = None,
    ) -> FcmSendResult:
        self.sent_messages.append(
            {
                "project_id": config.project_id,
                "token": fcm_token,
                "data": dict(data),
                "high_priority": high_priority,
                "ttl_seconds": ttl_seconds,
                "platform": platform,
                "locale": locale,
                "collapse_key": collapse_key,
            }
        )
        return self.next_result


class HinaCompanionPushTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(config_dir=Path(self._tmp.name))
        self.store = PushStoreManager(self.hass)
        self.fcm = _FakeFcmClient(self.hass)
        self.engine = PushAlertEngine(self.hass, self.store, self.fcm)
        self.hass.data[DOMAIN] = {
            "push_store": self.store,
            "push_fcm_client": self.fcm,
            "push_engine": self.engine,
        }
        async_register_push_commands(self.hass)

        area_reg = ar.async_get(self.hass)
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)

        area_reg.areas["living_room"] = ar.AreaEntry("living_room", "Phòng khách")
        area_reg.areas["kitchen"] = ar.AreaEntry("kitchen", "Nhà bếp")
        area_reg.areas["bedroom"] = ar.AreaEntry("bedroom", "Phòng ngủ")

        dev_reg.devices["dev_siren"] = dr.DeviceEntry("dev_siren", {(DOMAIN, "siren")}, name="Còi T1", area_id="living_room")
        dev_reg.devices["dev_smoke"] = dr.DeviceEntry("dev_smoke", {(DOMAIN, "smoke")}, name="Khói bếp", area_id="kitchen")
        dev_reg.devices["dev_outlet"] = dr.DeviceEntry("dev_outlet", {(DOMAIN, "outlet")}, name="Ổ cắm Bếp", area_id="living_room")
        dev_reg.devices["dev_door"] = dr.DeviceEntry("dev_door", {(DOMAIN, "door")}, name="Cửa chính", area_id="living_room")
        dev_reg.devices["dev_th"] = dr.DeviceEntry("dev_th", {(DOMAIN, "th")}, name="Cảm biến Nhiệt Ẩm", area_id="living_room")
        dev_reg.devices["dev_aqi"] = dr.DeviceEntry("dev_aqi", {(DOMAIN, "aqi")}, name="Máy lọc không khí", area_id="living_room")
        dev_reg.devices["dev_dehum"] = dr.DeviceEntry("dev_dehum", {(DOMAIN, "dehum")}, name="Máy hút ẩm", area_id="living_room")

        ent_reg.async_get_or_create("siren", DOMAIN, "t1", device_id="dev_siren", suggested_entity_id="siren.t1", area_id="living_room")
        ent_reg.async_get_or_create(
            "binary_sensor", DOMAIN, "kitchen_smoke",
            device_id="dev_smoke", suggested_entity_id="binary_sensor.kitchen_smoke",
            area_id="kitchen", device_class="smoke",
        )
        ent_reg.async_get_or_create(
            "binary_sensor", DOMAIN, "outlet_overload",
            device_id="dev_outlet", suggested_entity_id="binary_sensor.outlet_overload",
            area_id="living_room", device_class="problem",
        )
        ent_reg.async_get_or_create(
            "sensor", DOMAIN, "outlet_current",
            device_id="dev_outlet", suggested_entity_id="sensor.outlet_current",
            area_id="living_room", device_class="current",
        )
        ent_reg.async_get_or_create(
            "binary_sensor", DOMAIN, "front_door",
            device_id="dev_door", suggested_entity_id="binary_sensor.front_door",
            area_id="living_room", device_class="door",
        )
        ent_reg.async_get_or_create(
            "sensor", DOMAIN, "living_temp",
            device_id="dev_th", suggested_entity_id="sensor.living_temp",
            area_id="living_room", device_class="temperature",
        )
        ent_reg.async_get_or_create(
            "sensor", DOMAIN, "living_humidity",
            device_id="dev_th", suggested_entity_id="sensor.living_humidity",
            area_id="living_room", device_class="humidity",
        )
        ent_reg.async_get_or_create(
            "sensor", DOMAIN, "living_pm25",
            device_id="dev_aqi", suggested_entity_id="sensor.living_pm25",
            area_id="living_room", device_class="pm25",
        )
        ent_reg.async_get_or_create(
            "sensor", DOMAIN, "living_filter_remaining",
            device_id="dev_aqi", suggested_entity_id="sensor.living_filter_remaining",
            area_id="living_room",
        )
        ent_reg.async_get_or_create(
            "binary_sensor", DOMAIN, "dehumidifier_water_tank_full",
            device_id="dev_dehum", suggested_entity_id="binary_sensor.dehumidifier_water_tank_full",
            area_id="living_room", device_class="moisture",
        )

    def tearDown(self) -> None:
        self.engine.stop()
        self._tmp.cleanup()

    def test_build_google_jwt_assertion_claims(self) -> None:
        cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
        jwt_str = build_google_jwt_assertion(cfg, now_seconds=1_700_000_000)
        parts = jwt_str.split(".")
        self.assertEqual(len(parts), 3)
        header = _decode_jwt_segment(parts[0])
        claims = _decode_jwt_segment(parts[1])
        self.assertEqual(header["alg"], "RS256")
        self.assertEqual(claims["iss"], cfg.client_email)
        self.assertEqual(claims["scope"], FCM_SCOPE)
        self.assertEqual(claims["aud"], cfg.token_uri)
        self.assertEqual(claims["iat"], 1_700_000_000)
        self.assertEqual(claims["exp"], 1_700_003_600)

    def test_admin_config_masks_private_key_and_persists(self) -> None:
        async def _run() -> None:
            await self.store.async_load()
            ws = self.hass.data["websocket_api"]
            conn = ActiveConnection()

            await ws[WS_TYPE_PUSH_ADMIN_CONFIG_SET](
                self.hass, conn, {"id": 1, "type": WS_TYPE_PUSH_ADMIN_CONFIG_SET, "service_account_json": VALID_SA_JSON}
            )
            self.assertFalse(conn.errors)
            res = conn.results[-1][1]
            self.assertTrue(res["configured"])
            self.assertEqual(res["project_id"], "sora-home-test")
            self.assertNotIn("private_key", res)

            await ws[WS_TYPE_PUSH_ADMIN_CONFIG_GET](self.hass, conn, {"id": 2, "type": WS_TYPE_PUSH_ADMIN_CONFIG_GET})
            res_get = conn.results[-1][1]
            self.assertNotIn("private_key", res_get)

            await ws[WS_TYPE_PUSH_ADMIN_CONFIG_CLEAR](self.hass, conn, {"id": 3, "type": WS_TYPE_PUSH_ADMIN_CONFIG_CLEAR})
            self.assertFalse(self.store.is_fcm_configured)

        asyncio.run(_run())

    def test_register_test_and_family_scope_filtering(self) -> None:
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            await self.store.async_register_device(
                device_id="dev_admin",
                device_name="Pixel Admin",
                app_version="2.13.0",
                platform="android",
                fcm_token="tok_admin_12345678",
                enabled=True,
                alert_types=["siren", "safety", "temp"],
                cooldown_seconds=300,
                all_rooms=True,
            )
            await self.store.async_register_device(
                device_id="dev_family",
                device_name="Phone Family",
                app_version="2.13.0",
                platform="android",
                fcm_token="tok_family_12345678",
                enabled=True,
                alert_types=["siren", "safety"],
                cooldown_seconds=300,
                all_rooms=False,
                allowed_area_ids=["living_room"],
            )

            # Siren in living_room -> sent to BOTH admin and family
            await self.engine.async_evaluate_state_change(
                "siren.t1",
                State("siren.t1", "off"),
                State("siren.t1", "on"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 2)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["alert_type"], "siren")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["action_kind"], "turn_off_siren")

            # Smoke in kitchen -> `safety` group defaults to `all_users`, so Family ALSO receives read-only (`area_access = "false"`)
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "binary_sensor.kitchen_smoke",
                State("binary_sensor.kitchen_smoke", "off", {"device_class": "smoke"}),
                State("binary_sensor.kitchen_smoke", "on", {"device_class": "smoke"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 2)
            by_tok = {m["token"]: m["data"] for m in self.fcm.sent_messages}
            self.assertEqual(by_tok["tok_admin_12345678"]["error_code"], "smoke")
            self.assertEqual(by_tok["tok_admin_12345678"]["area_access"], "true")
            self.assertEqual(by_tok["tok_family_12345678"]["area_access"], "false")

            # Room temperature in kitchen (`environment` defaults to `room_scoped`) -> ONLY Admin receives it
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.kitchen_temp",
                State("sensor.kitchen_temp", "24", {"device_class": "temperature"}),
                State("sensor.kitchen_temp", "36", {"device_class": "temperature"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["token"], "tok_admin_12345678")

            # Cooldown suppresses repeat smoke alert, then recovery clears it
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "binary_sensor.kitchen_smoke",
                State("binary_sensor.kitchen_smoke", "on", {"device_class": "smoke"}),
                State("binary_sensor.kitchen_smoke", "on", {"device_class": "smoke"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            await self.engine.async_evaluate_state_change(
                "binary_sensor.kitchen_smoke",
                State("binary_sensor.kitchen_smoke", "on", {"device_class": "smoke"}),
                State("binary_sensor.kitchen_smoke", "off", {"device_class": "smoke"}),
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.kitchen_smoke",
                State("binary_sensor.kitchen_smoke", "off", {"device_class": "smoke"}),
                State("binary_sensor.kitchen_smoke", "on", {"device_class": "smoke"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 2)

        asyncio.run(_run())

    def test_remaining_alert_rules_thresholds_and_recovery(self) -> None:
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            res = await dispatch_ws(
                self.hass,
                {
                    "id": 20,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "dev_rules",
                    "device_name": "Rules Phone",
                    "fcm_token": "tok_rules_12345678",
                    "enabled": True,
                    "alert_types": [
                        "overload",
                        "door",
                        "temp",
                        "humidity",
                        "air_quality",
                        "water_full",
                        "air_filter",
                    ],
                    "cooldown_seconds": 300,
                    "thresholds": {
                        "temp_humidity": {
                            "dev_th": {
                                "temp_alert_enabled": True,
                                "temp_min": 20,
                                "temp_max": 27,
                                "humidity_alert_enabled": True,
                                "humidity_min": 45,
                                "humidity_max": 65,
                            }
                        },
                        "outlet_current": {
                            "dev_outlet": {"is_enabled": True, "max_current_amps": 12.0}
                        },
                        "lock_open": {
                            "dev_door": {"is_enabled": True, "timeout_minutes": 3}
                        },
                        "air_quality": {
                            "dev_aqi": {"enabled": True, "pm25_threshold": 40}
                        },
                    },
                },
            )
            self.assertTrue(res["success"])

            # 1. Overload binary_sensor & current sensor custom threshold + recovery
            await self.engine.async_evaluate_state_change(
                "binary_sensor.outlet_overload",
                State("binary_sensor.outlet_overload", "off", {"device_class": "problem"}),
                State("binary_sensor.outlet_overload", "on", {"device_class": "problem"}),
            )
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["alert_type"], "overload")

            await self.engine.async_evaluate_state_change(
                "sensor.outlet_current",
                State("sensor.outlet_current", "9.5", {"device_class": "current"}),
                State("sensor.outlet_current", "11.0", {"device_class": "current"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            await self.engine.async_evaluate_state_change(
                "sensor.outlet_current",
                State("sensor.outlet_current", "11.0", {"device_class": "current"}),
                State("sensor.outlet_current", "12.5", {"device_class": "current", "unit_of_measurement": "A"}),
            )
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["alert_type"], "overload")
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["metric_value"], "12.5")

            # 2. Door timer scheduled, cancelled on close, and fires when left open
            await self.engine.async_evaluate_state_change(
                "binary_sensor.front_door",
                State("binary_sensor.front_door", "off", {"device_class": "door"}),
                State("binary_sensor.front_door", "on", {"device_class": "door"}),
            )
            self.assertEqual(len(self.hass._scheduled_timers), 1)
            await self.engine.async_evaluate_state_change(
                "binary_sensor.front_door",
                State("binary_sensor.front_door", "on", {"device_class": "door"}),
                State("binary_sensor.front_door", "off", {"device_class": "door"}),
            )
            self.assertEqual(len(self.hass._scheduled_timers), 0)

            self.hass.states.async_set("binary_sensor.front_door", "on", {"device_class": "door"})
            await self.engine.async_evaluate_state_change(
                "binary_sensor.front_door",
                State("binary_sensor.front_door", "off", {"device_class": "door"}),
                State("binary_sensor.front_door", "on", {"device_class": "door"}),
            )
            self.assertEqual(len(self.hass._scheduled_timers), 1)
            _, timer_cb = self.hass._scheduled_timers[0]
            timer_cb(None)
            await asyncio.sleep(0)
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["alert_type"], "door")
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["metric_value"], "3")

            # 3. Temp & Humidity custom thresholds + recovery reset
            await self.engine.async_evaluate_state_change(
                "sensor.living_temp",
                State("sensor.living_temp", "25", {"device_class": "temperature"}),
                State("sensor.living_temp", "28.5", {"device_class": "temperature"}),
            )
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["alert_type"], "temp")
            await self.engine.async_evaluate_state_change(
                "sensor.living_temp",
                State("sensor.living_temp", "28.5", {"device_class": "temperature"}),
                State("sensor.living_temp", "24.0", {"device_class": "temperature"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.living_temp",
                State("sensor.living_temp", "24.0", {"device_class": "temperature"}),
                State("sensor.living_temp", "18.0", {"device_class": "temperature"}),
            )
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["alert_type"], "temp")
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["metric_value"], "18")

            await self.engine.async_evaluate_state_change(
                "sensor.living_humidity",
                State("sensor.living_humidity", "55", {"device_class": "humidity"}),
                State("sensor.living_humidity", "72", {"device_class": "humidity"}),
            )
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["alert_type"], "humidity")

            # 4. Air quality PM2.5 >= 40 + recovery
            await self.engine.async_evaluate_state_change(
                "sensor.living_pm25",
                State("sensor.living_pm25", "20", {"device_class": "pm25"}),
                State("sensor.living_pm25", "45", {"device_class": "pm25"}),
            )
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["alert_type"], "air_quality")

            # 5. Dehumidifier water_full even when device_class="moisture" (must NOT become safety)
            await self.engine.async_evaluate_state_change(
                "binary_sensor.dehumidifier_water_tank_full",
                State("binary_sensor.dehumidifier_water_tank_full", "off", {"device_class": "moisture"}),
                State("binary_sensor.dehumidifier_water_tank_full", "on", {"device_class": "moisture"}),
            )
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["alert_type"], "water_full")

            # 6. Air purifier filter <= 15% + recovery
            await self.engine.async_evaluate_state_change(
                "sensor.living_filter_remaining",
                State("sensor.living_filter_remaining", "20"),
                State("sensor.living_filter_remaining", "12"),
            )
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["alert_type"], "air_filter")

        asyncio.run(_run())

    def test_ws_list_masking_unregister_delete_and_send_push_service(self) -> None:
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            reg_res = await dispatch_ws(
                self.hass,
                {
                    "id": 10,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "pixel_9_id",
                    "device_name": "Pixel 9",
                    "fcm_token": "tok_pixel_99998888",
                    "enabled": True,
                    "alert_types": ["siren", "temp"],
                    "cooldown_seconds": 300,
                },
            )
            self.assertTrue(reg_res["result"]["registered"])

            list_res = await dispatch_ws(
                self.hass, {"id": 11, "type": WS_TYPE_PUSH_ADMIN_DEVICES_LIST}
            )
            devs = list_res["result"]["devices"]
            self.assertEqual(len(devs), 1)
            self.assertNotIn("tok_pixel_99998888", json.dumps(devs))
            self.assertIn("99998888", devs[0]["fcm_token_masked"])

            # Service hina_companion.send_push
            async_register_push_service(self.hass, self.engine)
            handler = self.hass.services.registered[(DOMAIN, PUSH_SERVICE_SEND)]
            await handler(
                ServiceCall(
                    data={
                        "alert_type": "safety",
                        "title": "Custom Test",
                        "body": "Check door",
                        "device_id": "pixel_9_id",
                    }
                )
            )
            self.assertEqual(self.fcm.sent_messages[-1]["data"]["custom_title"], "Custom Test")
            async_unregister_push_service(self.hass)
            self.assertNotIn((DOMAIN, PUSH_SERVICE_SEND), self.hass.services.registered)

            # Admin delete & unregister
            del_res = await dispatch_ws(
                self.hass,
                {"id": 12, "type": WS_TYPE_PUSH_ADMIN_DEVICE_DELETE, "device_id": "pixel_9_id"},
            )
            self.assertTrue(del_res["result"]["deleted"])
            self.assertIsNone(self.store.get_device("pixel_9_id"))

            await dispatch_ws(
                self.hass,
                {
                    "id": 13,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "pixel_9_id",
                    "fcm_token": "tok_pixel_99998888",
                },
            )
            unreg_res = await dispatch_ws(
                self.hass,
                {"id": 14, "type": WS_TYPE_PUSH_UNREGISTER, "device_id": "pixel_9_id"},
            )
            self.assertTrue(unreg_res["result"]["unregistered"])

        asyncio.run(_run())

    def test_unregistered_token_pruned_and_ws_register_status_test(self) -> None:
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            reg_res = await dispatch_ws(
                self.hass,
                {
                    "id": 10,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "pixel_9_id",
                    "device_name": "Pixel 9",
                    "fcm_token": "tok_pixel_99998888",
                    "enabled": True,
                    "alert_types": ["siren", "temp"],
                    "cooldown_seconds": 300,
                },
            )
            self.assertTrue(reg_res["result"]["registered"])

            status_res = await dispatch_ws(
                self.hass, {"id": 11, "type": WS_TYPE_PUSH_STATUS, "device_id": "pixel_9_id"}
            )
            self.assertTrue(status_res["result"]["fcm_configured"])

            self.fcm.next_result = FcmSendResult(
                success=False,
                error_code="UNREGISTERED",
                error_message="Token expired",
                should_remove_token=True,
            )
            test_res = await dispatch_ws(
                self.hass, {"id": 12, "type": WS_TYPE_PUSH_TEST, "device_id": "pixel_9_id"}
            )
            self.assertFalse(test_res["result"]["sent"])
            self.assertIsNone(self.store.get_device("pixel_9_id"))

        asyncio.run(_run())

    def test_device_muted_alert_types_round_trip_and_filtering(self) -> None:
        async def _run() -> None:
            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)
            dev_reg.devices["dev_siren_2"] = dr.DeviceEntry(
                "dev_siren_2", {(DOMAIN, "siren2")}, name="Còi T2", area_id="living_room"
            )
            ent_reg.async_get_or_create(
                "siren", DOMAIN, "t2",
                device_id="dev_siren_2", suggested_entity_id="siren.t2", area_id="living_room",
            )
            dev_reg.devices["dev_th_2"] = dr.DeviceEntry(
                "dev_th_2", {(DOMAIN, "th2")}, name="Cảm biến 2", area_id="living_room"
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "bedroom_temp",
                device_id="dev_th_2", suggested_entity_id="sensor.bedroom_temp",
                area_id="living_room", device_class="temperature",
            )

            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            reg_res = await dispatch_ws(
                self.hass,
                {
                    "id": 30,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "pixel_muted_test",
                    "device_name": "Pixel Muted",
                    "fcm_token": "tok_muted_12345678",
                    "enabled": True,
                    "alert_types": ["siren", "temp", "humidity", "door"],
                    "cooldown_seconds": 300,
                    "thresholds": {
                        "device_muted_alert_types": {
                            "dev_th": ["temp"],
                            "dev_door": ["door"],
                            "dev_siren": ["siren"],
                        }
                    },
                },
            )
            self.assertTrue(reg_res["result"]["registered"])

            # Reload store from disk and verify device_muted_alert_types persisted
            reloaded_store = PushStoreManager(self.hass)
            await reloaded_store.async_load()
            reloaded_dev = reloaded_store.get_device("pixel_muted_test")
            self.assertIsNotNone(reloaded_dev)
            assert reloaded_dev is not None
            self.assertEqual(
                reloaded_dev.thresholds.device_muted_alert_types,
                {
                    "dev_th": ["temp"],
                    "dev_door": ["door"],
                    "dev_siren": ["siren"],
                },
            )

            # 1) dev_th has "temp" muted -> suppressed, while "humidity" on dev_th still fires
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.living_temp",
                State("sensor.living_temp", "25"),
                State("sensor.living_temp", "35", {"device_class": "temperature", "unit_of_measurement": "°C"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            await self.engine.async_evaluate_state_change(
                "sensor.living_humidity",
                State("sensor.living_humidity", "55"),
                State("sensor.living_humidity", "85", {"device_class": "humidity"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["alert_type"], "humidity")

            # 2) dev_th_2 does NOT have "temp" muted -> fires normally
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.bedroom_temp",
                State("sensor.bedroom_temp", "25"),
                State("sensor.bedroom_temp", "35", {"device_class": "temperature", "unit_of_measurement": "°C"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["ha_device_id"], "dev_th_2")

            # 3) dev_door has "door" muted -> door timer is not scheduled and expired callback is suppressed
            await self.engine.async_evaluate_state_change(
                "binary_sensor.front_door",
                State("binary_sensor.front_door", "off", {"device_class": "door"}),
                State("binary_sensor.front_door", "on", {"device_class": "door"}),
            )
            self.assertEqual(len(self.engine._door_timers), 0)
            self.hass.states.set("binary_sensor.front_door", "on", {"device_class": "door"})
            self.fcm.sent_messages.clear()
            meta_door = self.engine._resolve_entity_metadata(
                "binary_sensor.front_door",
                State("binary_sensor.front_door", "on", {"device_class": "door"}),
            )
            await self.engine._handle_door_timeout_expired(
                registered_device_id="pixel_muted_test",
                meta=meta_door,
                timeout_minutes=5,
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # 4) Mandatory `safety` group (siren) ignores per-device mute and follows HomePushPolicy
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "siren.t1",
                State("siren.t1", "off"),
                State("siren.t1", "on"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)

            await self.engine.async_evaluate_state_change(
                "siren.t2",
                State("siren.t2", "off"),
                State("siren.t2", "on"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 2)
            self.assertEqual(self.fcm.sent_messages[1]["data"]["ha_device_id"], "dev_siren_2")

        asyncio.run(_run())

    def test_door_sensor_respects_lock_open_is_enabled_false(self) -> None:
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)
            reg_res = await dispatch_ws(
                self.hass,
                {
                    "id": 31,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "pixel_door_disabled",
                    "device_name": "Pixel Door Disabled",
                    "fcm_token": "tok_door_dis_12345678",
                    "enabled": True,
                    "alert_types": ["door"],
                    "cooldown_seconds": 300,
                    "thresholds": {
                        "lock_open": {
                            "dev_door": {"is_enabled": False, "timeout_minutes": 3}
                        }
                    },
                },
            )
            self.assertTrue(reg_res["result"]["registered"])

            self.hass.states.async_set("binary_sensor.front_door", "off", {"device_class": "door"})
            await self.engine.async_evaluate_state_change(
                "binary_sensor.front_door",
                State("binary_sensor.front_door", "off", {"device_class": "door"}),
                State("binary_sensor.front_door", "on", {"device_class": "door"}),
            )
            self.assertEqual(len(self.hass._scheduled_timers), 0)

        asyncio.run(_run())

    def test_switch_with_unknown_meter_sensors_and_problem_does_not_fire_overload(self) -> None:
        async def _run() -> None:
            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)

            dev_reg.devices["dev_tuya_switch"] = dr.DeviceEntry(
                "dev_tuya_switch", {(DOMAIN, "sw1")}, name="Công tắc tường", area_id="living_room"
            )
            ent_reg.async_get_or_create(
                "switch", DOMAIN, "wall_sw", device_id="dev_tuya_switch",
                suggested_entity_id="switch.wall_switch", area_id="living_room",
            )
            for suffix, dc in (("power", "power"), ("voltage", "voltage"), ("current", "current"), ("energy", "energy")):
                eid = f"sensor.wall_{suffix}"
                ent_reg.async_get_or_create(
                    "sensor", DOMAIN, f"wall_{suffix}", device_id="dev_tuya_switch",
                    suggested_entity_id=eid, area_id="living_room", device_class=dc,
                )
                self.hass.states.async_set(eid, "unknown", {"device_class": dc})
            ent_reg.async_get_or_create(
                "binary_sensor", DOMAIN, "wall_problem", device_id="dev_tuya_switch",
                suggested_entity_id="binary_sensor.wall_problem", area_id="living_room",
                device_class="problem",
            )

            dev_reg.devices["dev_real_plug"] = dr.DeviceEntry(
                "dev_real_plug", {(DOMAIN, "plug1")}, name="Ổ cắm đo điện", area_id="living_room"
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "plug_power", device_id="dev_real_plug",
                suggested_entity_id="sensor.plug_power", area_id="living_room", device_class="power",
            )
            self.hass.states.async_set("sensor.plug_power", "120.5", {"device_class": "power"})
            ent_reg.async_get_or_create(
                "binary_sensor", DOMAIN, "plug_fault", device_id="dev_real_plug",
                suggested_entity_id="binary_sensor.plug_fault", area_id="living_room",
                device_class="problem",
            )

            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)
            reg_res = await dispatch_ws(
                self.hass,
                {
                    "id": 32,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "pixel_switch_filter",
                    "device_name": "Pixel Switch Filter",
                    "fcm_token": "tok_sw_flt_12345678",
                    "enabled": True,
                    "alert_types": ["overload"],
                    "cooldown_seconds": 300,
                },
            )
            self.assertTrue(reg_res["result"]["registered"])

            # Plain switch with unknown meters + problem binary_sensor never fires overload
            await self.engine.async_evaluate_state_change(
                "binary_sensor.wall_problem",
                State("binary_sensor.wall_problem", "unknown", {"device_class": "problem"}),
                State("binary_sensor.wall_problem", "on", {"device_class": "problem"}),
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.wall_problem",
                State("binary_sensor.wall_problem", "off", {"device_class": "problem"}),
                State("binary_sensor.wall_problem", "on", {"device_class": "problem"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # Real metering outlet ignores unknown->on startup reload, but fires off->on
            await self.engine.async_evaluate_state_change(
                "binary_sensor.plug_fault",
                State("binary_sensor.plug_fault", "unknown", {"device_class": "problem"}),
                State("binary_sensor.plug_fault", "on", {"device_class": "problem"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            await self.engine.async_evaluate_state_change(
                "binary_sensor.plug_fault",
                State("binary_sensor.plug_fault", "off", {"device_class": "problem"}),
                State("binary_sensor.plug_fault", "on", {"device_class": "problem"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["ha_device_id"], "dev_real_plug")

        asyncio.run(_run())

    def test_send_push_message_priority_and_admins_only_target(self) -> None:
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            await self.store.async_register_device(
                device_id="admin_phone",
                device_name="Admin Phone",
                app_version="2.15.0",
                platform="android",
                fcm_token="tok_admin_12345678",
                enabled=True,
                alert_types=["safety"],
                cooldown_seconds=300,
                sora_account_id=None,
            )
            await self.store.async_register_device(
                device_id="family_phone",
                device_name="Family Phone",
                app_version="2.15.0",
                platform="android",
                fcm_token="tok_family_12345678",
                enabled=True,
                alert_types=["safety"],
                cooldown_seconds=300,
                sora_account_id="acc_family_1",
            )

            async_register_push_service(self.hass, self.engine)
            handler = self.hass.services.registered[(DOMAIN, PUSH_SERVICE_SEND)]

            # 1. Script/Automation payload with message + priority=high + target=admins_only
            admins_payload = SEND_PUSH_SCHEMA(
                {
                    "title": "Cảnh báo cửa",
                    "message": "Cửa chính mở quá 5 phút",
                    "priority": "high",
                    "target": "admins_only",
                }
            )
            await handler(ServiceCall(data=admins_payload))
            self.assertEqual(len(self.fcm.sent_messages), 1)
            msg = self.fcm.sent_messages[0]
            self.assertEqual(msg["token"], "tok_admin_12345678")
            self.assertTrue(msg["high_priority"])
            self.assertEqual(msg["data"]["alert_type"], "custom")
            self.assertEqual(msg["data"]["severity"], "security")
            self.assertEqual(msg["data"]["custom_title"], "Cảnh báo cửa")
            self.assertEqual(msg["data"]["custom_body"], "Cửa chính mở quá 5 phút")

            # 2. target=all_devices + priority=normal reaches both devices with environment severity
            self.fcm.sent_messages.clear()
            all_normal_payload = SEND_PUSH_SCHEMA(
                {
                    "message": "Đã bật chế độ đi ngủ",
                    "priority": "normal",
                    "target": "all_devices",
                }
            )
            await handler(ServiceCall(data=all_normal_payload))
            self.assertEqual(len(self.fcm.sent_messages), 2)
            for item in self.fcm.sent_messages:
                self.assertFalse(item["high_priority"])
                self.assertEqual(item["data"]["alert_type"], "custom")
                self.assertEqual(item["data"]["severity"], "environment")
                self.assertEqual(item["data"]["custom_body"], "Đã bật chế độ đi ngủ")

            # 3. priority=critical maps to critical + high_priority=True
            self.fcm.sent_messages.clear()
            critical_payload = SEND_PUSH_SCHEMA(
                {
                    "title": "Khẩn cấp",
                    "message": "Phát hiện rò rỉ nước",
                    "priority": "critical",
                    "target": "admins_only",
                }
            )
            await handler(ServiceCall(data=critical_payload))
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertTrue(self.fcm.sent_messages[0]["high_priority"])
            self.assertEqual(self.fcm.sent_messages[0]["data"]["severity"], "critical")

        asyncio.run(_run())

    def test_live_sora_auth_scope_matrix_mandatory_policy_and_readonly(self) -> None:
        async def _run() -> None:
            auth_mgr = SoraAuthStoreManager(self.hass)
            await auth_mgr.async_load()
            self.hass.data[DOMAIN]["auth_manager"] = auth_mgr

            acc = await auth_mgr.async_create_account(
                username="member_bed",
                password="secret",
                display_name="Member Bedroom",
                permissions=SoraPermissions(
                    all_rooms=False,
                    allowed_area_ids=["bedroom"],
                    modify_devices=True,
                ),
            )
            login_res = await auth_mgr.async_login(
                username="member_bed",
                password="secret",
                device_name="Bed Phone",
                app_version="2.13.0",
            )
            sora_token = login_res["sora_token"]
            session_id = login_res["session_id"]

            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)
            self.engine.start()

            # Register Admin HA device + Family Bedroom device (even without siren/safety in alert_types)
            await dispatch_ws(
                self.hass,
                {
                    "id": 100,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "admin_dev",
                    "fcm_token": "tok_admin",
                    "enabled": True,
                    "alert_types": ["siren", "safety", "overload", "temp"],
                    "cooldown_seconds": 0,
                },
            )
            reg_fam = await dispatch_ws(
                self.hass,
                {
                    "id": 101,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "fam_dev",
                    "fcm_token": "tok_fam",
                    "enabled": True,
                    "alert_types": ["overload", "temp"],
                    "cooldown_seconds": 0,
                    "sora_token": sora_token,
                },
            )
            self.assertTrue(reg_fam["result"]["registered"])
            self.assertEqual(
                reg_fam["result"]["home_policy"]["home_mandatory_groups"]["safety"],
                True,
            )

            # 1. Smoke in kitchen -> ALL users get notified; Admin gets mute action, Family gets read-only
            await self.engine.async_evaluate_state_change(
                "binary_sensor.kitchen_smoke",
                State("binary_sensor.kitchen_smoke", "off", {"device_class": "smoke"}),
                State("binary_sensor.kitchen_smoke", "on", {"device_class": "smoke"}),
            )
            by_tok = {m["token"]: m["data"] for m in self.fcm.sent_messages}
            self.assertIn("tok_admin", by_tok)
            self.assertIn("tok_fam", by_tok)
            self.assertEqual(by_tok["tok_admin"]["area_access"], "true")
            self.assertEqual(by_tok["tok_fam"]["area_access"], "false")
            self.assertEqual(by_tok["tok_fam"]["action_kind"], "")
            self.assertEqual(by_tok["tok_fam"]["action_entity_id"], "")

            # 2. Living room temp out of range (room_scoped) -> ONLY Admin gets it
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.living_temp",
                State("sensor.living_temp", "24", {"device_class": "temperature"}),
                State("sensor.living_temp", "35", {"device_class": "temperature"}),
            )
            tokens_sent = [m["token"] for m in self.fcm.sent_messages]
            self.assertEqual(tokens_sent, ["tok_admin"])

            # 3. Admin disables mandatory 'safety' group via admin/policy_set -> neither Admin nor Family gets smoke
            self.fcm.sent_messages.clear()
            pol_res = await dispatch_ws(
                self.hass,
                {
                    "id": 102,
                    "type": WS_TYPE_PUSH_ADMIN_POLICY_SET,
                    "home_mandatory_groups": {"safety": False},
                    "group_scopes": {"environment": "all_users"},
                },
            )
            self.assertFalse(pol_res["result"]["home_mandatory_groups"]["safety"])
            self.assertEqual(pol_res["result"]["group_scopes"]["environment"], "all_users")

            await self.engine.async_evaluate_state_change(
                "binary_sensor.kitchen_smoke",
                State("binary_sensor.kitchen_smoke", "off", {"device_class": "smoke"}),
                State("binary_sensor.kitchen_smoke", "on", {"device_class": "smoke"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # Environment promoted to all_users -> Family now receives living_temp as read-only
            await self.engine.async_evaluate_state_change(
                "sensor.living_temp",
                State("sensor.living_temp", "24", {"device_class": "temperature"}),
                State("sensor.living_temp", "36", {"device_class": "temperature"}),
            )
            by_tok2 = {m["token"]: m["data"] for m in self.fcm.sent_messages}
            self.assertEqual(by_tok2["tok_fam"]["area_access"], "false")

            # 4. Disable Family account live -> blocked immediately
            self.fcm.sent_messages.clear()
            await auth_mgr.async_update_account(acc["account_id"], enabled=False)
            await self.engine.async_evaluate_state_change(
                "siren.t1",
                State("siren.t1", "off"),
                State("siren.t1", "on"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # 5. Re-enable safety, login new session after re-enabling account, then revoke session
            await dispatch_ws(
                self.hass,
                {
                    "id": 103,
                    "type": WS_TYPE_PUSH_ADMIN_POLICY_SET,
                    "home_mandatory_groups": {"safety": True},
                },
            )
            await auth_mgr.async_update_account(acc["account_id"], enabled=True)
            login_res2 = await auth_mgr.async_login(
                username="member_bed",
                password="secret",
                device_name="Bed Phone 2",
                app_version="2.13.0",
            )
            session_id2 = login_res2["session_id"]
            await dispatch_ws(
                self.hass,
                {
                    "id": 104,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "fam_dev",
                    "fcm_token": "tok_fam",
                    "enabled": True,
                    "alert_groups": ["safety", "security", "environment", "system"],
                    "cooldown_seconds": 0,
                    "sora_token": login_res2["sora_token"],
                },
            )
            await auth_mgr.async_revoke_session(session_id2)
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "siren.t1",
                State("siren.t1", "off"),
                State("siren.t1", "on"),
            )
            self.assertEqual([m["token"] for m in self.fcm.sent_messages], ["tok_admin"])

        asyncio.run(_run())

    def test_shared_device_thresholds_permissions_and_priority(self) -> None:
        async def _run() -> None:
            auth_mgr = SoraAuthStoreManager(self.hass)
            await auth_mgr.async_load()
            self.hass.data[DOMAIN]["auth_manager"] = auth_mgr

            await auth_mgr.async_create_account(
                username="member_readonly",
                password="secret",
                display_name="Member",
                permissions=SoraPermissions(
                    all_rooms=False,
                    allowed_area_ids=["bedroom"],
                    modify_devices=False,
                ),
            )
            login_ro = await auth_mgr.async_login(
                username="member_readonly",
                password="secret",
                device_name="RO Phone",
                app_version="2.13.0",
            )

            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            # Admin sets shared outlet max current to 6A on dev_outlet (living_room)
            set_res = await dispatch_ws(
                self.hass,
                {
                    "id": 200,
                    "type": WS_TYPE_PUSH_THRESHOLDS_SET,
                    "thresholds": {
                        "outlet_current": {
                            "dev_outlet": {"is_enabled": True, "max_current_amps": 6.0}
                        }
                    },
                },
            )
            self.assertEqual(
                set_res["result"]["outlet_current"]["dev_outlet"]["max_current_amps"],
                6.0,
            )

            # Read-only Family member cannot edit thresholds
            deny_res = await dispatch_ws(
                self.hass,
                {
                    "id": 201,
                    "type": WS_TYPE_PUSH_THRESHOLDS_SET,
                    "sora_token": login_ro["sora_token"],
                    "thresholds": {
                        "outlet_current": {
                            "dev_outlet": {"is_enabled": True, "max_current_amps": 15.0}
                        }
                    },
                },
            )
            self.assertFalse(deny_res["success"])
            self.assertEqual(deny_res["error"]["code"], "forbidden")

            # Family with bedroom-only scope sees filtered empty living_room thresholds on thresholds_get
            get_ro = await dispatch_ws(
                self.hass,
                {
                    "id": 202,
                    "type": WS_TYPE_PUSH_THRESHOLDS_GET,
                    "sora_token": login_ro["sora_token"],
                },
            )
            self.assertEqual(get_ro["result"]["outlet_current"], {})

            # Register Family device; trigger 7A on dev_outlet (overload is all_users by default)
            # PushAlertEngine must use shared 6A (NOT default 10A) and notify Family read-only!
            await dispatch_ws(
                self.hass,
                {
                    "id": 203,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "fam_outlet_dev",
                    "fcm_token": "tok_fam_outlet",
                    "enabled": True,
                    "alert_types": ["overload"],
                    "cooldown_seconds": 0,
                    "sora_token": login_ro["sora_token"],
                },
            )
            await self.engine.async_evaluate_state_change(
                "sensor.outlet_current",
                State("sensor.outlet_current", "2", {"device_class": "current", "unit_of_measurement": "A"}),
                State("sensor.outlet_current", "7", {"device_class": "current", "unit_of_measurement": "A"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["alert_type"], "overload")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["area_access"], "false")

        asyncio.run(_run())

    def test_alert_type_muted_until_and_home_mandatory_muted_until(self) -> None:
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)
            self.engine.start()

            future_ms = int(time.time() * 1000) + 7_200_000
            past_ms = int(time.time() * 1000) - 60_000

            reg_res = await dispatch_ws(
                self.hass,
                {
                    "id": 300,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "timed_mute_dev",
                    "fcm_token": "tok_timed",
                    "enabled": True,
                    "alert_groups": ["environment", "security"],
                    "cooldown_seconds": 0,
                    "group_muted_until": {"environment": future_ms, "security": past_ms},
                },
            )
            self.assertTrue(reg_res["result"]["registered"])

            status_res = await dispatch_ws(
                self.hass,
                {
                    "id": 301,
                    "type": WS_TYPE_PUSH_STATUS,
                    "device_id": "timed_mute_dev",
                },
            )
            self.assertEqual(status_res["result"]["group_muted_until"]["environment"], future_ms)

            # Future mute suppresses `environment` (temp), expired mute allows `security` (tamper)
            await self.engine.async_evaluate_state_change(
                "sensor.bedroom_temp",
                State("sensor.bedroom_temp", "24", {"device_class": "temperature"}),
                State("sensor.bedroom_temp", "35", {"device_class": "temperature"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            await self.engine.async_evaluate_state_change(
                "binary_sensor.bed_tamper",
                State("binary_sensor.bed_tamper", "off", {"device_class": "tamper"}),
                State("binary_sensor.bed_tamper", "on", {"device_class": "tamper"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "tamper")

            # Clearing group_muted_until via user_prefs_set allows environment (temp) again
            self.fcm.sent_messages.clear()
            prefs_set = await dispatch_ws(
                self.hass,
                {
                    "id": 302,
                    "type": WS_TYPE_PUSH_USER_PREFS_SET,
                    "alert_groups": ["environment", "security"],
                    "cooldown_seconds": 0,
                    "group_muted_until": {},
                },
            )
            self.assertEqual(prefs_set["result"]["group_muted_until"], {})
            prefs_get = await dispatch_ws(
                self.hass,
                {
                    "id": 303,
                    "type": WS_TYPE_PUSH_USER_PREFS_GET,
                },
            )
            self.assertEqual(prefs_get["result"]["group_muted_until"], {})
            await self.engine.async_evaluate_state_change(
                "sensor.bedroom_temp",
                State("sensor.bedroom_temp", "24", {"device_class": "temperature"}),
                State("sensor.bedroom_temp", "36", {"device_class": "temperature"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "temp")

            # Admin timed mute on mandatory `safety` group suppresses while active, resumes when cleared via 0
            self.fcm.sent_messages.clear()
            pol_mute = await dispatch_ws(
                self.hass,
                {
                    "id": 304,
                    "type": WS_TYPE_PUSH_ADMIN_POLICY_SET,
                    "home_mandatory_groups": {"safety": True},
                    "home_mandatory_muted_until": {"safety": future_ms},
                },
            )
            self.assertEqual(pol_mute["result"]["home_mandatory_muted_until"]["safety"], future_ms)
            await self.engine.async_evaluate_state_change(
                "siren.main",
                State("siren.main", "off"),
                State("siren.main", "on"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            pol_unmute = await dispatch_ws(
                self.hass,
                {
                    "id": 305,
                    "type": WS_TYPE_PUSH_ADMIN_POLICY_SET,
                    "home_mandatory_groups": {"safety": True},
                    "home_mandatory_muted_until": {"safety": 0},
                },
            )
            self.assertEqual(pol_unmute["result"]["home_mandatory_muted_until"], {})
            await self.engine.async_evaluate_state_change(
                "siren.main",
                State("siren.main", "off"),
                State("siren.main", "on"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "siren")

        asyncio.run(_run())

    def test_firmware_update_alert_rules_and_filtering(self) -> None:
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)
            dev_reg.devices["dev_fw"] = dr.DeviceEntry("dev_fw", {(DOMAIN, "fw")}, name="Công tắc Khách", area_id="living_room")
            dev_reg.devices["dev_fw_kitchen"] = dr.DeviceEntry("dev_fw_kitchen", {(DOMAIN, "fw_k")}, name="Công tắc Bếp", area_id="kitchen")
            ent_reg.async_get_or_create(
                "update", DOMAIN, "living_switch_firmware",
                device_id="dev_fw", suggested_entity_id="update.living_switch_firmware", area_id="living_room",
            )
            ent_reg.async_get_or_create(
                "update", DOMAIN, "kitchen_switch_firmware",
                device_id="dev_fw_kitchen", suggested_entity_id="update.kitchen_switch_firmware", area_id="kitchen",
            )
            ent_reg.async_get_or_create(
                "update", "hassio", "ha_core_update",
                suggested_entity_id="update.home_assistant_core_update",
            )

            await self.store.async_register_device(
                device_id="admin_fw_1",
                device_name="Pixel Admin",
                app_version="2.24.0",
                platform="android",
                fcm_token="tok_admin_fw_1234",
                enabled=True,
                alert_types=["firmware_update"],
                cooldown_seconds=300,
                all_rooms=True,
            )
            await self.store.async_register_device(
                device_id="family_fw_1",
                device_name="Family Phone",
                app_version="2.24.0",
                platform="android",
                fcm_token="tok_family_fw_1234",
                enabled=True,
                alert_types=["firmware_update"],
                cooldown_seconds=300,
                sora_account_id="acc_family_fw",
                all_rooms=False,
                allowed_area_ids=["living_room"],
            )

            # 1. HA boot hydration (old_state=None) -> ignored
            await self.engine.async_evaluate_state_change(
                "update.living_switch_firmware",
                None,
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.0.0"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # 2. in_progress=True or numeric > 0 -> ignored
            await self.engine.async_evaluate_state_change(
                "update.living_switch_firmware",
                State("update.living_switch_firmware", "off", {"installed_version": "1.0.0", "latest_version": "2.0.0"}),
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.0.0", "in_progress": True}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)
            await self.engine.async_evaluate_state_change(
                "update.living_switch_firmware",
                State("update.living_switch_firmware", "off", {"installed_version": "1.0.0", "latest_version": "2.0.0"}),
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.0.0", "in_progress": 42}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # 3. Skipped version matches latest_version -> ignored
            await self.engine.async_evaluate_state_change(
                "update.living_switch_firmware",
                State("update.living_switch_firmware", "off", {"installed_version": "1.0.0", "latest_version": "2.0.0"}),
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.0.0", "skipped_version": "2.0.0"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # 4. HA core / hassio system updates -> ignored
            await self.engine.async_evaluate_state_change(
                "update.home_assistant_core_update",
                State("update.home_assistant_core_update", "off", {"installed_version": "2026.1.0", "latest_version": "2026.2.0"}),
                State("update.home_assistant_core_update", "on", {"installed_version": "2026.1.0", "latest_version": "2026.2.0"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # 5. off -> on in living_room -> both admin and family receive push
            await self.engine.async_evaluate_state_change(
                "update.living_switch_firmware",
                State("update.living_switch_firmware", "off", {"installed_version": "1.0.0", "latest_version": "1.0.0"}),
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.0.0"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 2)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["alert_group"], "system")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "firmware_update")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["severity"], "system")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "2.0.0")

            # 6. Duplicate on -> on with same latest_version -> suppressed
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "update.living_switch_firmware",
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.0.0"}),
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.0.0", "release_summary": "updated"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # 7. Version bump on -> on (2.0.0 -> 2.1.0) -> sends again
            await self.engine.async_evaluate_state_change(
                "update.living_switch_firmware",
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.0.0"}),
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.1.0"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 2)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "2.1.0")

            # 8. off resets dedup state -> subsequent off -> on sends again
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "update.living_switch_firmware",
                State("update.living_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "2.1.0"}),
                State("update.living_switch_firmware", "off", {"installed_version": "2.1.0", "latest_version": "2.1.0"}),
            )
            await self.engine.async_evaluate_state_change(
                "update.living_switch_firmware",
                State("update.living_switch_firmware", "off", {"installed_version": "2.1.0", "latest_version": "2.1.0"}),
                State("update.living_switch_firmware", "on", {"installed_version": "2.1.0", "latest_version": "2.2.0"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 2)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "2.2.0")

            # 9. Kitchen entity (area not allowed for family) -> admin only
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "update.kitchen_switch_firmware",
                State("update.kitchen_switch_firmware", "off", {"installed_version": "1.0.0", "latest_version": "1.0.0"}),
                State("update.kitchen_switch_firmware", "on", {"installed_version": "1.0.0", "latest_version": "1.1.0"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["token"], "tok_admin_fw_1234")

        asyncio.run(_run())

    def test_tracker_zone_push_uses_environment_normal_rules_and_respects_mute_and_scope(self) -> None:
        """Tracker zone events (including theft_guard) must emit normal `environment` priority alerts."""
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)
            dev_reg.devices["dev_vf8"] = dr.DeviceEntry("dev_vf8", {(DOMAIN, "vf8")}, name="VinFast VF8", area_id="kitchen")
            ent_reg.async_get_or_create(
                "device_tracker", DOMAIN, "vinfast_vf8",
                device_id="dev_vf8", suggested_entity_id="device_tracker.vinfast_vf8", area_id="kitchen",
            )

            await self.store.async_register_device(
                device_id="dev_admin_trk",
                device_name="Admin Phone",
                app_version="2.28.0",
                platform="android",
                fcm_token="tok_admin_trk_1234",
                enabled=True,
                alert_types=["tracker_zone"],
                cooldown_seconds=300,
                locale="vi",
                ha_user_id="ha_admin_trk",
            )
            await self.store.async_register_device(
                device_id="dev_family_trk",
                device_name="Family Phone",
                app_version="2.28.0",
                platform="android",
                fcm_token="tok_family_trk_1234",
                enabled=True,
                alert_types=["tracker_zone"],
                cooldown_seconds=300,
                locale="vi",
                sora_account_id="acc_family_trk",
                sora_session_id="sess_family_trk",
                all_rooms=False,
                allowed_area_ids=["living_room"],
            )
            await self.store.async_update_shared_thresholds(
                {
                    "tracker_zone": {
                        "dev_vf8": {
                            "arrive_home": True,
                            "leave_home": False,
                            "other_zone": True,
                            "theft_guard": True,
                        }
                    }
                }
            )

            # 1. theft_guard leaves home -> sends only to admin (room_scoped kitchen != living_room) with group=security, severity=security
            await self.engine.async_evaluate_state_change(
                "device_tracker.vinfast_vf8",
                State("device_tracker.vinfast_vf8", "home"),
                State("device_tracker.vinfast_vf8", "not_home"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            msg = self.fcm.sent_messages[0]
            self.assertEqual(msg["token"], "tok_admin_trk_1234")
            self.assertEqual(msg["high_priority"], True)
            self.assertEqual(msg["data"]["alert_group"], "security")
            self.assertEqual(msg["data"]["error_code"], "tracker_zone")
            self.assertEqual(msg["data"]["error_detail"], "theft_guard")
            self.assertEqual(msg["data"]["severity"], "security")

            # 2. Enters Office -> clears cooldown on distinct zone transition & sends other_zone
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "device_tracker.vinfast_vf8",
                State("device_tracker.vinfast_vf8", "not_home"),
                State("device_tracker.vinfast_vf8", "Công ty"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["safety_kind"], "other_zone")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "Công ty")

            # 3. Returns home -> recovery reset + arrive_home dispatched
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "device_tracker.vinfast_vf8",
                State("device_tracker.vinfast_vf8", "Công ty"),
                State("device_tracker.vinfast_vf8", "home"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["safety_kind"], "arrive_home")

            # 4. Per-device mute blocks subsequent trigger
            self.fcm.sent_messages.clear()
            from custom_components.hina_companion.push.models import PushThresholds
            await self.store.async_register_device(
                device_id="dev_admin_trk",
                device_name="Admin Phone",
                app_version="2.28.0",
                platform="android",
                fcm_token="tok_admin_trk_1234",
                enabled=True,
                alert_types=["tracker_zone"],
                cooldown_seconds=300,
                locale="vi",
                ha_user_id="ha_admin_trk",
                thresholds=PushThresholds(
                    device_muted_error_codes={"dev_vf8": ["tracker_zone"]}
                ),
            )
            await self.engine.async_evaluate_state_change(
                "device_tracker.vinfast_vf8",
                State("device_tracker.vinfast_vf8", "home"),
                State("device_tracker.vinfast_vf8", "not_home"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

        asyncio.run(_run())

    def test_v2_new_rules_and_migration(self) -> None:
        """Verify tamper, vibration, human_detected (camera vs mmWave opt-in), water_empty, vacuum_error, water_heater_fault, valve_fault, device_offline batch, battery_low, and v1 migration."""
        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)

            # Camera device
            dev_reg.devices["dev_cam"] = dr.DeviceEntry("dev_cam", {(DOMAIN, "cam1")}, name="Camera Cổng", area_id="living_room")
            ent_reg.async_get_or_create("camera", DOMAIN, "cam_stream", device_id="dev_cam", suggested_entity_id="camera.gate", area_id="living_room")
            ent_reg.async_get_or_create("binary_sensor", DOMAIN, "cam_person", device_id="dev_cam", suggested_entity_id="binary_sensor.gate_person", area_id="living_room")

            # Standalone mmWave presence sensor
            dev_reg.devices["dev_mmwave"] = dr.DeviceEntry("dev_mmwave", {(DOMAIN, "mm1")}, name="mmWave Khách", area_id="living_room")
            ent_reg.async_get_or_create("binary_sensor", DOMAIN, "mm_pres", device_id="dev_mmwave", suggested_entity_id="binary_sensor.living_presence", area_id="living_room", device_class="presence")

            # Humidifier (water_empty binary vs % sensor)
            dev_reg.devices["dev_hum"] = dr.DeviceEntry("dev_hum", {(DOMAIN, "hum1")}, name="Máy tạo ẩm", area_id="living_room")
            ent_reg.async_get_or_create("binary_sensor", DOMAIN, "hum_empty", device_id="dev_hum", suggested_entity_id="binary_sensor.bedroom_humidifier_water_empty", area_id="living_room")
            ent_reg.async_get_or_create("sensor", DOMAIN, "hum_level", device_id="dev_hum", suggested_entity_id="sensor.bedroom_humidifier_water_level", area_id="living_room")

            # Vacuum (dock water_shortage must map to vacuum_error, not water_empty)
            dev_reg.devices["dev_vac"] = dr.DeviceEntry("dev_vac", {(DOMAIN, "vac1")}, name="Robot Hút Bụi", area_id="living_room")
            ent_reg.async_get_or_create("vacuum", DOMAIN, "rob", device_id="dev_vac", suggested_entity_id="vacuum.roborock", area_id="living_room")
            ent_reg.async_get_or_create("binary_sensor", DOMAIN, "vac_dock_water", device_id="dev_vac", suggested_entity_id="binary_sensor.roborock_dock_water_shortage", area_id="living_room")

            # Water heater & valve
            dev_reg.devices["dev_wh"] = dr.DeviceEntry("dev_wh", {(DOMAIN, "wh1")}, name="Bình nóng lạnh", area_id="living_room")
            ent_reg.async_get_or_create("water_heater", DOMAIN, "wh", device_id="dev_wh", suggested_entity_id="water_heater.bath", area_id="living_room")
            ent_reg.async_get_or_create("binary_sensor", DOMAIN, "wh_oh", device_id="dev_wh", suggested_entity_id="binary_sensor.bath_overheat", area_id="living_room", device_class="problem")

            dev_reg.devices["dev_valve"] = dr.DeviceEntry("dev_valve", {(DOMAIN, "v1")}, name="Van Gas", area_id="living_room")
            ent_reg.async_get_or_create("valve", DOMAIN, "gv", device_id="dev_valve", suggested_entity_id="valve.kitchen_gas", area_id="living_room")
            ent_reg.async_get_or_create("binary_sensor", DOMAIN, "gv_jam", device_id="dev_valve", suggested_entity_id="binary_sensor.kitchen_gas_jammed", area_id="living_room", device_class="problem")

            # Hub + normal light (offline test)
            dev_reg.devices["dev_hub"] = dr.DeviceEntry("dev_hub", {(DOMAIN, "hub1")}, name="Zigbee Hub", model="SLZB-06", area_id="living_room")
            ent_reg.async_get_or_create("sensor", DOMAIN, "hub_st", device_id="dev_hub", suggested_entity_id="sensor.zigbee_hub_status", area_id="living_room")
            dev_reg.devices["dev_light"] = dr.DeviceEntry("dev_light", {(DOMAIN, "l1")}, name="Đèn bàn", area_id="living_room")
            ent_reg.async_get_or_create("light", DOMAIN, "desk", device_id="dev_light", suggested_entity_id="light.desk", area_id="living_room")

            # Register admin device with mmWave NOT opted in first
            from custom_components.hina_companion.push.models import HomePushPolicy, PushThresholds, UserPushPreferences
            await self.store.async_register_device(
                device_id="admin_v2",
                device_name="Pixel V2",
                app_version="3.0.0",
                platform="android",
                fcm_token="tok_admin_v2",
                enabled=True,
                alert_groups=["safety", "security", "environment", "maintenance", "system"],
                cooldown_seconds=0,
                all_rooms=True,
                thresholds=PushThresholds(device_enabled_error_codes={}),
            )

            # 1) Camera person -> fires; mmWave -> blocked until opt-in; vibration ignores sound
            await self.engine.async_evaluate_state_change(
                "binary_sensor.gate_person", State("binary_sensor.gate_person", "off"), State("binary_sensor.gate_person", "on")
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "human_detected")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_detail"], "camera")
            self.assertNotIn("custom_title", self.fcm.sent_messages[0]["data"])

            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "binary_sensor.living_presence",
                State("binary_sensor.living_presence", "off", {"device_class": "presence"}),
                State("binary_sensor.living_presence", "on", {"device_class": "presence"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            await self.engine.async_evaluate_state_change(
                "binary_sensor.cam_sound",
                State("binary_sensor.cam_sound", "off", {"device_class": "sound"}),
                State("binary_sensor.cam_sound", "on", {"device_class": "sound"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # Opt-in mmWave -> now fires!
            await self.store.async_set_user_prefs(
                "ha:default",
                device_enabled_error_codes={"dev_mmwave": ["human_detected"]},
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.living_presence",
                State("binary_sensor.living_presence", "off", {"device_class": "presence"}),
                State("binary_sensor.living_presence", "on", {"device_class": "presence"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_detail"], "presence")

            # 2) Vacuum dock water_shortage -> vacuum_dock_maintenance (maintenance group, NOT water_empty or vacuum_error), humidifier % ignored, binary water_empty fires
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "binary_sensor.roborock_dock_water_shortage",
                State("binary_sensor.roborock_dock_water_shortage", "off"),
                State("binary_sensor.roborock_dock_water_shortage", "on"),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.bedroom_humidifier_water_level",
                State("sensor.bedroom_humidifier_water_level", "50"),
                State("sensor.bedroom_humidifier_water_level", "0"),
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.bedroom_humidifier_water_empty",
                State("binary_sensor.bedroom_humidifier_water_empty", "off"),
                State("binary_sensor.bedroom_humidifier_water_empty", "on"),
            )
            codes = [m["data"]["error_code"] for m in self.fcm.sent_messages]
            self.assertEqual(codes, ["vacuum_dock_maintenance", "water_empty"])
            self.assertEqual(self.fcm.sent_messages[0]["data"]["alert_group"], "maintenance")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_detail"], "water_shortage")
            self.assertEqual(self.fcm.sent_messages[1]["data"]["alert_group"], "maintenance")

            # 3) Water heater overheat & valve jammed
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "binary_sensor.bath_overheat",
                State("binary_sensor.bath_overheat", "off", {"device_class": "problem"}),
                State("binary_sensor.bath_overheat", "on", {"device_class": "problem"}),
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.kitchen_gas_jammed",
                State("binary_sensor.kitchen_gas_jammed", "off", {"device_class": "problem"}),
                State("binary_sensor.kitchen_gas_jammed", "on", {"device_class": "problem"}),
            )
            self.assertEqual(
                [(m["data"]["error_code"], m["data"]["error_detail"]) for m in self.fcm.sent_messages],
                [("water_heater_fault", "overheat"), ("valve_fault", "jammed")],
            )

            # 4) Device offline eligibility + >=3 batch
            self.engine._startup_grace_seconds = 0.0
            self.engine._offline_batch_window_seconds = 0.0
            self.fcm.sent_messages.clear()
            self.hass.states.async_set("light.desk", "unavailable")
            await self.engine.async_evaluate_state_change(
                "light.desk", State("light.desk", "on"), State("light.desk", "unavailable")
            )
            self.assertEqual(len(self.hass._scheduled_timers), 0)

            for eid in ("camera.gate", "binary_sensor.gate_person"):
                self.hass.states.async_set(eid, "unavailable")
            self.hass.states.async_set("sensor.zigbee_hub_status", "unavailable")
            self.hass.states.async_set("valve.kitchen_gas", "unavailable")
            self.hass.states.async_set("binary_sensor.kitchen_gas_jammed", "unavailable")

            await self.engine.async_evaluate_state_change("camera.gate", State("camera.gate", "idle"), State("camera.gate", "unavailable"))
            await self.engine.async_evaluate_state_change("sensor.zigbee_hub_status", State("sensor.zigbee_hub_status", "ok"), State("sensor.zigbee_hub_status", "unavailable"))
            await self.engine.async_evaluate_state_change("valve.kitchen_gas", State("valve.kitchen_gas", "open"), State("valve.kitchen_gas", "unavailable"))
            self.assertEqual(len(self.hass._scheduled_timers), 3)
            for _, cb in list(self.hass._scheduled_timers):
                cb(None)
            self.hass._scheduled_timers.clear()
            await self.engine._async_flush_offline_batch()
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "device_offline")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_detail"], "batch")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "3")

            # 5) Legacy v1 -> v2 migration
            pol = HomePushPolicy.from_dict(
                {"alert_scopes": {"temp": "all_users"}, "home_mandatory_enabled": {"safety": False}}
            )
            self.assertEqual(pol.group_scopes["environment"], "all_users")
            self.assertFalse(pol.home_mandatory_groups["safety"])
            up = UserPushPreferences.from_dict(
                {"alert_types": ["siren", "temp"], "device_muted_alert_types": {"d1": ["safety"]}}
            )
            self.assertEqual(up.alert_groups, ["safety", "environment"])
            self.assertEqual(up.device_muted_error_codes["d1"], ["smoke", "gas", "co", "water_leak"])

            # 6) Tamper + tamper_alarm suppression, vibration vs glass_break, battery_low hysteresis/ignore, offline grace/recovery
            dev_reg.devices["dev_lock"] = dr.DeviceEntry("dev_lock", {(DOMAIN, "lk1")}, name="Khóa Cửa", area_id="living_room")
            ent_reg.async_get_or_create("binary_sensor", DOMAIN, "lk_tamper", device_id="dev_lock", suggested_entity_id="binary_sensor.door_tamper", area_id="living_room", device_class="tamper")
            ent_reg.async_get_or_create("switch", DOMAIN, "lk_tamper_sw", device_id="dev_lock", suggested_entity_id="switch.door_tamper_alarm", area_id="living_room")
            ent_reg.async_get_or_create("binary_sensor", DOMAIN, "win_glass", device_id="dev_lock", suggested_entity_id="binary_sensor.window_glass_break", area_id="living_room", device_class="vibration")
            ent_reg.async_get_or_create("sensor", DOMAIN, "lk_batt", device_id="dev_lock", suggested_entity_id="sensor.door_lock_battery", area_id="living_room", device_class="battery")

            dev_reg.devices["dev_phone"] = dr.DeviceEntry("dev_phone", {("mobile_app", "pixel")}, name="Pixel Phone", area_id="living_room")
            ent_reg.async_get_or_create("sensor", "mobile_app", "ph_batt", device_id="dev_phone", suggested_entity_id="sensor.pixel_battery_level", area_id="living_room", device_class="battery")

            self.fcm.sent_messages.clear()
            self.hass.states.async_set("switch.door_tamper_alarm", "off")
            await self.engine.async_evaluate_state_change(
                "binary_sensor.door_tamper",
                State("binary_sensor.door_tamper", "off", {"device_class": "tamper"}),
                State("binary_sensor.door_tamper", "on", {"device_class": "tamper"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            self.hass.states.async_set("switch.door_tamper_alarm", "on")
            await self.engine.async_evaluate_state_change(
                "binary_sensor.door_tamper",
                State("binary_sensor.door_tamper", "off", {"device_class": "tamper"}),
                State("binary_sensor.door_tamper", "on", {"device_class": "tamper"}),
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.window_glass_break",
                State("binary_sensor.window_glass_break", "off", {"device_class": "vibration"}),
                State("binary_sensor.window_glass_break", "on", {"device_class": "vibration"}),
            )
            self.assertEqual(
                [m["data"]["error_code"] for m in self.fcm.sent_messages],
                ["tamper", "vibration"],
            )

            # Battery <= 15% triggers once, <= 12% skips, >= 25% resets, mobile_app ignored
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.pixel_battery_level",
                State("sensor.pixel_battery_level", "50", {"device_class": "battery"}),
                State("sensor.pixel_battery_level", "10", {"device_class": "battery"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            await self.engine.async_evaluate_state_change(
                "sensor.door_lock_battery",
                State("sensor.door_lock_battery", "40", {"device_class": "battery"}),
                State("sensor.door_lock_battery", "14", {"device_class": "battery"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.door_lock_battery",
                State("sensor.door_lock_battery", "14", {"device_class": "battery"}),
                State("sensor.door_lock_battery", "10", {"device_class": "battery"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "battery_low")

            await self.engine.async_evaluate_state_change(
                "sensor.door_lock_battery",
                State("sensor.door_lock_battery", "10", {"device_class": "battery"}),
                State("sensor.door_lock_battery", "30", {"device_class": "battery"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.door_lock_battery",
                State("sensor.door_lock_battery", "30", {"device_class": "battery"}),
                State("sensor.door_lock_battery", "12", {"device_class": "battery"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 2)

            # Offline startup grace suppresses; online recovery cancels without online push
            self.fcm.sent_messages.clear()
            self.hass.states.async_set("sensor.zigbee_hub_status", "ok")
            await self.engine.async_evaluate_state_change(
                "sensor.zigbee_hub_status",
                State("sensor.zigbee_hub_status", "unavailable"),
                State("sensor.zigbee_hub_status", "ok"),
            )
            self.engine._started_at_monotonic = time.monotonic()
            self.engine._startup_grace_seconds = 180.0
            self.hass.states.async_set("sensor.zigbee_hub_status", "unavailable")
            await self.engine.async_evaluate_state_change(
                "sensor.zigbee_hub_status",
                State("sensor.zigbee_hub_status", "ok"),
                State("sensor.zigbee_hub_status", "unavailable"),
            )
            self.assertEqual(len(self.hass._scheduled_timers), 0)

            self.engine._startup_grace_seconds = 0.0
            self.hass.states.async_set("sensor.zigbee_hub_status", "ok")
            await self.engine.async_evaluate_state_change(
                "sensor.zigbee_hub_status",
                State("sensor.zigbee_hub_status", "unavailable"),
                State("sensor.zigbee_hub_status", "ok"),
            )
            self.hass.states.async_set("sensor.zigbee_hub_status", "unavailable")
            await self.engine.async_evaluate_state_change(
                "sensor.zigbee_hub_status",
                State("sensor.zigbee_hub_status", "ok"),
                State("sensor.zigbee_hub_status", "unavailable"),
            )
            self.assertEqual(len(self.hass._scheduled_timers), 1)
            self.hass.states.async_set("sensor.zigbee_hub_status", "ok")
            await self.engine.async_evaluate_state_change(
                "sensor.zigbee_hub_status",
                State("sensor.zigbee_hub_status", "unavailable"),
                State("sensor.zigbee_hub_status", "ok"),
            )
            self.assertNotIn("dev_hub", self.engine._offline_timers)
            for _, cb in list(self.hass._scheduled_timers):
                cb(None)
            self.hass._scheduled_timers.clear()
            await self.engine._async_flush_offline_batch()
            self.assertEqual(len(self.fcm.sent_messages), 0)

        asyncio.run(_run())

    def test_doorbell_ring_push_all_profiles_siren_guard_and_mute(self) -> None:
        """DOOR_BELL presses emit `doorbell_ring` (SECURITY) across profiles without hijacking siren or offline."""
        async def _run() -> None:
            from custom_components.hina_companion.push.models import PushThresholds

            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)

            # 1. Combo SMART_DOORBELL_CHIME (event + siren)
            dev_reg.devices["dev_combo_db"] = dr.DeviceEntry(
                "dev_combo_db", {(DOMAIN, "combo_db")}, name="Chuong cua Cong", area_id="living"
            )
            ent_reg.async_get_or_create(
                "event", DOMAIN, "front_doorbell",
                device_id="dev_combo_db", suggested_entity_id="event.front_doorbell",
                area_id="living", original_device_class="doorbell",
            )
            ent_reg.async_get_or_create(
                "siren", DOMAIN, "front_doorbell_chime",
                device_id="dev_combo_db", suggested_entity_id="siren.front_doorbell_chime",
                area_id="living",
            )

            # 2. Pure INDOOR_CHIME (siren only, no event/binary trigger)
            dev_reg.devices["dev_indoor_chime"] = dr.DeviceEntry(
                "dev_indoor_chime", {(DOMAIN, "indoor_chime")}, name="Loa chuong Phong khach", area_id="living"
            )
            ent_reg.async_get_or_create(
                "siren", DOMAIN, "living_chime",
                device_id="dev_indoor_chime", suggested_entity_id="siren.living_chime",
                area_id="living",
            )

            # 3. Wireless binary_sensor doorbell & Z2M action sensor
            dev_reg.devices["dev_bin_db"] = dr.DeviceEntry(
                "dev_bin_db", {(DOMAIN, "bin_db")}, name="Cong sau", area_id="living"
            )
            ent_reg.async_get_or_create(
                "binary_sensor", DOMAIN, "gate_doorbell",
                device_id="dev_bin_db", suggested_entity_id="binary_sensor.gate_doorbell",
                area_id="living", original_device_class="doorbell",
            )
            dev_reg.devices["dev_z2m_db"] = dr.DeviceEntry(
                "dev_z2m_db", {(DOMAIN, "z2m_db")}, name="Nut chuong San thuong", area_id="living"
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "terrace_doorbell_action",
                device_id="dev_z2m_db", suggested_entity_id="sensor.terrace_doorbell_action",
                area_id="living",
            )

            await self.store.async_register_device(
                device_id="dev_phone_db",
                device_name="Pixel 9",
                app_version="2.36.0",
                platform="android",
                fcm_token="tok_db_1234",
                enabled=True,
                alert_types=["doorbell_ring", "siren"],
                cooldown_seconds=300,
                locale="vi",
                ha_user_id="ha_admin_db",
            )

            # Cold start & identical echo on event.* ignored
            await self.engine.async_evaluate_state_change(
                "event.front_doorbell",
                None,
                State("event.front_doorbell", "2026-12-13T09:00:00Z", {"device_class": "doorbell", "event_type": "press"}),
            )
            await self.engine.async_evaluate_state_change(
                "event.front_doorbell",
                State("event.front_doorbell", "2026-12-13T09:00:00Z", {"device_class": "doorbell"}),
                State("event.front_doorbell", "2026-12-13T09:00:00Z", {"device_class": "doorbell", "event_type": "press"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # Real event.* press fires doorbell_ring (SECURITY)
            await self.engine.async_evaluate_state_change(
                "event.front_doorbell",
                State("event.front_doorbell", "2026-12-13T09:00:00Z", {"device_class": "doorbell"}),
                State("event.front_doorbell", "2026-12-13T09:05:00Z", {"device_class": "doorbell", "event_type": "press"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            msg = self.fcm.sent_messages[0]
            self.assertTrue(msg["high_priority"])
            self.assertEqual(msg["data"]["error_code"], "doorbell_ring")
            self.assertEqual(msg["data"]["alert_group"], "security")
            self.assertEqual(msg["data"]["severity"], "security")
            self.assertEqual(msg["data"]["error_detail"], "press")

            # Combo chime siren turning on must NOT emit `siren` and must NOT duplicate `doorbell_ring`
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "siren.front_doorbell_chime",
                State("siren.front_doorbell_chime", "off"),
                State("siren.front_doorbell_chime", "on"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

            # Combo doorbell must NOT be eligible for `device_offline`
            combo_meta = self.engine._resolve_entity_metadata("siren.front_doorbell_chime", State("siren.front_doorbell_chime", "off"))
            self.assertFalse(self.engine._is_eligible_offline_device(combo_meta))

            # Pure INDOOR_CHIME emits `doorbell_ring` (not `siren`)
            await self.engine.async_evaluate_state_change(
                "siren.living_chime",
                State("siren.living_chime", "off"),
                State("siren.living_chime", "on"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "doorbell_ring")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_detail"], "chime")

            # binary_sensor doorbell & Z2M _action sensor emit `doorbell_ring`
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "binary_sensor.gate_doorbell",
                State("binary_sensor.gate_doorbell", "off", {"device_class": "doorbell"}),
                State("binary_sensor.gate_doorbell", "on", {"device_class": "doorbell"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.terrace_doorbell_action",
                State("sensor.terrace_doorbell_action", ""),
                State("sensor.terrace_doorbell_action", "double"),
            )
            self.assertEqual([m["data"]["error_code"] for m in self.fcm.sent_messages], ["doorbell_ring", "doorbell_ring"])
            self.assertEqual(self.fcm.sent_messages[1]["data"]["error_detail"], "double")

            # Muting with legacy alias `doorbell` suppresses delivery
            self.fcm.sent_messages.clear()
            await self.store.async_register_device(
                device_id="dev_phone_db",
                device_name="Pixel 9",
                app_version="2.36.0",
                platform="android",
                fcm_token="tok_db_1234",
                enabled=True,
                alert_types=["doorbell_ring"],
                cooldown_seconds=300,
                locale="vi",
                ha_user_id="ha_admin_db",
                thresholds=PushThresholds(
                    device_muted_error_codes={"dev_bin_db": ["doorbell"]}
                ),
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.gate_doorbell",
                State("binary_sensor.gate_doorbell", "off", {"device_class": "doorbell"}),
                State("binary_sensor.gate_doorbell", "on", {"device_class": "doorbell"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)

        asyncio.run(_run())

    def test_water_level_and_soil_moisture_alerts_and_anti_confusion(self) -> None:
        """Verify water level & soil moisture rules, 30-min overwatered timer, SUMP skip, and anti-confusion guards."""

        async def _run() -> None:
            from custom_components.hina_companion.push.models import (
                HomeDeviceThresholds,
                PushThresholds,
            )

            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)

            # 1. Rooftop Water Tank (STORAGE_TANK)
            dev_reg.devices["dev_tank"] = dr.DeviceEntry(
                "dev_tank", {(DOMAIN, "tank1")}, name="Bon nuoc San thuong", area_id="rooftop"
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "tank_lvl", device_id="dev_tank",
                suggested_entity_id="sensor.rooftop_tank_liquid_level_percent", area_id="rooftop",
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "tank_temp", device_id="dev_tank",
                suggested_entity_id="sensor.rooftop_tank_water_temperature", area_id="rooftop",
                device_class="temperature",
            )

            # 2. Basement Sump (DRAINAGE_SUMP)
            dev_reg.devices["dev_sump"] = dr.DeviceEntry(
                "dev_sump", {(DOMAIN, "sump1")}, name="Ho ga Tang ham", area_id="basement"
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "sump_lvl", device_id="dev_sump",
                suggested_entity_id="sensor.basement_sump_water_level", area_id="basement",
            )

            # 3. Tuya Soil Moisture Sensor wrongly tagged device_class=humidity
            dev_reg.devices["dev_soil"] = dr.DeviceEntry(
                "dev_soil", {(DOMAIN, "soil1")}, name="Cam bien Dat Monstera", area_id="balcony"
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "soil_m", device_id="dev_soil",
                suggested_entity_id="sensor.monstera_soil_moisture", area_id="balcony",
                device_class="humidity",
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "soil_t", device_id="dev_soil",
                suggested_entity_id="sensor.monstera_soil_temperature", area_id="balcony",
                device_class="temperature",
            )

            await self.store.async_update_shared_thresholds(
                {
                    "water_level": {
                        "dev_tank": {
                            "mode": "storage_tank",
                            "low_percent": 20,
                            "critical_low_percent": 10,
                            "overflow_percent": 95,
                        },
                        "dev_sump": {
                            "mode": "drainage_sump",
                            "low_percent": 70,
                            "critical_low_percent": 10,
                            "overflow_percent": 85,
                        },
                    },
                    "soil_moisture": {
                        "dev_soil": {
                            "min_moisture": 30,
                            "critical_dry_moisture": 18,
                            "max_moisture": 65,
                            "overwatered_delay_minutes": 30,
                        }
                    },
                }
            )

            await self.store.async_register_device(
                device_id="dev_admin",
                device_name="Pixel Admin",
                app_version="2.37.0",
                platform="android",
                fcm_token="tok_admin",
                enabled=True,
                alert_groups=["safety", "security", "environment", "system"],
                cooldown_seconds=0,
                all_rooms=True,
            )

            # A. Offline eligibility: WATER_LEVEL -> True, SOIL_MOISTURE -> False
            tank_meta = self.engine._resolve_entity_metadata(
                "sensor.rooftop_tank_liquid_level_percent",
                State("sensor.rooftop_tank_liquid_level_percent", "50", {"unit_of_measurement": "%"}),
            )
            soil_meta = self.engine._resolve_entity_metadata(
                "sensor.monstera_soil_moisture",
                State("sensor.monstera_soil_moisture", "45", {"device_class": "humidity", "unit_of_measurement": "%"}),
            )
            self.assertTrue(self.engine._is_eligible_offline_device(tank_meta))
            self.assertFalse(self.engine._is_eligible_offline_device(soil_meta))

            # B. Water tank low -> hysteresis -> overflow (and never fires water_full/temp)
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.rooftop_tank_liquid_level_percent",
                State("sensor.rooftop_tank_liquid_level_percent", "50", {"unit_of_measurement": "%"}),
                State("sensor.rooftop_tank_liquid_level_percent", "18", {"unit_of_measurement": "%"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.rooftop_tank_liquid_level_percent",
                State("sensor.rooftop_tank_liquid_level_percent", "18", {"unit_of_measurement": "%"}),
                State("sensor.rooftop_tank_liquid_level_percent", "22", {"unit_of_measurement": "%"}),
            )  # still within hysteresis (20 + 5 = 25) -> should NOT re-fire or reset; stays suppressed
            await self.engine.async_evaluate_state_change(
                "sensor.rooftop_tank_liquid_level_percent",
                State("sensor.rooftop_tank_liquid_level_percent", "22", {"unit_of_measurement": "%"}),
                State("sensor.rooftop_tank_liquid_level_percent", "96", {"unit_of_measurement": "%"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.rooftop_tank_water_temperature",
                State("sensor.rooftop_tank_water_temperature", "25", {"device_class": "temperature"}),
                State("sensor.rooftop_tank_water_temperature", "42", {"device_class": "temperature"}),
            )
            self.assertEqual(
                [(m["data"]["error_code"], m["data"]["error_detail"]) for m in self.fcm.sent_messages],
                [("water_level_low", "low"), ("water_level_overflow", "tank_overflow")],
            )

            # C. Drainage sump: low level is safe (no water_level_low); >=85% fires sump_flood
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.basement_sump_water_level",
                State("sensor.basement_sump_water_level", "50", {"unit_of_measurement": "%"}),
                State("sensor.basement_sump_water_level", "5", {"unit_of_measurement": "%"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 0)
            await self.engine.async_evaluate_state_change(
                "sensor.basement_sump_water_level",
                State("sensor.basement_sump_water_level", "5", {"unit_of_measurement": "%"}),
                State("sensor.basement_sump_water_level", "88", {"unit_of_measurement": "%"}),
            )
            self.assertEqual(
                [(m["data"]["error_code"], m["data"]["error_detail"]) for m in self.fcm.sent_messages],
                [("water_level_overflow", "sump_flood")],
            )

            # D. Soil moisture: dry -> temperature guarded -> overwatered 30m cancel on drop -> sustained fires
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.monstera_soil_moisture",
                State("sensor.monstera_soil_moisture", "45", {"device_class": "humidity", "unit_of_measurement": "%"}),
                State("sensor.monstera_soil_moisture", "24", {"device_class": "humidity", "unit_of_measurement": "%"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.monstera_soil_temperature",
                State("sensor.monstera_soil_temperature", "25", {"device_class": "temperature"}),
                State("sensor.monstera_soil_temperature", "41", {"device_class": "temperature"}),
            )
            self.assertEqual(
                [(m["data"]["error_code"], m["data"]["error_detail"]) for m in self.fcm.sent_messages],
                [("soil_moisture_low", "dry")],
            )

            # Overwatered: schedule timer, then drop below max -> timer cancels
            self.fcm.sent_messages.clear()
            self.hass._scheduled_timers.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.monstera_soil_moisture",
                State("sensor.monstera_soil_moisture", "50", {"device_class": "humidity", "unit_of_measurement": "%"}),
                State("sensor.monstera_soil_moisture", "82", {"device_class": "humidity", "unit_of_measurement": "%"}),
            )
            self.assertEqual(len(self.hass._scheduled_timers), 1)
            await self.engine.async_evaluate_state_change(
                "sensor.monstera_soil_moisture",
                State("sensor.monstera_soil_moisture", "82", {"device_class": "humidity", "unit_of_measurement": "%"}),
                State("sensor.monstera_soil_moisture", "58", {"device_class": "humidity", "unit_of_measurement": "%"}),
            )
            self.assertEqual(len(self.engine._soil_overwater_timers), 0)

            # Overwatered sustained for 30 mins -> timer fires
            self.hass._scheduled_timers.clear()
            self.hass.states.async_set(
                "sensor.monstera_soil_moisture", "84", {"device_class": "humidity", "unit_of_measurement": "%"}
            )
            await self.engine.async_evaluate_state_change(
                "sensor.monstera_soil_moisture",
                State("sensor.monstera_soil_moisture", "58", {"device_class": "humidity", "unit_of_measurement": "%"}),
                State("sensor.monstera_soil_moisture", "84", {"device_class": "humidity", "unit_of_measurement": "%"}),
            )
            self.assertEqual(len(self.hass._scheduled_timers), 1)
            _, cb = self.hass._scheduled_timers.pop(0)
            cb(None)
            await asyncio.sleep(0.05)
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "soil_moisture_high")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_detail"], "overwatered")

            # E. Room-scoped Family filtering for environment alerts
            self.fcm.sent_messages.clear()
            await self.store.async_register_device(
                device_id="dev_family_no_balcony",
                device_name="Family Phone",
                app_version="2.37.0",
                platform="android",
                fcm_token="tok_family",
                enabled=True,
                alert_groups=["safety", "security", "environment", "system"],
                cooldown_seconds=0,
                all_rooms=False,
                allowed_area_ids=["living_room"],
            )
            await self.engine.async_evaluate_state_change(
                "sensor.monstera_soil_moisture",
                State("sensor.monstera_soil_moisture", "50", {"device_class": "humidity", "unit_of_measurement": "%"}),
                State("sensor.monstera_soil_moisture", "15", {"device_class": "humidity", "unit_of_measurement": "%"}),
            )
            # Only admin receives `soil_moisture_low` (balcony not in living_room for family)
            self.assertEqual(
                [m["token"] for m in self.fcm.sent_messages],
                ["tok_admin"],
            )

        asyncio.run(_run())

    def test_printer_3d_alerts_ams_via_device_and_anti_confusion_guard(self) -> None:
        async def _run() -> None:
            await self.store.async_set_config(
                FcmServiceAccountConfig(
                    project_id="sora-test",
                    client_email="fcm@sora-test.iam.gserviceaccount.com",
                    private_key="dummy-key",
                )
            )
            await self.store.async_register_device(
                device_id="dev_admin_printer",
                device_name="Admin Phone",
                app_version="2.38.0",
                platform="android",
                fcm_token="tok_admin",
                enabled=True,
                alert_groups=["safety", "security", "environment", "system"],
                cooldown_seconds=0,
                all_rooms=True,
            )

            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)
            area_reg = ar.async_get(self.hass)
            area_reg.async_get_or_create("Office")
            office_area = next(a for a in area_reg.areas.values() if a.name == "Office")

            dev_reg.devices["dev_x1c"] = dr.DeviceEntry(
                id="dev_x1c",
                identifiers={("bambu_lab", "x1c_001")},
                name="Bambu Lab X1 Carbon",
                manufacturer="Bambu Lab",
                model="X1 Carbon",
                area_id=office_area.id,
            )
            dev_reg.devices["dev_ams_1"] = dr.DeviceEntry(
                id="dev_ams_1",
                identifiers={("bambu_lab", "ams_001")},
                name="AMS 1",
                manufacturer="Bambu Lab",
                model="AMS",
                via_device_id="dev_x1c",
            )

            ent_reg.async_get_or_create("sensor", "bambu_lab", "x1c_print_status", suggested_object_id="x1c_print_status", device_id="dev_x1c")
            ent_reg.async_get_or_create("sensor", "bambu_lab", "x1c_task_name", suggested_object_id="x1c_task_name", device_id="dev_x1c")
            ent_reg.async_get_or_create("sensor", "bambu_lab", "x1c_current_stage", suggested_object_id="x1c_current_stage", device_id="dev_x1c")
            ent_reg.async_get_or_create("sensor", "bambu_lab", "x1c_nozzle_temp", suggested_object_id="x1c_nozzle_temperature", device_id="dev_x1c", original_device_class="temperature")
            ent_reg.async_get_or_create("sensor", "bambu_lab", "x1c_bed_temp", suggested_object_id="x1c_bed_temperature", device_id="dev_x1c", original_device_class="temperature")
            ent_reg.async_get_or_create("binary_sensor", "bambu_lab", "x1c_hms_errors", suggested_object_id="x1c_hms_errors", device_id="dev_x1c")
            ent_reg.async_get_or_create("camera", "bambu_lab", "x1c_camera", suggested_object_id="x1c_camera", device_id="dev_x1c")
            ent_reg.async_get_or_create("binary_sensor", "bambu_lab", "x1c_person", suggested_object_id="x1c_person", device_id="dev_x1c", original_device_class="motion")

            ent_reg.async_get_or_create("sensor", "bambu_lab", "ams_1_temp", suggested_object_id="ams_1_ams_temperature", device_id="dev_ams_1", original_device_class="temperature")
            ent_reg.async_get_or_create("sensor", "bambu_lab", "ams_1_hum_idx", suggested_object_id="ams_1_humidity_index", device_id="dev_ams_1")
            ent_reg.async_get_or_create("sensor", "bambu_lab", "ams_1_hum_pct", suggested_object_id="ams_1_ams_humidity", device_id="dev_ams_1", original_device_class="humidity")

            self.hass.states.async_set("sensor.x1c_task_name", "Gridfinity_v2.3mf")

            # A. Anti-confusion: nozzle 220°C, bed 60°C, AMS drying 55°C, AMS dry 18%, camera motion, offline -> ZERO alerts!
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.x1c_nozzle_temperature",
                State("sensor.x1c_nozzle_temperature", "28", {"device_class": "temperature"}),
                State("sensor.x1c_nozzle_temperature", "220", {"device_class": "temperature"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.x1c_bed_temperature",
                State("sensor.x1c_bed_temperature", "26", {"device_class": "temperature"}),
                State("sensor.x1c_bed_temperature", "60", {"device_class": "temperature"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.ams_1_ams_temperature",
                State("sensor.ams_1_ams_temperature", "28", {"device_class": "temperature"}),
                State("sensor.ams_1_ams_temperature", "55", {"device_class": "temperature"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.ams_1_ams_humidity",
                State("sensor.ams_1_ams_humidity", "32", {"device_class": "humidity"}),
                State("sensor.ams_1_ams_humidity", "18", {"device_class": "humidity"}),
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.x1c_person",
                State("binary_sensor.x1c_person", "off", {"device_class": "motion"}),
                State("binary_sensor.x1c_person", "on", {"device_class": "motion"}),
            )
            meta_x1c = self.engine._resolve_entity_metadata("sensor.x1c_print_status", State("sensor.x1c_print_status", "unavailable"))
            self.assertFalse(self.engine._is_eligible_offline_device(meta_x1c))
            self.assertEqual(self.fcm.sent_messages, [])

            # B. Print finished: running -> finish (and idle -> finish is ignored)
            await self.engine.async_evaluate_state_change(
                "sensor.x1c_print_status",
                State("sensor.x1c_print_status", "idle"),
                State("sensor.x1c_print_status", "finish"),
            )
            self.assertEqual(self.fcm.sent_messages, [])

            await self.engine.async_evaluate_state_change(
                "sensor.x1c_print_status",
                State("sensor.x1c_print_status", "running"),
                State("sensor.x1c_print_status", "finish"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "printer_3d_finished")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "Gridfinity_v2.3mf")

            # C. Error alerts: HMS off->on, current_stage -> paused_filament_runout, thermal malfunction
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "binary_sensor.x1c_hms_errors",
                State("binary_sensor.x1c_hms_errors", "off"),
                State("binary_sensor.x1c_hms_errors", "on"),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.x1c_current_stage",
                State("sensor.x1c_current_stage", "printing"),
                State("sensor.x1c_current_stage", "paused_filament_runout"),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.x1c_current_stage",
                State("sensor.x1c_current_stage", "paused_filament_runout"),
                State("sensor.x1c_current_stage", "paused_nozzle_temperature_malfunction"),
            )
            self.assertEqual(
                [(m["data"]["error_code"], m["data"]["error_detail"]) for m in self.fcm.sent_messages],
                [
                    ("printer_3d_error", "hms_error"),
                    ("printer_3d_error", "filament_runout"),
                    ("printer_3d_error", "thermal_fault"),
                ],
            )

            # D. AMS high humidity (inverted index: 5=A driest .. 1=E wettest), inherited Office room
            self.fcm.sent_messages.clear()
            for dry_state in ("5", "4", "3", "0"):
                await self.engine.async_evaluate_state_change(
                    "sensor.ams_1_humidity_index",
                    State("sensor.ams_1_humidity_index", "5"),
                    State("sensor.ams_1_humidity_index", dry_state),
                )
            self.assertEqual(self.fcm.sent_messages, [])

            await self.engine.async_evaluate_state_change(
                "sensor.ams_1_humidity_index",
                State("sensor.ams_1_humidity_index", "4"),
                State("sensor.ams_1_humidity_index", "2"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "printer_3d_ams_humidity")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_detail"], "high_humidity")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "D")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_unit"], "level")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["room_name"], "Office")

            # Recovery at C/B/A clears cooldown, then E ("Mức E") alerts with metric_value="E"
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.ams_1_humidity_index",
                State("sensor.ams_1_humidity_index", "2"),
                State("sensor.ams_1_humidity_index", "4"),
            )
            self.assertEqual(self.fcm.sent_messages, [])
            await self.engine.async_evaluate_state_change(
                "sensor.ams_1_humidity_index",
                State("sensor.ams_1_humidity_index", "4"),
                State("sensor.ams_1_humidity_index", "Mức E"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "printer_3d_ams_humidity")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "E")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_unit"], "level")

        asyncio.run(_run())

    def test_printer_3d_temp_humidity_anti_confusion_variants(self) -> None:
        """Unmerged MQTT/template/Vietnamese 3D printer & AMS sensors never fire room temp/humidity alerts."""
        async def _run() -> None:
            await self.store.async_set_config(
                FcmServiceAccountConfig(
                    project_id="sora-test",
                    client_email="fcm@sora-test.iam.gserviceaccount.com",
                    private_key="dummy-key",
                )
            )
            await self.store.async_register_device(
                device_id="dev_admin_printer_variants",
                device_name="Admin Phone",
                app_version="2.38.0",
                platform="android",
                fcm_token="tok_admin_variants",
                enabled=True,
                alert_groups=["safety", "security", "environment", "system"],
                cooldown_seconds=0,
                all_rooms=True,
            )

            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)

            # 1. Unmerged/MQTT AMS device without via_device_id
            dev_reg.devices["dev_ams_mqtt"] = dr.DeviceEntry(
                id="dev_ams_mqtt",
                identifiers={("mqtt", "ams_mqtt_1")},
                name="AMS 1",
            )
            ent_reg.async_get_or_create(
                "sensor",
                "mqtt",
                "ams_mqtt_temp",
                suggested_object_id="ams_1_temperature",
                device_id="dev_ams_mqtt",
                original_device_class="temperature",
            )
            ent_reg.async_get_or_create(
                "sensor",
                "mqtt",
                "ams_mqtt_hum",
                suggested_object_id="ams_1_humidity",
                device_id="dev_ams_mqtt",
                original_device_class="humidity",
            )

            # 2. Device matched only by device_name ("Bambu Lab P1S")
            dev_reg.devices["dev_p1s_mqtt"] = dr.DeviceEntry(
                id="dev_p1s_mqtt",
                identifiers={("mqtt", "p1s_mqtt_1")},
                name="Bambu Lab P1S",
            )
            ent_reg.async_get_or_create(
                "sensor",
                "mqtt",
                "p1s_custom_box_temp",
                suggested_object_id="custom_box_temp",
                device_id="dev_p1s_mqtt",
                original_device_class="temperature",
            )

            # 3. Entities matched by translation_key
            ent_reg.async_get_or_create(
                "sensor",
                "mqtt",
                "custom_p1",
                suggested_object_id="custom_p1",
                original_device_class="temperature",
                translation_key="nozzle_temperature",
            )
            ent_reg.async_get_or_create(
                "sensor",
                "mqtt",
                "custom_ams_idx",
                suggested_object_id="custom_ams_idx",
                translation_key="humidity_index",
            )

            self.fcm.sent_messages.clear()

            # Unmerged AMS temperature (drying 55°C) & dry humidity (18%) -> ZERO alerts
            await self.engine.async_evaluate_state_change(
                "sensor.ams_1_temperature",
                State("sensor.ams_1_temperature", "28", {"device_class": "temperature"}),
                State("sensor.ams_1_temperature", "55", {"device_class": "temperature"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.ams_1_humidity",
                State("sensor.ams_1_humidity", "35", {"device_class": "humidity"}),
                State("sensor.ams_1_humidity", "18", {"device_class": "humidity"}),
            )
            self.assertEqual(self.fcm.sent_messages, [])

            # Unmerged AMS high humidity (56%) -> printer_3d_ams_humidity (NOT humidity)
            await self.engine.async_evaluate_state_change(
                "sensor.ams_1_humidity",
                State("sensor.ams_1_humidity", "18", {"device_class": "humidity"}),
                State("sensor.ams_1_humidity", "56", {"device_class": "humidity"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "printer_3d_ams_humidity")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "56")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_unit"], "%")

            # Standalone / Vietnamese / model-prefixed / device-name / translation_key sensors -> ZERO alerts
            self.fcm.sent_messages.clear()
            suppressed_cases = [
                ("sensor.p1s_01p00a_temperature", "25", "62", {"device_class": "temperature"}),
                ("sensor.x1c_nozzle_temp", "25", "220", {"device_class": "temperature"}),
                ("sensor.ams_2_pro_temperature", "28", "55", {"device_class": "temperature"}),
                ("sensor.may_in_3d_nhiet_do_dau_phun", "28", "215", {"device_class": "temperature"}),
                ("sensor.ams_1_nhiet_do", "26", "50", {"device_class": "temperature"}),
                ("sensor.ams_1_do_am", "30", "15", {"device_class": "humidity"}),
                (
                    "sensor.custom_sensor_t1",
                    "28",
                    "210",
                    {"device_class": "temperature", "friendly_name": "Nhiệt độ đầu phun"},
                ),
                ("sensor.custom_box_temp", "28", "58", {"device_class": "temperature"}),
                ("sensor.custom_p1", "28", "220", {"device_class": "temperature"}),
                ("sensor.custom_ams_idx", "5", "4", {}),
            ]
            for eid, old_val, new_val, attrs in suppressed_cases:
                await self.engine.async_evaluate_state_change(
                    eid,
                    State(eid, old_val, attrs),
                    State(eid, new_val, attrs),
                )
            self.assertEqual(self.fcm.sent_messages, [])

            # translation_key="humidity_index" at level 2 -> printer_3d_ams_humidity (metric_value="D")
            await self.engine.async_evaluate_state_change(
                "sensor.custom_ams_idx",
                State("sensor.custom_ams_idx", "4"),
                State("sensor.custom_ams_idx", "2"),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            self.assertEqual(self.fcm.sent_messages[0]["data"]["error_code"], "printer_3d_ams_humidity")
            self.assertEqual(self.fcm.sent_messages[0]["data"]["metric_value"], "D")

            # Non-regression: normal room sensors (including substring traps like amsterdam / dreams) MUST still alert
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.living_room_temperature",
                State("sensor.living_room_temperature", "25", {"device_class": "temperature", "friendly_name": "Cảm biến phòng khách"}),
                State("sensor.living_room_temperature", "36", {"device_class": "temperature", "friendly_name": "Cảm biến phòng khách"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.amsterdam_temperature",
                State("sensor.amsterdam_temperature", "25", {"device_class": "temperature", "friendly_name": "Cảm biến Amsterdam"}),
                State("sensor.amsterdam_temperature", "36", {"device_class": "temperature", "friendly_name": "Cảm biến Amsterdam"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.dreams_humidity",
                State("sensor.dreams_humidity", "50", {"device_class": "humidity", "friendly_name": "Cảm biến Dreams"}),
                State("sensor.dreams_humidity", "82", {"device_class": "humidity", "friendly_name": "Cảm biến Dreams"}),
            )
            self.assertEqual(
                [(m["data"]["error_code"], m["data"]["entity_id"]) for m in self.fcm.sent_messages],
                [
                    ("temp", "sensor.living_room_temperature"),
                    ("temp", "sensor.amsterdam_temperature"),
                    ("humidity", "sensor.dreams_humidity"),
                ],
            )

        asyncio.run(_run())

    def test_white_label_override_labels_and_family_push_aliases(self) -> None:
        """PushAlertEngine matches white-label <ns>_type_* labels, and push WS/service accept family_* keys."""
        async def _run() -> None:
            await self.store.async_set_config(
                FcmServiceAccountConfig(
                    project_id="hina-test",
                    client_email="fcm@hina-test.iam.gserviceaccount.com",
                    private_key="dummy-key",
                )
            )
            auth_mgr = SoraAuthStoreManager(self.hass)
            await auth_mgr.async_load()
            self.hass.data.setdefault(DOMAIN, {})["auth_manager"] = auth_mgr
            acc = await auth_mgr.async_create_account(
                username="wl_user",
                display_name="WhiteLabel User",
                password="secret123",
                enabled=True,
                permissions=SoraPermissions(all_rooms=True, modify_devices=True),
            )
            acc_id = acc["account_id"]
            login_res = await auth_mgr.async_login("wl_user", "secret123", "Flutter Phone")
            fam_token = login_res["family_token"]

            reg_res = await dispatch_ws(
                self.hass,
                {
                    "id": 1,
                    "type": WS_TYPE_PUSH_REGISTER,
                    "device_id": "ios_dev_wl",
                    "platform": "ios",
                    "fcm_token": "tok_ios_wl",
                    "family_token": fam_token,
                },
            )
            self.assertTrue(reg_res["success"])

            list_res = await dispatch_ws(
                self.hass,
                {"id": 2, "type": f"{DOMAIN}/push/admin/devices_list"},
            )
            self.assertTrue(list_res["success"])
            dev_summary = next(d for d in list_res["result"]["devices"] if d["device_id"] == "ios_dev_wl")
            self.assertEqual(dev_summary["family_account_id"], acc_id)
            self.assertEqual(dev_summary["sora_account_id"], acc_id)

            thresh_set = await dispatch_ws(
                self.hass,
                {
                    "id": 3,
                    "type": WS_TYPE_PUSH_THRESHOLDS_SET,
                    "family_token": fam_token,
                    "thresholds": {"temp_humidity": {"dev_t1": {"temp_alert_enabled": True, "temp_max": 35}}},
                },
            )
            self.assertTrue(thresh_set["success"])
            thresh_get = await dispatch_ws(
                self.hass,
                {"id": 4, "type": WS_TYPE_PUSH_THRESHOLDS_GET, "family_token": fam_token},
            )
            self.assertTrue(thresh_get["success"])
            self.assertIn("dev_t1", thresh_get["result"]["temp_humidity"])

            prefs_set = await dispatch_ws(
                self.hass,
                {
                    "id": 5,
                    "type": WS_TYPE_PUSH_USER_PREFS_SET,
                    "family_token": fam_token,
                    "cooldown_seconds": 60,
                },
            )
            self.assertTrue(prefs_set["success"])
            prefs_get = await dispatch_ws(
                self.hass,
                {"id": 6, "type": WS_TYPE_PUSH_USER_PREFS_GET, "family_token": fam_token},
            )
            self.assertTrue(prefs_get["success"])
            self.assertEqual(prefs_get["result"]["cooldown_seconds"], 60)

            # Service send_push accepts family_account_id
            async_register_push_service(self.hass, self.engine)
            handler = self.hass.services.registered[(DOMAIN, PUSH_SERVICE_SEND)]
            self.fcm.sent_messages.clear()
            await handler(
                ServiceCall(
                    data=SEND_PUSH_SCHEMA(
                        {
                            "error_code": "custom",
                            "title": "Hello",
                            "body": "World",
                            "family_account_id": acc_id,
                        }
                    )
                )
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)

            # White-label labels (`nova_type_*` and `nova:type:*`)
            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)
            dev_reg.devices["dev_wl_valve"] = dr.DeviceEntry(
                id="dev_wl_valve", identifiers={("mqtt", "wl_valve")}, name="Main Valve"
            )
            valve_ent = ent_reg.async_get_or_create(
                "switch", "mqtt", "wl_valve", suggested_object_id="wl_valve", device_id="dev_wl_valve"
            )
            valve_ent.labels = {"nova_type_valve"}

            dev_reg.devices["dev_wl_water"] = dr.DeviceEntry(
                id="dev_wl_water", identifiers={("mqtt", "wl_water")}, name="Roof Tank"
            )
            water_ent = ent_reg.async_get_or_create(
                "sensor", "mqtt", "wl_water", suggested_object_id="wl_water", device_id="dev_wl_water"
            )
            water_ent.labels = {"nova:type:water_level_sensor"}

            dev_reg.devices["dev_wl_soil"] = dr.DeviceEntry(
                id="dev_wl_soil", identifiers={("mqtt", "wl_soil")}, name="Garden Pot"
            )
            soil_ent = ent_reg.async_get_or_create(
                "sensor", "mqtt", "wl_soil", suggested_object_id="wl_soil", device_id="dev_wl_soil"
            )
            soil_ent.labels = {"nova_type_soil_moisture_sensor"}

            dev_wl_printer = dr.DeviceEntry(
                id="dev_wl_printer",
                identifiers={("mqtt", "wl_printer")},
                name="Workshop Printer",
            )
            dev_wl_printer.labels = {"nova_type_printer_3d"}
            dev_reg.devices["dev_wl_printer"] = dev_wl_printer
            ent_reg.async_get_or_create(
                "sensor", "mqtt", "wl_printer", suggested_object_id="wl_printer", device_id="dev_wl_printer"
            )

            self.assertTrue(
                self.engine._device_has_valve(
                    "dev_wl_valve",
                    self.engine._resolve_entity_metadata("switch.wl_valve", State("switch.wl_valve", "on")),
                )
            )
            self.assertTrue(self.engine._is_water_level_device("dev_wl_water"))
            self.assertTrue(self.engine._is_soil_moisture_device("dev_wl_soil"))
            self.assertTrue(self.engine._is_printer_3d_device("dev_wl_printer"))

        asyncio.run(_run())

    def test_fcm_v1_payload_apns_ios_and_android_separation(self) -> None:
        """Android omits apns block; iOS emits APNs headers, interruption-level, and localized aps.alert."""
        base_data = {
            "schema_version": "2",
            "alert_group": "safety",
            "error_code": "smoke",
            "error_detail": "smoke_detected",
            "severity": "critical",
            "device_name": "Bếp Tầng 1",
            "room_name": "Nhà bếp",
            "action_kind": "turn_off_siren",
            "is_test": "false",
        }
        android_payload = build_fcm_v1_payload(
            fcm_token="fcm_android_1",
            data=base_data,
            high_priority=True,
            ttl_seconds=300,
            platform="android",
            locale="vi",
            now_seconds=1700000000,
        )
        self.assertEqual(android_payload["message"]["android"]["priority"], "HIGH")
        self.assertNotIn("apns", android_payload["message"])

        ios_urgent = build_fcm_v1_payload(
            fcm_token="fcm_ios_1",
            data=base_data,
            high_priority=True,
            ttl_seconds=300,
            platform="ios",
            locale="vi",
            now_seconds=1700000000,
        )
        apns = ios_urgent["message"]["apns"]
        self.assertEqual(apns["headers"]["apns-push-type"], "alert")
        self.assertEqual(apns["headers"]["apns-priority"], "10")
        self.assertEqual(apns["headers"]["apns-expiration"], "1700000300")
        aps = apns["payload"]["aps"]
        self.assertEqual(aps["mutable-content"], 1)
        self.assertEqual(aps["content-available"], 1)
        self.assertEqual(aps["interruption-level"], "time-sensitive")
        self.assertEqual(aps["thread-id"], "safety")
        self.assertEqual(aps["category"], "turn_off_siren")
        self.assertEqual(aps["alert"]["title"], "Phát hiện khói")
        self.assertEqual(aps["alert"]["body"], "Bếp Tầng 1 • Nhà bếp")

        ios_env_en = build_fcm_v1_payload(
            fcm_token="fcm_ios_2",
            data={
                "schema_version": "2",
                "alert_group": "environment",
                "error_code": "temp",
                "severity": "environment",
                "device_name": "Living Temp",
                "room_name": "Living Room",
                "metric_value": "37.5",
                "metric_unit": "°C",
                "is_test": "false",
            },
            high_priority=False,
            ttl_seconds=120,
            platform="ios",
            locale="en",
            now_seconds=1700000000,
        )
        apns_en = ios_env_en["message"]["apns"]
        self.assertEqual(apns_en["headers"]["apns-priority"], "5")
        self.assertEqual(apns_en["payload"]["aps"]["interruption-level"], "active")
        self.assertEqual(apns_en["payload"]["aps"]["alert"]["title"], "Temperature Threshold Alert")
        self.assertEqual(apns_en["payload"]["aps"]["alert"]["body"], "Living Temp • Living Room • 37.5 °C")

        custom_title, custom_body = build_apns_fallback_alert(
            {
                "error_code": "custom",
                "custom_title": "Cảnh báo riêng",
                "custom_body": "Nội dung tùy biến",
            },
            locale="vi",
        )
        self.assertEqual((custom_title, custom_body), ("Cảnh báo riêng", "Nội dung tùy biến"))

    def test_ios_device_registration_forwards_platform_and_locale(self) -> None:
        """Registering an iOS device passes platform='ios' and locale to FCM sender on alert/test."""
        async def _run() -> None:
            await dispatch_ws(
                self.hass,
                {"id": 1001, "type": f"{DOMAIN}/push/admin/config_set", "service_account_json": VALID_SA_JSON},
            )
            reg_res = await dispatch_ws(
                self.hass,
                {
                    "id": 1002,
                    "type": f"{DOMAIN}/push/register",
                    "device_id": "iphone_16_pro",
                    "platform": "ios",
                    "locale": "en",
                    "fcm_token": "tok_ios_1234567890",
                    "enabled": True,
                },
            )
            self.assertTrue(reg_res["success"])
            dev = self.store.get_device("iphone_16_pro")
            self.assertIsNotNone(dev)
            self.assertEqual(dev.platform, "ios")
            self.assertEqual(dev.device_name, "iOS Device")

            test_res = await dispatch_ws(
                self.hass,
                {
                    "id": 1003,
                    "type": f"{DOMAIN}/push/test",
                    "device_id": "iphone_16_pro",
                    "locale": "en",
                },
            )
            self.assertTrue(test_res["success"])
            self.assertEqual(len(self.fcm.sent_messages), 1)
            sent = self.fcm.sent_messages[0]
            self.assertEqual(sent["platform"], "ios")
            self.assertEqual(sent["locale"], "en")

        asyncio.run(_run())

    def test_maintenance_group_vacuum_consumables_dock_and_migration(self) -> None:
        """Verify maintenance group mapping, 4->5 migration, vacuum consumables/dock reminders, and test push."""
        from custom_components.hina_companion.const import PUSH_ALERT_GROUPS, PUSH_GROUPS_VERSION
        from custom_components.hina_companion.push.models import (
            RegisteredPushDevice,
            UserPushPreferences,
            error_code_to_group,
        )

        self.assertIn("maintenance", PUSH_ALERT_GROUPS)
        self.assertEqual(error_code_to_group("maintain"), "maintenance")
        for code in (
            "air_filter",
            "water_full",
            "water_empty",
            "vacuum_consumable",
            "vacuum_dock_maintenance",
        ):
            self.assertEqual(error_code_to_group(code), "maintenance")

        # 4 -> 6 / 5 -> 6 migration cases
        migrated_on = UserPushPreferences.from_dict({"alert_groups": ["safety", "environment"]})
        self.assertEqual(migrated_on.alert_groups, ["safety", "environment", "maintenance", "assistant"])
        self.assertEqual(migrated_on.groups_version, PUSH_GROUPS_VERSION)

        migrated_off = UserPushPreferences.from_dict({"alert_groups": ["safety", "system"]})
        self.assertEqual(migrated_off.alert_groups, ["safety", "system", "assistant"])

        migrated_v2_without_maint = UserPushPreferences.from_dict(
            {"alert_groups": ["safety", "environment"], "groups_version": 2}
        )
        self.assertEqual(migrated_v2_without_maint.alert_groups, ["safety", "environment", "assistant"])

        kept_disabled = UserPushPreferences.from_dict(
            {"alert_groups": ["safety", "environment"], "groups_version": PUSH_GROUPS_VERSION}
        )
        self.assertEqual(kept_disabled.alert_groups, ["safety", "environment"])

        dev_migrated = RegisteredPushDevice.from_dict(
            {
                "device_id": "dev_mig",
                "fcm_token": "tok_mig_1234",
                "alert_groups": ["safety", "environment"],
            }
        )
        self.assertEqual(dev_migrated.alert_groups, ["safety", "environment", "maintenance", "assistant"])

        async def _run() -> None:
            await self.store.async_load()
            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)

            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)
            dev_reg.devices["dev_vac_maint"] = dr.DeviceEntry(
                "dev_vac_maint", {(DOMAIN, "vac_maint")}, name="Roborock S8", area_id="living_room"
            )
            ent_reg.async_get_or_create(
                "vacuum", DOMAIN, "vac_main", device_id="dev_vac_maint",
                suggested_entity_id="vacuum.s8", area_id="living_room",
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "vac_main_brush", device_id="dev_vac_maint",
                suggested_entity_id="sensor.s8_main_brush_left", area_id="living_room",
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "vac_side_brush", device_id="dev_vac_maint",
                suggested_entity_id="sensor.s8_side_brush_left", area_id="living_room",
            )
            ent_reg.async_get_or_create(
                "sensor", DOMAIN, "vac_filter", device_id="dev_vac_maint",
                suggested_entity_id="sensor.s8_filter_remaining", area_id="living_room",
            )
            ent_reg.async_get_or_create(
                "binary_sensor", DOMAIN, "vac_dirty", device_id="dev_vac_maint",
                suggested_entity_id="binary_sensor.s8_dirty_water_full", area_id="living_room",
            )
            ent_reg.async_get_or_create(
                "binary_sensor", DOMAIN, "vac_dust_bag", device_id="dev_vac_maint",
                suggested_entity_id="binary_sensor.s8_dust_bag_full", area_id="living_room",
            )
            ent_reg.async_get_or_create(
                "binary_sensor", DOMAIN, "vac_dock_err", device_id="dev_vac_maint",
                suggested_entity_id="binary_sensor.s8_dock_problem", area_id="living_room",
                device_class="problem",
            )

            await self.store.async_register_device(
                device_id="admin_maint",
                device_name="Admin Phone",
                app_version="2.40.0",
                platform="android",
                fcm_token="tok_admin_maint",
                enabled=True,
                alert_groups=["safety", "security", "environment", "maintenance", "system"],
                cooldown_seconds=0,
                all_rooms=True,
            )

            # 1) Main brush <= 15% + hysteresis >= 25%
            await self.engine.async_evaluate_state_change(
                "sensor.s8_main_brush_left",
                State("sensor.s8_main_brush_left", "18", {"unit_of_measurement": "%"}),
                State("sensor.s8_main_brush_left", "12", {"unit_of_measurement": "%"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)
            msg = self.fcm.sent_messages[0]["data"]
            self.assertEqual(msg["alert_group"], "maintenance")
            self.assertEqual(msg["error_code"], "vacuum_consumable")
            self.assertEqual(msg["error_detail"], "main_brush")
            self.assertEqual(msg["metric_value"], "12")
            self.assertEqual(msg["severity"], "maintenance")

            # Stays below recovery (20% < 25%) -> does not re-fire
            await self.engine.async_evaluate_state_change(
                "sensor.s8_main_brush_left",
                State("sensor.s8_main_brush_left", "12", {"unit_of_measurement": "%"}),
                State("sensor.s8_main_brush_left", "10", {"unit_of_measurement": "%"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 1)

            # Recovers >= 25%, then drops again -> fires again
            await self.engine.async_evaluate_state_change(
                "sensor.s8_main_brush_left",
                State("sensor.s8_main_brush_left", "10", {"unit_of_measurement": "%"}),
                State("sensor.s8_main_brush_left", "100", {"unit_of_measurement": "%"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.s8_main_brush_left",
                State("sensor.s8_main_brush_left", "100", {"unit_of_measurement": "%"}),
                State("sensor.s8_main_brush_left", "14", {"unit_of_measurement": "%"}),
            )
            self.assertEqual(len(self.fcm.sent_messages), 2)

            # 2) Side brush in hours (20h / 200h = 10%) & vacuum filter_remaining -> vacuum_consumable (NOT air_filter)
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "sensor.s8_side_brush_left",
                State("sensor.s8_side_brush_left", "40", {"unit_of_measurement": "h"}),
                State("sensor.s8_side_brush_left", "20", {"unit_of_measurement": "h"}),
            )
            await self.engine.async_evaluate_state_change(
                "sensor.s8_filter_remaining",
                State("sensor.s8_filter_remaining", "20", {"unit_of_measurement": "%"}),
                State("sensor.s8_filter_remaining", "10", {"unit_of_measurement": "%"}),
            )
            self.assertEqual(
                [(m["data"]["error_code"], m["data"]["error_detail"], m["data"]["metric_value"]) for m in self.fcm.sent_messages],
                [
                    ("vacuum_consumable", "side_brush", "10"),
                    ("vacuum_consumable", "filter", "10"),
                ],
            )

            # 3) Dock maintenance vs real dock/robot error
            self.fcm.sent_messages.clear()
            await self.engine.async_evaluate_state_change(
                "binary_sensor.s8_dirty_water_full",
                State("binary_sensor.s8_dirty_water_full", "off"),
                State("binary_sensor.s8_dirty_water_full", "on"),
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.s8_dust_bag_full",
                State("binary_sensor.s8_dust_bag_full", "off"),
                State("binary_sensor.s8_dust_bag_full", "on"),
            )
            await self.engine.async_evaluate_state_change(
                "binary_sensor.s8_dock_problem",
                State("binary_sensor.s8_dock_problem", "off", {"device_class": "problem"}),
                State("binary_sensor.s8_dock_problem", "on", {"device_class": "problem"}),
            )
            await self.engine.async_evaluate_state_change(
                "vacuum.s8",
                State("vacuum.s8", "docked"),
                State("vacuum.s8", "error", {"error": "wheel_stuck"}),
            )
            self.assertEqual(
                [(m["data"]["alert_group"], m["data"]["error_code"], m["data"]["error_detail"]) for m in self.fcm.sent_messages],
                [
                    ("maintenance", "vacuum_dock_maintenance", "dirty_water_full"),
                    ("maintenance", "vacuum_dock_maintenance", "dust_bag_full"),
                    ("system", "vacuum_error", "dock_error"),
                    ("system", "vacuum_error", "robot_error"),
                ],
            )

            # 4) ws_push_test for both new codes
            self.fcm.sent_messages.clear()
            res_cons = await dispatch_ws(
                self.hass,
                {
                    "id": 2001,
                    "type": f"{DOMAIN}/push/test",
                    "device_id": "admin_maint",
                    "error_code": "vacuum_consumable",
                },
            )
            self.assertTrue(res_cons["success"])
            self.assertEqual(res_cons["result"]["alert_group"], "maintenance")
            res_dock = await dispatch_ws(
                self.hass,
                {
                    "id": 2002,
                    "type": f"{DOMAIN}/push/test",
                    "device_id": "admin_maint",
                    "error_code": "vacuum_dock_maintenance",
                },
            )
            self.assertTrue(res_dock["success"])
            self.assertEqual(res_dock["result"]["alert_group"], "maintenance")

        asyncio.run(_run())

    def test_assistant_weather_advisory_and_fcm_options(self) -> None:
        """Verify 07:00 weather advisory classification, collapse_key/TTL/priority, mute & no-history rules."""
        from custom_components.hina_companion.const import (
            PUSH_ALERT_GROUPS,
            PUSH_DEFAULT_GROUP_SCOPES,
            PUSH_WEATHER_ADVISORY_COLLAPSE_KEY,
            PUSH_WEATHER_ADVISORY_TTL_SECONDS,
        )
        from custom_components.hina_companion.push.alert_engine import (
            _classify_daily_weather,
            _normalize_temp_c,
            _normalize_wind_kmh,
        )
        from custom_components.hina_companion.push.fcm_client import build_fcm_v1_payload
        from custom_components.hina_companion.push.history_store import PushHistoryStoreManager
        from custom_components.hina_companion.push.models import error_code_to_group

        self.assertIn("assistant", PUSH_ALERT_GROUPS)
        self.assertEqual(PUSH_DEFAULT_GROUP_SCOPES["assistant"], "all_users")
        self.assertEqual(error_code_to_group("weather_advisory"), "assistant")

        # Pure classification & unit normalization
        self.assertAlmostEqual(_normalize_temp_c(95.0, "°F") or 0.0, 35.0, places=1)
        self.assertAlmostEqual(_normalize_wind_kmh(15.0, "m/s") or 0.0, 54.0, places=1)

        self.assertEqual(
            _classify_daily_weather(
                condition="lightning-rainy",
                temp_max_c=31.0,
                temp_min_c=24.0,
                uv_max=4.0,
                wind_kmh=55.0,
                precip_mm=25.0,
                precip_prob=90.0,
            ),
            ("storm", "55", "km/h"),
        )
        self.assertEqual(
            _classify_daily_weather(
                condition="pouring",
                temp_max_c=28.0,
                temp_min_c=23.0,
                uv_max=2.0,
                wind_kmh=18.0,
                precip_mm=32.0,
                precip_prob=85.0,
            ),
            ("heavy_rain", "32", "mm"),
        )
        self.assertEqual(
            _classify_daily_weather(
                condition="sunny",
                temp_max_c=37.0,
                temp_min_c=27.0,
                uv_max=9.0,
                wind_kmh=10.0,
                precip_mm=0.0,
                precip_prob=10.0,
            ),
            ("extreme_heat", "37", "°C"),
        )
        self.assertEqual(
            _classify_daily_weather(
                condition="sunny",
                temp_max_c=29.0,
                temp_min_c=21.0,
                uv_max=8.0,
                wind_kmh=10.0,
                precip_mm=0.0,
                precip_prob=5.0,
            ),
            ("high_uv", "8", "UV"),
        )
        self.assertEqual(
            _classify_daily_weather(
                condition="cloudy",
                temp_max_c=20.0,
                temp_min_c=12.0,
                uv_max=3.0,
                wind_kmh=12.0,
                precip_mm=0.0,
                precip_prob=15.0,
            ),
            ("cold", "12", "°C"),
        )
        self.assertEqual(
            _classify_daily_weather(
                condition="sunny",
                temp_max_c=26.0,
                temp_min_c=19.0,
                uv_max=4.0,
                wind_kmh=9.0,
                precip_mm=0.0,
                precip_prob=0.0,
            ),
            ("nice_sunny", "26", "°C"),
        )
        self.assertEqual(
            _classify_daily_weather(
                condition="partlycloudy",
                temp_max_c=25.0,
                temp_min_c=19.0,
                uv_max=4.0,
                wind_kmh=10.0,
                precip_mm=0.0,
                precip_prob=10.0,
            ),
            ("cloudy_mild", "25", "°C"),
        )

        # FCM v1 payload collapse_key + ttl_seconds + priority
        fcm_payload = build_fcm_v1_payload(
            fcm_token="tok_weather_1234",
            data={"alert_group": "assistant", "error_code": "weather_advisory"},
            high_priority=False,
            ttl_seconds=PUSH_WEATHER_ADVISORY_TTL_SECONDS,
            platform="ios",
            locale="vi",
            collapse_key=PUSH_WEATHER_ADVISORY_COLLAPSE_KEY,
            now_seconds=1000,
        )
        self.assertEqual(fcm_payload["message"]["android"]["priority"], "NORMAL")
        self.assertEqual(fcm_payload["message"]["android"]["ttl"], "3600s")
        self.assertEqual(
            fcm_payload["message"]["android"]["collapse_key"],
            PUSH_WEATHER_ADVISORY_COLLAPSE_KEY,
        )
        self.assertEqual(
            fcm_payload["message"]["apns"]["headers"]["apns-collapse-id"],
            PUSH_WEATHER_ADVISORY_COLLAPSE_KEY,
        )

        async def _run() -> None:
            history_store = PushHistoryStoreManager(self.hass)
            await history_store.async_load()
            engine = PushAlertEngine(self.hass, self.store, self.fcm, history_store=history_store)
            engine.start()
            self.assertEqual(len(self.hass._time_change_listeners), 1)
            self.assertEqual(self.hass._time_change_listeners[0][0], {"hour": 7, "minute": 0, "second": 0})

            cfg = FcmServiceAccountConfig.from_service_account_json(VALID_SA_JSON, now_ms=1000)
            await self.store.async_set_config(cfg, verified_at=1000)
            await self.store.async_register_device(
                device_id="admin_weather",
                device_name="Pixel 9",
                app_version="2.42.0",
                platform="android",
                fcm_token="tok_admin_weather",
                enabled=True,
                cooldown_seconds=0,
                all_rooms=True,
            )
            await self.store.async_register_device(
                device_id="muted_weather",
                device_name="Old Phone",
                app_version="2.42.0",
                platform="android",
                fcm_token="tok_muted_weather",
                enabled=True,
                alert_groups=["safety", "security", "environment", "maintenance", "system"],
                cooldown_seconds=0,
                all_rooms=True,
            )

            # No weather entities yet -> False
            self.assertFalse(await engine.async_evaluate_daily_weather_advisory())
            self.assertEqual(len(self.fcm.sent_messages), 0)

            self.hass.states.async_set(
                "weather.forecast_home",
                "sunny",
                {"temperature": 27, "temperature_unit": "°C", "wind_speed": 10, "wind_speed_unit": "km/h"},
            )
            self.hass.services.responses[("weather", "get_forecasts")] = {
                "weather.forecast_home": {
                    "forecast": [
                        {
                            "condition": "pouring",
                            "temperature": 28,
                            "templow": 22,
                            "precipitation": 28,
                            "precipitation_probability": 90,
                            "wind_speed": 22,
                        }
                    ]
                }
            }

            self.assertTrue(await engine.async_evaluate_daily_weather_advisory())
            # Once per day guard: second call on same date does not send
            self.assertFalse(await engine.async_evaluate_daily_weather_advisory())

            self.assertEqual(len(self.fcm.sent_messages), 1)
            sent = self.fcm.sent_messages[0]
            self.assertEqual(sent["token"], "tok_admin_weather")
            self.assertEqual(sent["data"]["alert_group"], "assistant")
            self.assertEqual(sent["data"]["error_code"], "weather_advisory")
            self.assertEqual(sent["data"]["error_detail"], "heavy_rain")
            self.assertEqual(sent["data"]["metric_value"], "28")
            self.assertEqual(sent["data"]["metric_unit"], "mm")
            self.assertTrue(sent["high_priority"])
            self.assertEqual(sent["ttl_seconds"], 3600)
            self.assertEqual(sent["collapse_key"], PUSH_WEATHER_ADVISORY_COLLAPSE_KEY)
            self.assertEqual(history_store._entries, [])

            # Test alert for weather_advisory must also NOT record history
            res = await engine.async_send_test_alert("weather_advisory", device_id="admin_weather")
            self.assertTrue(res["sent"])
            self.assertEqual(res["alert_group"], "assistant")
            self.assertEqual(history_store._entries, [])
            engine.stop()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
