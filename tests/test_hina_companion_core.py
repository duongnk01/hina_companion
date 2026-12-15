"""Unit tests for the Hina Companion integration core & capability discovery."""

from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import unittest

COMPONENT_ROOT = Path(__file__).resolve().parents[1]
if str(COMPONENT_ROOT) not in sys.path:
    sys.path.insert(0, str(COMPONENT_ROOT))

from tests.ha_test_harness import (  # noqa: E402
    API_VERSION,
    CLOUD_SYNC_SCHEMA_VERSION,
    ConfigEntry,
    DOMAIN,
    HinaCompanionConfigFlow,
    HomeAssistant,
    MAX_HOME_CONFIG_BYTES,
    MAX_USER_PROFILE_BYTES,
    PUSH_SCHEMA_VERSION,
    PUSH_VALID_ALERT_TYPES,
    VERSION,
    async_setup_entry,
    async_unload_entry,
    dispatch_ws,
)
from custom_components.hina_companion.const import (  # noqa: E402
    MOBILE_TRACKER_SCHEMA_VERSION,
    PUSH_ALERT_GROUPS,
    PUSH_MANDATORY_ALERT_TYPES,
    PUSH_MANDATORY_GROUPS,
    PUSH_VALID_ERROR_CODES,
)


class TestHinaCompanionCore(unittest.IsolatedAsyncioTestCase):
    """Test suite for Hina Companion core integration."""

    async def asyncSetUp(self) -> None:
        self.hass = HomeAssistant(
            location_name="Nha Sora",
            instance_id="ha-instance-abc-001",
        )
        self.entry = ConfigEntry(domain=DOMAIN, title="Hina Companion", data={})
        self.hass._entries.append(self.entry)
        self._msg_id = 0
        setup_ok = await async_setup_entry(self.hass, self.entry)
        self.assertTrue(setup_ok)

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def test_hina_companion_info(self) -> None:
        """hina_companion/info returns home_signature, home_name, and cloud_sync capabilities."""
        resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/info"},
        )
        self.assertTrue(resp["success"])
        result = resp["result"]
        expected_digest = hashlib.sha256(b"ha-instance-abc-001").hexdigest()

        self.assertEqual(result["version"], VERSION)
        self.assertEqual(result["api_version"], API_VERSION)
        self.assertEqual(result["home_signature"], f"ha_instance:{expected_digest}")
        self.assertEqual(result["home_name"], "Nha Sora")
        self.assertNotIn("backup", result["capabilities"])
        self.assertEqual(
            result["capabilities"],
            {
                "cloud_sync": {
                    "enabled": True,
                    "schema_version": CLOUD_SYNC_SCHEMA_VERSION,
                    "max_user_profile_bytes": MAX_USER_PROFILE_BYTES,
                    "max_home_config_bytes": MAX_HOME_CONFIG_BYTES,
                    "app_id_namespacing": True,
                },
                "ir_db": {
                    "enabled": True,
                    "schema_version": 1,
                    "available": False,
                    "smart_match": True,
                    "brand_count": 0,
                    "profile_count": 0,
                    "generated_at_utc": None,
                },
                "remotes": {"enabled": True, "schema_version": 1},
                "auth": {"enabled": True, "schema_version": 1},
                "push": {
                    "enabled": True,
                    "schema_version": PUSH_SCHEMA_VERSION,
                    "fcm_configured": False,
                    "alert_groups": list(PUSH_ALERT_GROUPS),
                    "mandatory_groups": list(PUSH_MANDATORY_GROUPS),
                    "supported_error_codes": list(PUSH_VALID_ERROR_CODES),
                    "supported_alert_types": list(PUSH_VALID_ALERT_TYPES),
                    "mandatory_alert_types": list(PUSH_MANDATORY_ALERT_TYPES),
                    "shared_thresholds": True,
                    "user_push_prefs": True,
                    "history": True,
                    "control_failure": True,
                    "apns_supported": True,
                },
                "mobile_tracker": {
                    "enabled": True,
                    "schema_version": MOBILE_TRACKER_SCHEMA_VERSION,
                    "http_update": True,
                },
            },
        )

    async def test_legacy_backup_commands_removed(self) -> None:
        """Legacy backup WS commands are completely removed in Clean Slate v2."""
        resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/backup/get"},
        )
        self.assertFalse(resp["success"])
        self.assertEqual(resp["error"]["code"], "unknown_command")

    async def test_unload_entry_unregisters_ws_commands(self) -> None:
        """async_unload_entry removes domain data and unregisters WS commands."""
        unload_ok = await async_unload_entry(self.hass, self.entry)
        self.assertTrue(unload_ok)
        self.assertNotIn(DOMAIN, self.hass.data)

        for cmd in (f"{DOMAIN}/info", f"{DOMAIN}/profile/get", f"{DOMAIN}/home_config/get"):
            resp = await dispatch_ws(
                self.hass,
                {"id": self._next_id(), "type": cmd},
            )
            self.assertFalse(resp["success"])
            self.assertEqual(resp["error"]["code"], "unknown_command")

    async def test_config_flow_single_instance(self) -> None:
        """Config flow creates entry once and aborts subsequent attempts."""
        hass = HomeAssistant()

        flow_1 = HinaCompanionConfigFlow()
        flow_1.hass = hass
        form_result = await flow_1.async_step_user()
        self.assertEqual(form_result, {"type": "form", "step_id": "user"})

        create_result = await flow_1.async_step_user(user_input={})
        self.assertEqual(create_result["type"], "create_entry")
        self.assertEqual(create_result["title"], "Hina Companion")

        flow_2 = HinaCompanionConfigFlow()
        flow_2.hass = hass
        abort_result = await flow_2.async_step_user()
        self.assertEqual(
            abort_result,
            {"type": "abort", "reason": "single_instance_allowed"},
        )


if __name__ == "__main__":
    unittest.main()
