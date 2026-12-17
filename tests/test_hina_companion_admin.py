"""Unit tests for Sora Home admin panel and admin WebSocket APIs."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import types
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
from custom_components.hina_companion.panel import (  # noqa: E402
    HinaCompanionPanelAssetView,
)
from custom_components.hina_companion.const import (  # noqa: E402
    DOMAIN,
    EVENT_USER_PUSH_PREFS_UPDATED,
    PANEL_SIDEBAR_TITLE,
    PANEL_URL_PATH,
    PUSH_ERROR_CODE_TO_GROUP,
    PUSH_VALID_ERROR_CODES,
)
from custom_components.hina_companion.push.fcm_client import FcmSendResult  # noqa: E402
from custom_components.hina_companion.push.models import FcmServiceAccountConfig  # noqa: E402
from custom_components.hina_companion.push.store import PushStoreManager  # noqa: E402


class TestHinaCompanionAdmin(unittest.IsolatedAsyncioTestCase):
    """Verify Sora Home admin panel asset serving, panel registration, and admin APIs."""

    async def asyncSetUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(config_dir=self._tmp_dir.name)
        self.entry = ConfigEntry(entry_id="test_admin_entry")
        self._msg_id = 0

        self._panel_calls: list[dict[str, Any]] = []
        self._removed_panels: list[str] = []

        panel_custom_mod = types.ModuleType("homeassistant.components.panel_custom")

        async def async_register_panel(hass: HomeAssistant, **kwargs: Any) -> None:
            self._panel_calls.append(kwargs)

        panel_custom_mod.async_register_panel = async_register_panel

        frontend_mod = types.ModuleType("homeassistant.components.frontend")

        def async_remove_panel(hass: HomeAssistant, url_path: str) -> None:
            self._removed_panels.append(url_path)

        frontend_mod.async_remove_panel = async_remove_panel

        sys.modules["homeassistant.components.panel_custom"] = panel_custom_mod
        sys.modules["homeassistant.components.frontend"] = frontend_mod

        await async_setup_entry(self.hass, self.entry)

    async def asyncTearDown(self) -> None:
        await async_unload_entry(self.hass, self.entry)
        sys.modules.pop("homeassistant.components.panel_custom", None)
        sys.modules.pop("homeassistant.components.frontend", None)
        self._tmp_dir.cleanup()

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def test_admin_panel_registration_and_asset_view(self) -> None:
        """Setup registers unified Hina Companion panel."""
        panels = [
            p for p in self._panel_calls if p["frontend_url_path"] == PANEL_URL_PATH
        ]
        self.assertEqual(len(panels), 1)
        panel_cfg = panels[0]
        self.assertEqual(panel_cfg["frontend_url_path"], PANEL_URL_PATH)
        self.assertEqual(panel_cfg["webcomponent_name"], "hina-companion-panel")
        self.assertTrue(panel_cfg["require_admin"])
        self.assertEqual(
            panel_cfg.get("config"),
            {"domain": DOMAIN, "brand_title": PANEL_SIDEBAR_TITLE},
        )
        self.assertRegex(
            panel_cfg["module_url"],
            r"^/api/hina_companion/panel\.js\?v=.+-[0-9a-f]{12}$",
        )

        asset_views = [
            v
            for v in self.hass.http.views
            if isinstance(v, HinaCompanionPanelAssetView)
        ]
        self.assertEqual(len(asset_views), 1)

        from aiohttp import web

        req = web.Request(app={"hass": self.hass}, headers={})
        resp = await asset_views[0].get(req)
        self.assertEqual(resp.status, 200)
        body = resp.body.decode("utf-8")
        self.assertIn("hina-companion-panel", body)
        self.assertIn("panel.config", body)
        self.assertIn("cfg.domain", body)
        self.assertIn("cfg.brand_title", body)
        self.assertIn('_wsType("profile/admin/list")', body)
        self.assertIn('_wsType("home_config/admin/get")', body)
        self.assertNotIn("backup/list", body)
        self.assertIn('_wsType("remotes/list")', body)
        self.assertIn('_wsType("ir_db/index")', body)
        self.assertIn("_apiUrl(", body)
        self.assertNotIn("Sora Home", body)
        self.assertNotIn("Sora Family", body)
        self.assertNotIn("sora_scene_button", body)
        self.assertEqual(body.count("<tbody>${policyRows}</tbody>"), 1)
        self.assertIn('data-tab="push"', body)
        self.assertIn('data-action="push-test-alert"', body)
        self.assertIn('data-action="push-policy-offline-delay"', body)
        self.assertIn('id="push-test-group"', body)
        self.assertIn('id="push-test-error-code"', body)
        self.assertIn("Gửi thông báo thử nghiệm", body)

        await async_unload_entry(self.hass, self.entry)
        self.assertIn(PANEL_URL_PATH, self._removed_panels)

    async def test_cloud_sync_admin_list_and_home_config_get(self) -> None:
        """Admin endpoints list user profiles with metadata only and return home config summary."""
        await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/profile/patch",
                "device_id": "dev_px9",
                "device_name": "Pixel 9",
                "app_version": "2.16.0",
                "sections": {
                    "appearance_and_experience": {"theme_selection_mode": "night"}
                },
            },
        )
        await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/home_config/patch",
                "device_id": "dev_px9",
                "device_name": "Pixel 9",
                "app_version": "2.16.0",
                "sections": {
                    "device_customizations": {
                        "door_sensor_visual_types": {"dev_door_1": "WINDOW"}
                    }
                },
            },
        )

        list_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/profile/admin/list"},
        )
        self.assertTrue(list_resp["success"])
        profiles = list_resp["result"]["profiles"]
        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0]["user_key"], "ha:ha_user_1")
        self.assertEqual(profiles[0]["user_type"], "admin")
        self.assertNotIn("sections", profiles[0])

        home_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/home_config/admin/get"},
        )
        self.assertTrue(home_resp["success"])
        self.assertTrue(home_resp["result"]["exists"])
        self.assertEqual(home_resp["result"]["device_customizations_count"], 1)
        self.assertEqual(home_resp["result"]["scene_buttons_count"], 0)

    async def test_remotes_get_returns_full_record_and_not_found(self) -> None:
        """hina_companion/remotes/get returns full remote details and not_found for missing ID."""
        create_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/remotes/create",
                "name": "Living Room TV",
                "category": "tv",
                "signal_type": "ir",
                "blaster_remote_entity_id": "remote.living_room_ir",
                "commands": {"power": "JgBQAA=="},
                "brand": "Sony",
            },
        )
        self.assertTrue(create_resp["success"])
        remote_id = create_resp["result"]["remote_id"]

        get_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/remotes/get",
                "remote_id": remote_id,
            },
        )
        self.assertTrue(get_resp["success"])
        self.assertEqual(get_resp["result"]["remote_id"], remote_id)
        self.assertEqual(get_resp["result"]["brand"], "Sony")
        self.assertEqual(
            get_resp["result"]["commands"], {"power": {"command": "JgBQAA=="}}
        )

        missing_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/remotes/get",
                "remote_id": "ir_tv_nonexistent",
            },
        )
        self.assertFalse(missing_resp["success"])
        self.assertEqual(missing_resp["error"]["code"], "not_found")

    async def test_push_test_by_error_code_all_32_codes(self) -> None:
        """hina_companion/push/test supports sending realistic test alerts for all 32 error_codes."""
        domain_data = self.hass.data[DOMAIN]
        store = domain_data["push_store"]
        engine = domain_data["push_engine"]
        sent_calls: list[dict[str, Any]] = []

        class _FakeFcm:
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
                sent_calls.append(
                    {
                        "fcm_token": fcm_token,
                        "data": dict(data),
                        "high_priority": high_priority,
                        "platform": platform,
                        "locale": locale,
                    }
                )
                return FcmSendResult(
                    success=True,
                    message_id=f"projects/test/messages/{len(sent_calls)}",
                )

        engine._fcm_client = _FakeFcm()  # type: ignore[assignment]
        await store.async_set_config(
            FcmServiceAccountConfig(
                project_id="sora-test",
                client_email="fcm@sora-test.iam.gserviceaccount.com",
                private_key="dummy-key",
            )
        )

        reg_resp_1 = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/register",
                "device_id": "android_test_dev_1",
                "fcm_token": "fcm_token_test_1234567890",
                "device_name": "Pixel 9",
                "locale": "vi",
                "enabled": True,
            },
        )
        self.assertTrue(reg_resp_1["success"])

        reg_resp_2 = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/register",
                "device_id": "android_test_dev_2",
                "fcm_token": "fcm_token_test_0987654321",
                "device_name": "Galaxy S25",
                "locale": "en",
                "enabled": False,
            },
        )
        self.assertTrue(reg_resp_2["success"])

        group_severity = {
            "safety": "critical",
            "security": "security",
            "environment": "environment",
            "maintenance": "maintenance",
            "system": "system",
            "assistant": "assistant",
        }
        self.assertEqual(len(PUSH_VALID_ERROR_CODES), 35)

        for idx, error_code in enumerate(PUSH_VALID_ERROR_CODES):
            before_count = len(sent_calls)
            explicit_single = idx % 2 == 1
            expected_group = PUSH_ERROR_CODE_TO_GROUP[error_code]
            msg_payload: dict[str, Any] = {
                "id": self._next_id(),
                "type": "hina_companion/push/test",
                "alert_group": expected_group,
                "error_code": error_code,
            }
            if explicit_single:
                msg_payload["device_id"] = "android_test_dev_1"

            resp = await dispatch_ws(self.hass, msg_payload)
            self.assertTrue(resp["success"], f"Failed for {error_code}: {resp}")
            result = resp["result"]
            expected_targets = 1 if explicit_single else 2
            self.assertTrue(result["sent"])
            self.assertEqual(result["sent_count"], expected_targets)
            self.assertEqual(result["target_count"], expected_targets)
            self.assertEqual(result["alert_group"], expected_group)
            self.assertEqual(result["error_code"], error_code)

            batch = sent_calls[before_count:]
            self.assertEqual(len(batch), expected_targets)
            for call in batch:
                sent_data = call["data"]
                self.assertEqual(sent_data["schema_version"], "2")
                self.assertEqual(sent_data["alert_group"], expected_group)
                self.assertEqual(sent_data["error_code"], error_code)
                self.assertEqual(sent_data["severity"], group_severity[expected_group])
                self.assertEqual(sent_data["is_test"], "false")
                self.assertIn("[TEST]", sent_data["custom_title"])
                if sent_data["locale"] == "en":
                    self.assertIn("Not a real alert", sent_data["custom_body"])
                else:
                    self.assertIn("Không phải cảnh báo thật", sent_data["custom_body"])

        # Legacy safety alias also accepted
        legacy_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/test",
                "alert_type": "safety",
                "device_id": "android_test_dev_1",
            },
        )
        self.assertTrue(legacy_resp["success"])
        self.assertEqual(legacy_resp["result"]["error_code"], "smoke")

        invalid_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/test",
                "error_code": "unknown_error_code",
            },
        )
        self.assertFalse(invalid_resp["success"])
        self.assertEqual(invalid_resp["error"]["code"], "invalid_payload")

    async def test_user_push_prefs_isolation_propagation_and_seed_only(self) -> None:
        """Per-user push preferences persist in 2-tier format, isolate users, and propagate."""
        init_admin = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/push/user_prefs_get"},
        )
        self.assertTrue(init_admin["success"])
        self.assertFalse(init_admin["result"]["exists"])
        self.assertEqual(init_admin["result"]["updated_at"], 0)

        reg_admin = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/register",
                "device_id": "admin_phone_1",
                "fcm_token": "tok_admin_1_123456",
                "enabled": True,
                "alert_groups": ["environment"],
                "cooldown_seconds": 300,
            },
        )
        self.assertTrue(reg_admin["success"])

        seed_1 = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/user_prefs_set",
                "alert_groups": ["security", "environment"],
                "cooldown_seconds": 60,
                "device_muted_error_codes": {"dev_a": ["humidity"]},
                "device_enabled_error_codes": {"dev_mmwave": ["human_detected"]},
                "seed_only": True,
            },
        )
        self.assertTrue(seed_1["success"])
        self.assertTrue(seed_1["result"]["exists"])
        self.assertEqual(seed_1["result"]["alert_groups"], ["security", "environment"])
        self.assertEqual(seed_1["result"]["cooldown_seconds"], 60)
        self.assertEqual(seed_1["result"]["device_muted_error_codes"], {"dev_a": ["humidity"]})
        self.assertEqual(
            seed_1["result"]["device_enabled_error_codes"], {"dev_mmwave": ["human_detected"]}
        )

        # Second seed_only does not overwrite existing preferences
        seed_2 = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/user_prefs_set",
                "alert_groups": ["safety"],
                "cooldown_seconds": 1800,
                "seed_only": True,
            },
        )
        self.assertTrue(seed_2["success"])
        self.assertEqual(seed_2["result"]["alert_groups"], ["security", "environment"])
        self.assertEqual(seed_2["result"]["cooldown_seconds"], 60)

        events_before = len(self.hass.bus.events)
        upd_admin = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/user_prefs_set",
                "alert_groups": ["safety", "environment", "system"],
                "cooldown_seconds": 900,
                "device_muted_error_codes": {"dev_b": ["temp"]},
                "device_enabled_error_codes": {"dev_mmwave": ["human_detected"]},
                "seed_only": False,
            },
        )
        self.assertTrue(upd_admin["success"])
        self.assertEqual(upd_admin["result"]["alert_groups"], ["safety", "environment", "system"])
        self.assertEqual(upd_admin["result"]["cooldown_seconds"], 900)
        self.assertEqual(upd_admin["result"]["device_muted_error_codes"], {"dev_b": ["temp"]})

        store: PushStoreManager = self.hass.data[DOMAIN]["push_store"]
        dev_admin = store.get_device("admin_phone_1")
        self.assertIsNotNone(dev_admin)
        self.assertEqual(dev_admin.alert_groups, ["safety", "environment", "system"])
        self.assertEqual(dev_admin.cooldown_seconds, 900)
        self.assertEqual(dev_admin.thresholds.device_muted_error_codes, {"dev_b": ["temp"]})
        self.assertEqual(
            dev_admin.thresholds.device_enabled_error_codes,
            {"dev_mmwave": ["human_detected"]},
        )

        fired = [
            e for e in self.hass.bus.events[events_before:]
            if e[0] == EVENT_USER_PUSH_PREFS_UPDATED
        ]
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0][1]["user_key"], upd_admin["result"]["user_key"])

        reloaded = PushStoreManager(self.hass)
        await reloaded.async_load()
        reloaded_prefs = reloaded.get_user_prefs(upd_admin["result"]["user_key"])
        self.assertIsNotNone(reloaded_prefs)
        self.assertEqual(reloaded_prefs.alert_groups, ["safety", "environment", "system"])
        self.assertEqual(reloaded_prefs.cooldown_seconds, 900)

        create_acc = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/accounts/create",
                "username": "lan_01",
                "display_name": "Lan",
                "password": "secret123",
                "enabled": True,
                "permissions": {
                    "all_rooms": True,
                    "allowed_area_ids": [],
                    "modify_devices": False,
                    "manage_devices": False,
                    "modify_automations": False,
                },
            },
        )
        self.assertTrue(create_acc["success"])
        account_id = create_acc["result"]["account"]["account_id"]

        login_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/login",
                "username": "lan_01",
                "password": "secret123",
                "device_name": "Galaxy S25",
                "app_version": "2.13.0",
            },
        )
        self.assertTrue(login_res["success"])
        sora_token = login_res["result"]["sora_token"]

        fam_get_init = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/user_prefs_get",
                "sora_token": sora_token,
            },
        )
        self.assertTrue(fam_get_init["success"])
        self.assertFalse(fam_get_init["result"]["exists"])
        self.assertEqual(fam_get_init["result"]["user_key"], f"sora:{account_id}")

        fam_set = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/push/user_prefs_set",
                "sora_token": sora_token,
                "alert_groups": ["environment"],
                "cooldown_seconds": 1800,
                "device_muted_error_codes": {},
            },
        )
        self.assertTrue(fam_set["success"])

        admin_after = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/push/user_prefs_get"},
        )
        self.assertEqual(
            admin_after["result"]["alert_groups"],
            ["safety", "environment", "system"],
        )

        del_acc = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/accounts/delete",
                "account_id": account_id,
            },
        )
        self.assertTrue(del_acc["success"])
        await asyncio.sleep(0)
        self.assertIsNone(store.get_user_prefs(f"sora:{account_id}"))

    async def test_info_advertises_phase2_capabilities(self) -> None:
        """hina_companion/info advertises app_id_namespacing and apns_supported."""
        info_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/info"},
        )
        self.assertTrue(info_resp["success"])
        caps = info_resp["result"]["capabilities"]
        self.assertTrue(caps["cloud_sync"]["app_id_namespacing"])
        self.assertTrue(caps["push"]["apns_supported"])
