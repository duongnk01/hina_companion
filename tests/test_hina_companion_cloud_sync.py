"""Unit tests for Hina Companion 2-tier realtime Cloud Sync (Per-User Profile + Home-Shared Config)."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from typing import Any

COMPONENT_ROOT = Path(__file__).resolve().parents[1]
if str(COMPONENT_ROOT) not in sys.path:
    sys.path.insert(0, str(COMPONENT_ROOT))

from tests.ha_test_harness import (  # noqa: E402
    ConfigEntry,
    DOMAIN,
    HomeAssistant,
    MAX_HOME_CONFIG_BYTES,
    MAX_USER_PROFILE_BYTES,
    async_setup_entry,
    async_unload_entry,
    dispatch_ws,
)
from homeassistant.components import websocket_api  # noqa: E402
from custom_components.hina_companion.const import (  # noqa: E402
    CLOUD_SYNC_MAX_REVISION,
    EVENT_HOME_CONFIG_UPDATED,
    EVENT_USER_PROFILE_UPDATED,
)
from custom_components.hina_companion.cloud_sync.models import (  # noqa: E402
    safe_filename_to_user_key,
    user_key_to_safe_filename,
)
from custom_components.hina_companion.cloud_sync.store import CloudSyncStoreManager  # noqa: E402


class _DeviceEntry:
    def __init__(self, dev_id: str, area_id: str | None) -> None:
        self.id = dev_id
        self.area_id = area_id


class _DeviceReg:
    def __init__(self, devices: dict[str, _DeviceEntry]) -> None:
        self._devices = devices

    def async_get(self, dev_id: str) -> _DeviceEntry | None:
        return self._devices.get(dev_id)


class TestHinaCompanionCloudSync(unittest.IsolatedAsyncioTestCase):
    """Comprehensive tests for Cloud Sync Per-User Profile and Home-Shared Config."""

    async def asyncSetUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(config_dir=self._tmp_dir.name)
        self.hass._device_registry = _DeviceReg(
            {
                "dev_living_door": _DeviceEntry("dev_living_door", "living_room"),
                "dev_living_btn": _DeviceEntry("dev_living_btn", "living_room"),
                "dev_bed_light": _DeviceEntry("dev_bed_light", "bedroom"),
                "dev_unassigned": _DeviceEntry("dev_unassigned", None),
            }
        )
        self.entry = ConfigEntry(entry_id="test_cloud_sync_entry")
        self._msg_id = 0
        await async_setup_entry(self.hass, self.entry)

    async def asyncTearDown(self) -> None:
        await async_unload_entry(self.hass, self.entry)
        self._tmp_dir.cleanup()

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def _create_family_token(
        self,
        *,
        username: str,
        all_rooms: bool = False,
        allowed_area_ids: list[str] | None = None,
        modify_devices: bool = False,
    ) -> tuple[str, str, str]:
        create_res = await dispatch_ws(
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
                    "allowed_area_ids": allowed_area_ids or [],
                    "modify_devices": modify_devices,
                    "manage_devices": False,
                    "modify_automations": False,
                },
            },
        )
        self.assertTrue(create_res["success"])
        account_id = create_res["result"]["account"]["account_id"]
        login_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/login",
                "username": username,
                "password": "secret123",
                "device_name": "Galaxy S25",
                "app_version": "2.16.0",
            },
        )
        self.assertTrue(login_res["success"])
        return account_id, login_res["result"]["sora_token"], login_res["result"]["session_id"]

    async def test_user_profile_partial_patch_seed_only_isolation_and_events(self) -> None:
        """Per-User profile supports partial patches, seed_only, null clearing, user isolation, and bus events."""
        init_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/get"},
        )
        self.assertTrue(init_resp["success"])
        self.assertFalse(init_resp["result"]["exists"])
        self.assertEqual(init_resp["result"]["user_key"], "ha:ha_user_1")
        self.assertEqual(
            init_resp["result"]["sections"]["appearance_and_experience"]["theme_selection_mode"],
            "auto",
        )
        self.assertEqual(
            init_resp["result"]["sections"]["appearance_and_experience"]["selected_home_avatar_id"],
            "garden_home",
        )

        # seed_only creates initial fields and backfills non-null defaults
        seed_1 = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_1",
                "device_name": "Pixel 9",
                "app_version": "2.16.0",
                "seed_only": True,
                "sections": {
                    "appearance_and_experience": {
                        "theme_selection_mode": "dawn",
                        "app_language": "vi",
                    }
                },
            },
        )
        self.assertTrue(seed_1["success"])
        self.assertTrue(seed_1["result"]["changed"])
        self.assertEqual(seed_1["result"]["revision"], 1)
        self.assertEqual(
            seed_1["result"]["sections"]["appearance_and_experience"]["selected_home_avatar_id"],
            "garden_home",
        )
        self.assertEqual(
            seed_1["result"]["sections"]["appearance_and_experience"]["devices_layout_mode"],
            "grid",
        )
        self.assertTrue(
            seed_1["result"]["sections"]["appearance_and_experience"]["haptic_feedback_enabled"]
        )
        self.assertEqual(
            seed_1["result"]["sections"]["dashboard_and_sensors"]["selected_indoor_sensor_id"],
            "",
        )
        self.assertNotIn("notifications", seed_1["result"]["sections"])

        # Second seed_only does NOT overwrite existing profile or already-seeded default fields
        seed_2 = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_2",
                "sections": {
                    "appearance_and_experience": {
                        "theme_selection_mode": "night",
                        "haptic_feedback_enabled": False,
                    }
                },
                "seed_only": True,
            },
        )
        self.assertTrue(seed_2["success"])
        self.assertFalse(seed_2["result"]["changed"])
        self.assertEqual(seed_2["result"]["revision"], 1)
        self.assertEqual(
            seed_2["result"]["sections"]["appearance_and_experience"]["theme_selection_mode"],
            "dawn",
        )
        self.assertTrue(
            seed_2["result"]["sections"]["appearance_and_experience"]["haptic_feedback_enabled"]
        )

        # No-op patch does not increment revision or fire bus event
        events_before_noop = len(self.hass.bus.events)
        noop = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_1",
                "sections": {
                    "appearance_and_experience": {"theme_selection_mode": "dawn"}
                },
            },
        )
        self.assertTrue(noop["success"])
        self.assertFalse(noop["result"]["changed"])
        self.assertEqual(noop["result"]["revision"], 1)
        self.assertEqual(len(self.hass.bus.events), events_before_noop)

        # Partial patch to dashboard_and_sensors preserves appearance_and_experience and fires bus event
        events_before = len(self.hass.bus.events)
        patch_dash = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_px9",
                "device_name": "Pixel 9",
                "app_version": "2.16.0",
                "sections": {
                    "dashboard_and_sensors": {
                        "favorite_device_ids": ["dev_a", "dev_b", "dev_a"],
                        "selected_indoor_sensor_id": "__NONE__",
                    },
                    "notifications": {"push_notifications_enabled": True},
                },
            },
        )
        self.assertTrue(patch_dash["success"])
        self.assertTrue(patch_dash["result"]["changed"])
        self.assertEqual(patch_dash["result"]["revision"], 2)
        self.assertEqual(
            patch_dash["result"]["sections"]["appearance_and_experience"]["theme_selection_mode"],
            "dawn",
        )
        self.assertEqual(
            patch_dash["result"]["sections"]["dashboard_and_sensors"]["favorite_device_ids"],
            ["dev_a", "dev_b"],
        )
        self.assertEqual(
            patch_dash["result"]["sections"]["dashboard_and_sensors"]["selected_indoor_sensor_id"],
            "__NONE__",
        )
        self.assertNotIn("notifications", patch_dash["result"]["sections"])

        # Notifications-only patch is accepted for backward compatibility as a no-op (device-local)
        notif_only = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_px9",
                "sections": {"notifications": {"push_notifications_enabled": True}},
            },
        )
        self.assertTrue(notif_only["success"])
        self.assertFalse(notif_only["result"]["changed"])
        self.assertEqual(notif_only["result"]["revision"], 2)
        self.assertNotIn("notifications", notif_only["result"]["sections"])

        fired = [
            data
            for ev, data in self.hass.bus.events[events_before:]
            if ev == EVENT_USER_PROFILE_UPDATED
        ]
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0]["user_key"], "ha:ha_user_1")
        self.assertEqual(fired[0]["source_device_id"], "dev_px9")
        self.assertEqual(fired[0]["revision"], 2)

        # Explicit None resets selected sensor ID to empty string (never null)
        clear_sensor = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_px9",
                "sections": {
                    "dashboard_and_sensors": {"selected_indoor_sensor_id": None}
                },
            },
        )
        self.assertTrue(clear_sensor["success"])
        self.assertEqual(
            clear_sensor["result"]["sections"]["dashboard_and_sensors"]["selected_indoor_sensor_id"],
            "",
        )

        # Separate HA user & Family user are strictly isolated
        other_conn = websocket_api.ActiveConnection(user_id="ha_user_2")
        other_get = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/get"},
            connection=other_conn,
        )
        self.assertFalse(other_get["result"]["exists"])
        self.assertEqual(other_get["result"]["user_key"], "ha:ha_user_2")

        _, fam_token, _ = await self._create_family_token(username="minh")
        fam_get = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/get", "sora_token": fam_token},
        )
        self.assertFalse(fam_get["result"]["exists"])
        self.assertTrue(fam_get["result"]["user_key"].startswith("sora:"))

    async def test_user_profile_revoked_grace_flush_and_heavy_data_guardrails(self) -> None:
        """Family user gets one grace flush after session_revoked; heavy data and oversized payloads fail."""
        account_id, fam_token, session_id = await self._create_family_token(username="an_01")

        # Reject inline base64 data URI
        bad_uri = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "sora_token": fam_token,
                "sections": {
                    "appearance_and_experience": {
                        "selected_home_avatar_id": "data:image/png;base64,iVBORw0KGgo="
                    }
                },
            },
        )
        self.assertFalse(bad_uri["success"])
        self.assertEqual(bad_uri["error"]["code"], "validation_error")

        # Reject string > 2048 chars
        bad_long = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "sora_token": fam_token,
                "sections": {
                    "appearance_and_experience": {"selected_home_avatar_id": "x" * 2049}
                },
            },
        )
        self.assertFalse(bad_long["success"])
        self.assertEqual(bad_long["error"]["code"], "validation_error")

        # Reject unknown field
        bad_field = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "sora_token": fam_token,
                "sections": {
                    "appearance_and_experience": {"raw_image_bytes": "abc"}
                },
            },
        )
        self.assertFalse(bad_field["success"])
        self.assertEqual(bad_field["error"]["code"], "validation_error")

        # Reject payload exceeding MAX_USER_PROFILE_BYTES (256 KB)
        oversized_ids = [f"light.room_{i:04d}_{'a' * 40}" for i in range(6000)]
        too_large = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "sora_token": fam_token,
                "sections": {"dashboard_and_sensors": {"favorite_device_ids": oversized_ids}},
            },
        )
        self.assertFalse(too_large["success"])
        self.assertEqual(too_large["error"]["code"], "payload_too_large")
        self.assertLess(MAX_USER_PROFILE_BYTES, MAX_HOME_CONFIG_BYTES)

        # Revoke Family session then allow 1 grace flush via profile/patch
        revoke_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/sessions/revoke",
                "session_id": session_id,
            },
        )
        self.assertTrue(revoke_res["success"])

        grace_patch = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "sora_token": fam_token,
                "device_id": "dev_s25",
                "sections": {"appearance_and_experience": {"theme_selection_mode": "sunset"}},
            },
        )
        self.assertTrue(grace_patch["success"])
        self.assertEqual(grace_patch["result"]["user_key"], f"sora:{account_id}")

        # Second call with same revoked token fails
        after_grace = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "sora_token": fam_token,
                "sections": {"appearance_and_experience": {"theme_selection_mode": "night"}},
            },
        )
        self.assertFalse(after_grace["success"])
        self.assertEqual(after_grace["error"]["code"], "invalid_sora_token")

    async def test_home_config_per_device_merge_room_scoping_and_permissions(self) -> None:
        """Home-Shared config merges per device_key, honors removals, and enforces Family room scopes."""
        # Admin configures both living_room and bedroom
        events_before = len(self.hass.bus.events)
        admin_patch = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "device_id": "admin_phone",
                "device_name": "Pixel 9",
                "app_version": "2.16.0",
                "sections": {
                    "device_customizations": {
                        "door_sensor_visual_types": {
                            "dev_living_door": "GARAGE",
                            "dev_bed_light": "WINDOW",
                        },
                        "lock_unlock_guard_modes": {"dev_living_door": "PIN_CODE"},
                        "tamper_alert_enabled_overrides": {"dev_living_door": False},
                    },
                    "scene_buttons": {
                        "scene_button_layout_overrides": {"dev_living_btn": 4},
                        "scene_button_key_labels": {"dev_living_btn": {"1": "Về nhà"}},
                        "scene_button_slot_bindings": {"dev_living_btn": {"1:single": "auto.welcome"}},
                    },
                },
            },
        )
        self.assertTrue(admin_patch["success"])
        self.assertTrue(admin_patch["result"]["changed"])
        self.assertEqual(admin_patch["result"]["revision"], 1)

        home_events = [
            data
            for ev, data in self.hass.bus.events[events_before:]
            if ev == EVENT_HOME_CONFIG_UPDATED
        ]
        self.assertEqual(len(home_events), 1)
        self.assertEqual(home_events[0]["revision"], 1)
        self.assertEqual(home_events[0]["source_device_id"], "admin_phone")

        # Read-only Family user cannot patch
        _, readonly_tok, _ = await self._create_family_token(
            username="guest",
            all_rooms=False,
            allowed_area_ids=["living_room"],
            modify_devices=False,
        )
        denied_readonly = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "sora_token": readonly_tok,
                "sections": {
                    "device_customizations": {
                        "door_sensor_visual_types": {"dev_living_door": "DOOR"}
                    }
                },
            },
        )
        self.assertFalse(denied_readonly["success"])
        self.assertEqual(denied_readonly["error"]["code"], "forbidden")

        # Room-scoped Family user receives ONLY living_room keys on get
        _, fam_tok, _ = await self._create_family_token(
            username="living_mgr",
            all_rooms=False,
            allowed_area_ids=["living_room"],
            modify_devices=True,
        )
        scoped_get = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/get",
                "sora_token": fam_tok,
            },
        )
        self.assertTrue(scoped_get["success"])
        door_map = scoped_get["result"]["sections"]["device_customizations"]["door_sensor_visual_types"]
        self.assertEqual(door_map, {"dev_living_door": "GARAGE"})

        # Out-of-scope patch or removal is rejected with forbidden
        oob_patch = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "sora_token": fam_tok,
                "sections": {
                    "device_customizations": {
                        "door_sensor_visual_types": {"dev_bed_light": "DOOR"}
                    }
                },
            },
        )
        self.assertFalse(oob_patch["success"])
        self.assertEqual(oob_patch["error"]["code"], "forbidden")

        oob_removal = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "sora_token": fam_tok,
                "removals": {"door_sensor_visual_types": ["dev_bed_light"]},
            },
        )
        self.assertFalse(oob_removal["success"])
        self.assertEqual(oob_removal["error"]["code"], "forbidden")

        # In-scope patch + removal preserves dev_bed_light in other rooms!
        in_scope = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "sora_token": fam_tok,
                "device_id": "fam_phone",
                "sections": {
                    "device_customizations": {
                        "door_sensor_visual_types": {"dev_living_door": "MAIN_DOOR"}
                    }
                },
                "removals": {"tamper_alert_enabled_overrides": ["dev_living_door"]},
            },
        )
        self.assertTrue(in_scope["success"])
        self.assertTrue(in_scope["result"]["changed"])
        self.assertEqual(
            in_scope["result"]["sections"]["device_customizations"]["door_sensor_visual_types"],
            {"dev_living_door": "MAIN_DOOR"},
        )

        # Admin still sees bedroom's untouched entry alongside living_room's update
        admin_get = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/home_config/admin/get"},
        )
        self.assertTrue(admin_get["success"])
        full_doors = admin_get["result"]["sections"]["device_customizations"]["door_sensor_visual_types"]
        self.assertEqual(full_doors, {"dev_living_door": "MAIN_DOOR", "dev_bed_light": "WINDOW"})
        self.assertEqual(
            admin_get["result"]["sections"]["device_customizations"]["tamper_alert_enabled_overrides"],
            {},
        )

        # Persistence check after reload
        reloaded = CloudSyncStoreManager(self.hass)
        reloaded_home = await reloaded.async_get_home_config()
        self.assertTrue(reloaded_home["exists"])
        self.assertEqual(
            reloaded_home["sections"]["device_customizations"]["door_sensor_visual_types"]["dev_bed_light"],
            "WINDOW",
        )

        # Non-admin HA user cannot patch home_config
        non_admin_conn = websocket_api.ActiveConnection(user_id="ha_member")
        non_admin_conn.user.is_admin = False
        non_admin_patch = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "sections": {"device_customizations": {"door_sensor_visual_types": {"dev_bed_light": "GATE"}}},
            },
            connection=non_admin_conn,
        )
        self.assertFalse(non_admin_patch["success"])
        self.assertEqual(non_admin_patch["error"]["code"], "forbidden")

        # Admin reset clears home_config and emits reset event
        reset_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/home_config/admin/reset"},
        )
        self.assertTrue(reset_resp["success"])
        self.assertTrue(reset_resp["result"]["reset"])
        after_reset = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/home_config/get"},
        )
        self.assertFalse(after_reset["result"]["exists"])

    async def test_admin_profile_get_and_delete(self) -> None:
        """Admin can inspect (including push_user_prefs) and delete any user's Cloud Sync profile."""
        await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/thresholds_set",
                "thresholds": {
                    "temp_humidity": {
                        "dev_sensor_1": {
                            "temp_alert_enabled": True,
                            "temp_min": 18,
                            "temp_max": 32,
                            "humidity_alert_enabled": True,
                            "humidity_min": 35,
                            "humidity_max": 75,
                        }
                    }
                },
            },
        )
        await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/push/user_prefs_set",
                "alert_types": ["temp", "humidity"],
                "cooldown_seconds": 300,
            },
        )
        home_admin_get = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/home_config/admin/get"},
        )
        self.assertTrue(home_admin_get["success"])
        self.assertEqual(home_admin_get["result"]["alert_thresholds_count"], 1)
        self.assertIn("dev_sensor_1", home_admin_get["result"]["alert_thresholds"]["temp_humidity"])

        await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "sections": {"appearance_and_experience": {"theme_selection_mode": "day"}},
            },
        )
        get_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/admin/get",
                "user_key": "ha:ha_user_1",
                "include_payload": True,
            },
        )
        self.assertTrue(get_resp["success"])
        self.assertEqual(
            get_resp["result"]["sections"]["appearance_and_experience"]["theme_selection_mode"],
            "day",
        )
        self.assertIsNotNone(get_resp["result"]["push_user_prefs"])
        self.assertEqual(get_resp["result"]["push_user_prefs"]["cooldown_seconds"], 300)

        del_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/admin/delete",
                "user_key": "ha:ha_user_1",
            },
        )
        self.assertTrue(del_resp["success"])
        self.assertTrue(del_resp["result"]["deleted"])

        list_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/admin/list"},
        )
        self.assertEqual(list_resp["result"]["profiles"], [])

    async def test_revision_wraparound_and_monotonic_updated_at(self) -> None:
        """Revision wraps safely from CLOUD_SYNC_MAX_REVISION to 1 with strictly monotonic updated_at."""
        mgr = self.hass.data[DOMAIN]["cloud_sync_manager"]

        # 1. Per-User Profile wraparound + legacy overflow
        init_prof = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_a",
                "sections": {"appearance_and_experience": {"theme_selection_mode": "day"}},
            },
        )
        self.assertTrue(init_prof["success"])
        self.assertEqual(init_prof["result"]["revision"], 1)

        safe_suffix = user_key_to_safe_filename("ha:ha_user_1")
        user_store = mgr._get_user_store(safe_suffix)
        stored_user = await user_store.async_load()
        seeded_user_ts = int(time.time() * 1000) + 60_000
        stored_user["revision"] = CLOUD_SYNC_MAX_REVISION
        stored_user["updated_at"] = seeded_user_ts
        await user_store.async_save(stored_user)

        self.hass.bus.events.clear()
        wrapped_prof = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_a",
                "sections": {"dashboard_and_sensors": {"favorite_device_ids": ["light_1"]}},
            },
        )
        self.assertTrue(wrapped_prof["success"])
        self.assertEqual(wrapped_prof["result"]["revision"], 1)
        self.assertGreater(wrapped_prof["result"]["updated_at"], seeded_user_ts)
        self.assertEqual(
            wrapped_prof["result"]["sections"]["appearance_and_experience"]["theme_selection_mode"],
            "day",
        )
        self.assertEqual(
            wrapped_prof["result"]["sections"]["dashboard_and_sensors"]["favorite_device_ids"],
            ["light_1"],
        )
        user_events = [e for e in self.hass.bus.events if e[0] == EVENT_USER_PROFILE_UPDATED]
        self.assertEqual(len(user_events), 1)
        self.assertEqual(user_events[0][1]["revision"], 1)
        self.assertEqual(user_events[0][1]["updated_at"], wrapped_prof["result"]["updated_at"])

        next_prof = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_a",
                "sections": {"appearance_and_experience": {"theme_selection_mode": "night"}},
            },
        )
        self.assertTrue(next_prof["success"])
        self.assertEqual(next_prof["result"]["revision"], 2)
        self.assertGreater(next_prof["result"]["updated_at"], wrapped_prof["result"]["updated_at"])

        # Legacy overflow (> CLOUD_SYNC_MAX_REVISION) wraps cleanly to 1
        stored_user = await user_store.async_load()
        stored_user["revision"] = CLOUD_SYNC_MAX_REVISION + 250
        await user_store.async_save(stored_user)
        overflow_prof = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "device_id": "dev_a",
                "sections": {"appearance_and_experience": {"theme_selection_mode": "sakura"}},
            },
        )
        self.assertTrue(overflow_prof["success"])
        self.assertEqual(overflow_prof["result"]["revision"], 1)

        # 2. Home-Shared Config wraparound
        init_home = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "device_id": "dev_a",
                "sections": {"device_customizations": {"door_sensor_visual_types": {"dev_living_door": "DOOR"}}},
            },
        )
        self.assertTrue(init_home["success"])
        stored_home = await mgr._home_store.async_load()
        seeded_home_ts = int(time.time() * 1000) + 120_000
        stored_home["revision"] = CLOUD_SYNC_MAX_REVISION
        stored_home["updated_at"] = seeded_home_ts
        await mgr._home_store.async_save(stored_home)

        self.hass.bus.events.clear()
        wrapped_home = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "device_id": "dev_a",
                "sections": {"scene_buttons": {"scene_button_layout_overrides": {"dev_living_btn": 4}}},
            },
        )
        self.assertTrue(wrapped_home["success"])
        self.assertEqual(wrapped_home["result"]["revision"], 1)
        self.assertGreater(wrapped_home["result"]["updated_at"], seeded_home_ts)
        self.assertEqual(
            wrapped_home["result"]["sections"]["device_customizations"]["door_sensor_visual_types"]["dev_living_door"],
            "DOOR",
        )
        home_events = [e for e in self.hass.bus.events if e[0] == EVENT_HOME_CONFIG_UPDATED]
        self.assertEqual(len(home_events), 1)
        self.assertEqual(home_events[0][1]["revision"], 1)

        next_home = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "device_id": "dev_a",
                "sections": {"device_customizations": {"door_sensor_visual_types": {"dev_living_door": "WINDOW"}}},
            },
        )
        self.assertTrue(next_home["success"])
        self.assertEqual(next_home["result"]["revision"], 2)
        self.assertGreater(next_home["result"]["updated_at"], wrapped_home["result"]["updated_at"])

        # 3. Admin reset emits monotonic updated_at & subsequent recreate stays strictly newer
        self.hass.bus.events.clear()
        reset_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/home_config/admin/reset"},
        )
        self.assertTrue(reset_resp["success"])
        self.assertEqual(reset_resp["result"], {"reset": True})
        reset_events = [e for e in self.hass.bus.events if e[0] == EVENT_HOME_CONFIG_UPDATED]
        self.assertEqual(len(reset_events), 1)
        self.assertTrue(reset_events[0][1]["reset"])
        self.assertEqual(reset_events[0][1]["revision"], 0)
        reset_ts = reset_events[0][1]["updated_at"]
        self.assertGreater(reset_ts, next_home["result"]["updated_at"])

        recreate_home = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "device_id": "dev_a",
                "sections": {"device_customizations": {"door_sensor_visual_types": {"dev_living_door": "GARAGE"}}},
            },
        )
        self.assertTrue(recreate_home["success"])
        self.assertEqual(recreate_home["result"]["revision"], 1)
        self.assertGreater(recreate_home["result"]["updated_at"], reset_ts)

    async def test_first_login_default_profile_and_legacy_null_normalization(self) -> None:
        """First-login profile/get, patch with nulls, legacy storage nulls, and admin/get contain zero None values."""

        def _assert_no_none(obj: Any, path: str = "root") -> None:
            self.assertIsNotNone(obj, f"Unexpected None at {path}")
            if isinstance(obj, dict):
                for k, v in obj.items():
                    _assert_no_none(v, f"{path}.{k}")
            elif isinstance(obj, list):
                for idx, item in enumerate(obj):
                    _assert_no_none(item, f"{path}[{idx}]")

        # 1. Brand-new Family account profile/get has complete non-null defaults
        account_id, fam_token, _ = await self._create_family_token(username="first_user")
        first_get = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/get", "sora_token": fam_token},
        )
        self.assertTrue(first_get["success"])
        self.assertFalse(first_get["result"]["exists"])
        self.assertNotIn("notifications", first_get["result"]["sections"])
        _assert_no_none(first_get["result"], "first_get")

        # 2. Patch with None fields still stores concrete defaults (zero None values)
        patch_with_nulls = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "sora_token": fam_token,
                "device_id": "dev_first",
                "seed_only": True,
                "sections": {
                    "appearance_and_experience": {
                        "theme_selection_mode": None,
                        "selected_home_avatar_id": None,
                        "devices_layout_mode": None,
                        "app_language": None,
                    },
                    "dashboard_and_sensors": {
                        "selected_indoor_sensor_id": None,
                        "selected_temperature_sensor_id": None,
                        "selected_humidity_sensor_id": None,
                        "selected_pm25_sensor_id": None,
                    },
                },
            },
        )
        self.assertTrue(patch_with_nulls["success"])
        self.assertTrue(patch_with_nulls["result"]["changed"])
        _assert_no_none(patch_with_nulls["result"], "patch_with_nulls")

        # 3. Admin inspect returns non-null default push_user_prefs even before push/user_prefs_set
        admin_get = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/admin/get",
                "user_key": f"sora:{account_id}",
                "include_payload": True,
            },
        )
        self.assertTrue(admin_get["success"])
        self.assertNotIn("notifications", admin_get["result"]["sections"])
        _assert_no_none(admin_get["result"], "admin_get")
        self.assertEqual(admin_get["result"]["push_user_prefs"]["cooldown_seconds"], 300)
        self.assertIn("safety", admin_get["result"]["push_user_prefs"]["alert_groups"])
        self.assertEqual(
            admin_get["result"]["push_user_prefs"]["alert_groups"],
            ["safety", "security", "environment", "maintenance", "system", "assistant"],
        )

        # 4. Legacy stored profile with null fields + deprecated notifications section is normalized on load
        mgr = self.hass.data[DOMAIN]["cloud_sync_manager"]
        safe_suffix = user_key_to_safe_filename(f"sora:{account_id}")
        user_store = mgr._get_user_store(safe_suffix)
        await user_store.async_save(
            {
                "user_key": f"sora:{account_id}",
                "revision": 3,
                "updated_at": int(time.time() * 1000),
                "size_bytes": 64,
                "sections": {
                    "appearance_and_experience": {
                        "theme_selection_mode": None,
                        "selected_home_avatar_id": None,
                        "devices_layout_mode": "",
                        "app_language": None,
                    },
                    "dashboard_and_sensors": {
                        "selected_indoor_sensor_id": None,
                        "selected_temperature_sensor_id": None,
                    },
                    "notifications": {
                        "push_notifications_enabled": True,
                    },
                },
            }
        )
        legacy_get = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/get", "sora_token": fam_token},
        )
        self.assertTrue(legacy_get["success"])
        self.assertNotIn("notifications", legacy_get["result"]["sections"])
        _assert_no_none(legacy_get["result"], "legacy_get")
        self.assertEqual(
            legacy_get["result"]["sections"]["appearance_and_experience"]["selected_home_avatar_id"],
            "garden_home",
        )
        self.assertEqual(
            legacy_get["result"]["sections"]["dashboard_and_sensors"]["selected_indoor_sensor_id"],
            "",
        )

    async def test_family_token_and_family_user_key_prefix_cloud_sync(self) -> None:
        """Cloud Sync accepts neutral family_token and family:<id> profile storage keys."""
        self.assertEqual(user_key_to_safe_filename("family:acc_1"), "family_acc_1")
        self.assertEqual(safe_filename_to_user_key("family_acc_1"), "family:acc_1")

        account_id, fam_token, _ = await self._create_family_token(
            username="nova_user",
            all_rooms=True,
            modify_devices=True,
        )
        patch_prof = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "family_token": fam_token,
                "device_id": "flutter_ios_1",
                "sections": {"appearance_and_experience": {"theme_selection_mode": "night"}},
            },
        )
        self.assertTrue(patch_prof["success"])

        get_prof = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/get", "family_token": fam_token},
        )
        self.assertTrue(get_prof["success"])
        self.assertEqual(
            get_prof["result"]["sections"]["appearance_and_experience"]["theme_selection_mode"],
            "night",
        )

        patch_home = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/home_config/patch",
                "family_token": fam_token,
                "sections": {
                    "device_customizations": {"door_sensor_visual_types": {"dev_living_door": "GATE"}}
                },
            },
        )
        self.assertTrue(patch_home["success"])
        get_home = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/home_config/get", "family_token": fam_token},
        )
        self.assertTrue(get_home["success"])
        self.assertEqual(
            get_home["result"]["sections"]["device_customizations"]["door_sensor_visual_types"]["dev_living_door"],
            "GATE",
        )

        # Also verify admin/list enriches stored family:<account_id> profiles as user_type="family"
        mgr = self.hass.data[DOMAIN]["cloud_sync_manager"]
        await mgr.async_patch_user_profile(
            f"family:{account_id}",
            sections={"appearance_and_experience": {"theme_selection_mode": "day"}},
        )
        list_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/admin/list"},
        )
        self.assertTrue(list_resp["success"])
        fam_entries = [
            p for p in list_resp["result"]["profiles"] if p["user_key"] == f"family:{account_id}"
        ]
        self.assertEqual(len(fam_entries), 1)
        self.assertEqual(fam_entries[0]["user_type"], "family")
        self.assertEqual(fam_entries[0]["username"], "nova_user")

    async def test_app_id_namespacing_isolation_and_account_cleanup(self) -> None:
        """Tier-1 user profiles support optional app_id namespace without overwriting default or sibling apps."""
        account_id, fam_token, _ = await self._create_family_token(
            username="multi_app_user",
            all_rooms=True,
        )

        p_default = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "family_token": fam_token,
                "sections": {"appearance_and_experience": {"theme_selection_mode": "auto"}},
            },
        )
        self.assertTrue(p_default["success"])
        self.assertNotIn("app_id", p_default["result"])

        events_before = len(self.hass.bus.events)
        p_nova = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "family_token": fam_token,
                "app_id": "Nova_Home",
                "sections": {"appearance_and_experience": {"theme_selection_mode": "night"}},
            },
        )
        self.assertTrue(p_nova["success"])
        self.assertEqual(p_nova["result"]["app_id"], "nova_home")

        p_alpha = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/patch",
                "family_token": fam_token,
                "app_id": "alpha-ios",
                "sections": {"appearance_and_experience": {"theme_selection_mode": "day"}},
            },
        )
        self.assertTrue(p_alpha["success"])
        self.assertEqual(p_alpha["result"]["app_id"], "alpha-ios")

        fired = [
            e for e in self.hass.bus.events[events_before:]
            if e[0] == EVENT_USER_PROFILE_UPDATED
        ]
        self.assertEqual(fired[0][1]["app_id"], "nova_home")
        self.assertEqual(fired[1][1]["app_id"], "alpha-ios")

        g_default = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/get", "family_token": fam_token},
        )
        g_nova = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/get",
                "family_token": fam_token,
                "app_id": "nova_home",
            },
        )
        g_alpha = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/get",
                "family_token": fam_token,
                "app_id": "alpha-ios",
            },
        )
        self.assertEqual(
            g_default["result"]["sections"]["appearance_and_experience"]["theme_selection_mode"],
            "auto",
        )
        self.assertEqual(
            g_nova["result"]["sections"]["appearance_and_experience"]["theme_selection_mode"],
            "night",
        )
        self.assertEqual(
            g_alpha["result"]["sections"]["appearance_and_experience"]["theme_selection_mode"],
            "day",
        )

        for bad_app in ("../evil", "has.dot", "bad/slash"):
            bad_res = await dispatch_ws(
                self.hass,
                {
                    "id": self._next_id(),
                    "type": f"{DOMAIN}/profile/get",
                    "family_token": fam_token,
                    "app_id": bad_app,
                },
            )
            self.assertFalse(bad_res["success"])
            self.assertEqual(bad_res["error"]["code"], "validation_error")

        list_all = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/admin/list"},
        )
        self.assertTrue(list_all["success"])
        nova_only = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/admin/list", "app_id": "nova_home"},
        )
        self.assertEqual(len(nova_only["result"]["profiles"]), 1)
        self.assertEqual(nova_only["result"]["profiles"][0]["app_id"], "nova_home")

        admin_get_nova = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/profile/admin/get",
                "user_key": f"family:{account_id}",
                "app_id": "nova_home",
            },
        )
        self.assertTrue(admin_get_nova["success"])
        self.assertEqual(admin_get_nova["result"]["app_id"], "nova_home")

        del_acc = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/delete",
                "account_id": account_id,
            },
        )
        self.assertTrue(del_acc["success"])
        after_list = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/profile/admin/list"},
        )
        self.assertEqual(
            [p for p in after_list["result"]["profiles"] if account_id in p["user_key"]],
            [],
        )


if __name__ == "__main__":
    unittest.main()
