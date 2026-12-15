"""Unit tests for Hina Companion mobile tracker registration, GPS updates, and cleanup."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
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
from custom_components.hina_companion import async_remove_config_entry_device  # noqa: E402
from custom_components.hina_companion.const import (  # noqa: E402
    DOMAIN,
    MOBILE_TRACKER_SCHEMA_VERSION,
)
from custom_components.hina_companion.mobile_tracker.http_view import (  # noqa: E402
    HinaMobileTrackerUpdateView,
)
from custom_components.hina_companion.mobile_tracker.models import (  # noqa: E402
    MobileTrackerDevice,
)


class _JsonPostRequest:
    def __init__(self, hass: HomeAssistant, payload: dict[str, Any]) -> None:
        self.app = {"hass": hass}
        self._payload = payload

    async def json(self) -> dict[str, Any]:
        return dict(self._payload)

    def get(self, key: str, default: Any = None) -> Any:
        return default


class TestHinaCompanionMobileTracker(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.hass = HomeAssistant()
        self.entry = ConfigEntry(domain=DOMAIN, entry_id="entry_tracker_test")
        ok = await async_setup_entry(self.hass, self.entry)
        self.assertTrue(ok)
        await asyncio.sleep(0)

    async def asyncTearDown(self) -> None:
        await async_unload_entry(self.hass, self.entry)

    async def _create_family_token(self, username: str, display_name: str) -> tuple[str, str, str]:
        create_res = await dispatch_ws(
            self.hass,
            {
                "id": 100,
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": username,
                "display_name": display_name,
                "password": "secret",
                "enabled": True,
                "permissions": {
                    "all_rooms": True,
                    "allowed_area_ids": [],
                    "modify_devices": True,
                    "manage_devices": False,
                    "modify_automations": True,
                },
            },
        )
        self.assertTrue(create_res["success"], create_res)
        account_id = create_res["result"]["account"]["account_id"]

        login_res = await dispatch_ws(
            self.hass,
            {
                "id": 101,
                "type": f"{DOMAIN}/auth/login",
                "username": username,
                "password": "secret",
                "device_name": "Test Phone",
            },
        )
        self.assertTrue(login_res["success"], login_res)
        token = login_res["result"]["family_token"]
        session_id = login_res["result"]["session_id"]
        return account_id, token, session_id

    async def test_info_advertises_mobile_tracker_capability(self) -> None:
        res = await dispatch_ws(self.hass, {"id": 1, "type": f"{DOMAIN}/info"})
        self.assertTrue(res["success"], res)
        cap = res["result"]["capabilities"]["mobile_tracker"]
        self.assertTrue(cap["enabled"])
        self.assertEqual(cap["schema_version"], MOBILE_TRACKER_SCHEMA_VERSION)
        self.assertTrue(cap["http_update"])

    async def test_family_register_update_entities_and_list(self) -> None:
        account_id, sora_token, _ = await self._create_family_token("minh", "Minh Phone")

        reg_res = await dispatch_ws(
            self.hass,
            {
                "id": 2,
                "type": f"{DOMAIN}/tracker/register",
                "device_id": "sora_pixel_9_abc",
                "device_name": "Pixel 9",
                "manufacturer": "Google",
                "model": "Pixel 9",
                "platform": "android",
                "app_version": "2.41.0",
                "latitude": 21.0285,
                "longitude": 105.8542,
                "gps_accuracy": 12,
                "battery_level": 88,
                "is_charging": True,
                "wifi_ssid": "SoraWiFi",
                "sora_token": sora_token,
            },
        )
        self.assertTrue(reg_res["success"], reg_res)
        payload = reg_res["result"]
        self.assertTrue(payload["registered"])
        self.assertEqual(payload["device_id"], "sora_pixel_9_abc")
        self.assertIsNotNone(payload["ha_device_id"])
        self.assertTrue(str(payload["entity_id"]).startswith("device_tracker."))
        self.assertEqual(len(payload["entity_ids"]), 4)

        tracker_ent = self.hass._entities[payload["entity_id"]]
        self.assertEqual(tracker_ent.source_type, "gps")
        self.assertAlmostEqual(tracker_ent.latitude, 21.0285)
        self.assertAlmostEqual(tracker_ent.longitude, 105.8542)
        self.assertEqual(tracker_ent.location_accuracy, 12)
        self.assertEqual(tracker_ent.battery_level, 88)
        self.assertEqual(tracker_ent.extra_state_attributes["owner_account_id"], account_id)
        self.assertEqual(tracker_ent.extra_state_attributes["wifi_ssid"], "SoraWiFi")

        # Update telemetry via WS
        upd_res = await dispatch_ws(
            self.hass,
            {
                "id": 3,
                "type": f"{DOMAIN}/tracker/update",
                "device_id": "sora_pixel_9_abc",
                "latitude": 21.0301,
                "longitude": 105.8599,
                "gps_accuracy": 8,
                "battery_level": 76,
                "is_charging": False,
                "wifi_ssid": "Home5G",
                "sora_token": sora_token,
            },
        )
        self.assertTrue(upd_res["success"], upd_res)
        self.assertAlmostEqual(tracker_ent.latitude, 21.0301)
        self.assertAlmostEqual(tracker_ent.longitude, 105.8599)
        self.assertEqual(tracker_ent.battery_level, 76)

        list_res = await dispatch_ws(
            self.hass,
            {"id": 4, "type": f"{DOMAIN}/tracker/list", "sora_token": sora_token},
        )
        self.assertTrue(list_res["success"], list_res)
        self.assertEqual(len(list_res["result"]["trackers"]), 1)

    async def test_cross_account_isolation_and_http_update(self) -> None:
        _, token_a, _ = await self._create_family_token("user_a", "User A")
        _, token_b, _ = await self._create_family_token("user_b", "User B")

        reg_res = await dispatch_ws(
            self.hass,
            {
                "id": 10,
                "type": f"{DOMAIN}/tracker/register",
                "device_id": "dev_user_a_001",
                "device_name": "Phone A",
                "sora_token": token_a,
            },
        )
        self.assertTrue(reg_res["success"], reg_res)

        # User B cannot update, unregister, or list User A's device
        upd_b = await dispatch_ws(
            self.hass,
            {
                "id": 11,
                "type": f"{DOMAIN}/tracker/update",
                "device_id": "dev_user_a_001",
                "latitude": 10.0,
                "longitude": 20.0,
                "sora_token": token_b,
            },
        )
        self.assertFalse(upd_b["success"])
        self.assertEqual(upd_b["error"]["code"], "forbidden")

        unreg_b = await dispatch_ws(
            self.hass,
            {
                "id": 12,
                "type": f"{DOMAIN}/tracker/unregister",
                "device_id": "dev_user_a_001",
                "sora_token": token_b,
            },
        )
        self.assertFalse(unreg_b["success"])
        self.assertEqual(unreg_b["error"]["code"], "forbidden")

        list_b = await dispatch_ws(
            self.hass,
            {"id": 13, "type": f"{DOMAIN}/tracker/list", "sora_token": token_b},
        )
        self.assertTrue(list_b["success"])
        self.assertEqual(list_b["result"]["trackers"], [])

        # HTTP endpoint update succeeds for owner token
        view = HinaMobileTrackerUpdateView()
        resp = await view.post(
            _JsonPostRequest(
                self.hass,
                {
                    "device_id": "dev_user_a_001",
                    "latitude": 10.7626,
                    "longitude": 106.6602,
                    "battery_level": 64,
                    "sora_token": token_a,
                },
            )
        )
        self.assertEqual(resp.status, 200)
        body = json.loads(resp.body.decode("utf-8"))
        self.assertTrue(body["updated"])

    async def test_cleanup_on_account_delete_and_device_remove(self) -> None:
        acc_id, token, _ = await self._create_family_token("guest", "Guest")
        reg_res = await dispatch_ws(
            self.hass,
            {
                "id": 20,
                "type": f"{DOMAIN}/tracker/register",
                "device_id": "dev_guest_001",
                "device_name": "Guest Phone",
                "sora_token": token,
            },
        )
        self.assertTrue(reg_res["success"])
        ha_dev_id = reg_res["result"]["ha_device_id"]
        entity_id = reg_res["result"]["entity_id"]
        self.assertIn(entity_id, self.hass._entities)

        # Deleting the Family account cleans up the mobile tracker automatically
        del_res = await dispatch_ws(
            self.hass,
            {
                "id": 21,
                "type": f"{DOMAIN}/auth/accounts/delete",
                "account_id": acc_id,
            },
        )
        self.assertTrue(del_res["success"])
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertNotIn(entity_id, self.hass._entities)
        self.assertIsNone(self.hass._device_registry.async_get(ha_dev_id))

        # Admin registration + HA UI device deletion cleanup
        admin_reg = await dispatch_ws(
            self.hass,
            {
                "id": 22,
                "type": f"{DOMAIN}/tracker/register",
                "device_id": "dev_admin_001",
                "device_name": "Admin Phone",
            },
        )
        self.assertTrue(admin_reg["success"])
        admin_ha_dev_id = admin_reg["result"]["ha_device_id"]
        admin_dev_entry = self.hass._device_registry.async_get(admin_ha_dev_id)
        self.assertIsNotNone(admin_dev_entry)
        removed = await async_remove_config_entry_device(self.hass, self.entry, admin_dev_entry)
        self.assertTrue(removed)
        mgr = self.hass.data[DOMAIN]["mobile_tracker_manager"]
        self.assertIsNone(mgr.get_device("dev_admin_001"))

    async def test_location_name_override_and_clear_via_ws_and_http(self) -> None:
        _, sora_token, _ = await self._create_family_token("lan_user", "LAN Phone")

        reg_res = await dispatch_ws(
            self.hass,
            {
                "id": 30,
                "type": f"{DOMAIN}/tracker/register",
                "device_id": "dev_lan_001",
                "device_name": "LAN Phone",
                "latitude": 21.0000,
                "longitude": 105.8000,
                "wifi_ssid": "HomeWiFi",
                "location_name": "home",
                "sora_token": sora_token,
            },
        )
        self.assertTrue(reg_res["success"], reg_res)
        entity_id = reg_res["result"]["entity_id"]
        tracker_ent = self.hass._entities[entity_id]
        self.assertEqual(tracker_ent.location_name, "home")

        list_res = await dispatch_ws(
            self.hass,
            {"id": 31, "type": f"{DOMAIN}/tracker/list", "sora_token": sora_token},
        )
        self.assertTrue(list_res["success"], list_res)
        self.assertEqual(list_res["result"]["trackers"][0]["location_name"], "home")

        # Update omitting location_name (legacy v1 payload) preserves existing override
        legacy_upd = await dispatch_ws(
            self.hass,
            {
                "id": 32,
                "type": f"{DOMAIN}/tracker/update",
                "device_id": "dev_lan_001",
                "battery_level": 80,
                "sora_token": sora_token,
            },
        )
        self.assertTrue(legacy_upd["success"], legacy_upd)
        self.assertEqual(tracker_ent.location_name, "home")

        # Clearing location_name and wifi_ssid with "" removes both
        clear_upd = await dispatch_ws(
            self.hass,
            {
                "id": 33,
                "type": f"{DOMAIN}/tracker/update",
                "device_id": "dev_lan_001",
                "wifi_ssid": "",
                "location_name": "",
                "sora_token": sora_token,
            },
        )
        self.assertTrue(clear_upd["success"], clear_upd)
        self.assertIsNone(tracker_ent.location_name)
        self.assertNotIn("wifi_ssid", tracker_ent.extra_state_attributes)

        # HTTP update with mixed-case "Home" normalizes to "home"
        view = HinaMobileTrackerUpdateView()
        resp = await view.post(
            _JsonPostRequest(
                self.hass,
                {
                    "device_id": "dev_lan_001",
                    "location_name": "Home",
                    "sora_token": sora_token,
                },
            )
        )
        self.assertEqual(resp.status, 200)
        self.assertEqual(tracker_ent.location_name, "home")

        # "unknown" clears location_name back to None
        unk_upd = await dispatch_ws(
            self.hass,
            {
                "id": 34,
                "type": f"{DOMAIN}/tracker/update",
                "device_id": "dev_lan_001",
                "location_name": "unknown",
                "sora_token": sora_token,
            },
        )
        self.assertTrue(unk_upd["success"], unk_upd)
        self.assertIsNone(tracker_ent.location_name)

        # Set back to "home" and verify storage round-trip
        set_upd = await dispatch_ws(
            self.hass,
            {
                "id": 35,
                "type": f"{DOMAIN}/tracker/update",
                "device_id": "dev_lan_001",
                "location_name": "home",
                "sora_token": sora_token,
            },
        )
        self.assertTrue(set_upd["success"], set_upd)
        mgr = self.hass.data[DOMAIN]["mobile_tracker_manager"]
        dev = mgr.get_device("dev_lan_001")
        self.assertIsNotNone(dev)
        restored = MobileTrackerDevice.from_dict(dev.to_storage_dict())
        self.assertEqual(restored.location_name, "home")
