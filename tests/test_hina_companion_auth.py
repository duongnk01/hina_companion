"""Unit tests for Hina Companion Sora Family authentication, OTP, scopes, and cleanup."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sys
import tempfile
import time
import types
from typing import Any
import unittest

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
from custom_components.hina_companion.auth.http_view import HinaAuthExchangeOtpView  # noqa: E402
from custom_components.hina_companion.auth.models import FamilyAccount  # noqa: E402
from custom_components.hina_companion.panel import HinaCompanionPanelAssetView  # noqa: E402
from custom_components.hina_companion.const import (  # noqa: E402
    DOMAIN,
    EVENT_AUTH_UPDATED,
    PANEL_URL_PATH,
    UNASSIGNED_AREA_ID,
)


@dataclass
class _FakeHaUser:
    id: str
    name: str
    is_admin: bool = True
    is_owner: bool = True
    is_active: bool = True


@dataclass
class _FakeRefreshToken:
    id: str
    user: _FakeHaUser
    client_name: str = ""


class _FakeHaAuth:
    def __init__(self, users: list[_FakeHaUser]) -> None:
        self._users = users
        self._counter = 0

    async def async_get_users(self) -> list[_FakeHaUser]:
        return list(self._users)

    async def async_create_refresh_token(
        self,
        user: _FakeHaUser,
        client_name: str = "",
        token_type: str = "",
    ) -> _FakeRefreshToken:
        self._counter += 1
        self._last_client_name = client_name
        return _FakeRefreshToken(id=f"rt_{self._counter}", user=user, client_name=client_name)

    def async_create_access_token(self, refresh_token: _FakeRefreshToken) -> str:
        return f"ha_access_{refresh_token.id}"


@dataclass
class _FakeState:
    entity_id: str
    state: str = "on"
    attributes: dict[str, Any] | None = None


class _FakeStates:
    def __init__(self, states: list[_FakeState] | None = None) -> None:
        self._states = states or []

    def async_all(self) -> list[_FakeState]:
        return list(self._states)


class _FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.listeners: dict[str, list[Any]] = {}

    def async_fire(self, event_type: str, event_data: dict[str, Any] | None = None) -> None:
        self.events.append((event_type, dict(event_data or {})))

    def async_listen(self, event_type: str, cb: Any):
        listeners = self.listeners.setdefault(event_type, [])
        listeners.append(cb)

        def _unsub() -> None:
            if cb in listeners:
                listeners.remove(cb)

        return _unsub


class _FakeRequest:
    def __init__(self, hass: HomeAssistant, body: Any, remote: str = "127.0.0.1") -> None:
        self.app = {"hass": hass}
        self._body = body
        self.remote = remote

    async def json(self) -> Any:
        return self._body


class TestHinaCompanionAuth(unittest.IsolatedAsyncioTestCase):
    """Comprehensive tests for Sora Family auth module."""

    async def asyncSetUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(config_dir=self._tmp_dir.name)
        self.hass.auth = _FakeHaAuth([_FakeHaUser(id="admin_1", name="Owner")])
        self.hass.bus = _FakeBus()
        self.hass.states = _FakeStates(
            [
                _FakeState(
                    entity_id="scene.good_night",
                    attributes={"entity_id": ["light.living", "light.bedroom"]},
                ),
                _FakeState(
                    entity_id="device_tracker.pixel_a",
                    state="home",
                    attributes={"friendly_name": "Pixel A"},
                ),
                _FakeState(
                    entity_id="device_tracker.iphone_b",
                    state="not_home",
                    attributes={"friendly_name": "iPhone B"},
                ),
            ]
        )
        self.entry = ConfigEntry(entry_id="test_auth_entry")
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

    async def test_info_capability_and_panel_registration(self) -> None:
        res = await dispatch_ws(self.hass, {"id": self._next_id(), "type": "hina_companion/info"})
        self.assertTrue(res["success"])
        auth_cap = res["result"]["capabilities"]["auth"]
        self.assertTrue(auth_cap["enabled"])
        self.assertEqual(auth_cap["schema_version"], 2)

        panels = [p for p in self._panel_calls if p["frontend_url_path"] == PANEL_URL_PATH]
        self.assertEqual(len(panels), 1)
        self.assertTrue(panels[0]["require_admin"])

        asset_views = [v for v in self.hass.http.views if isinstance(v, HinaCompanionPanelAssetView)]
        self.assertEqual(len(asset_views), 1)
        resp = await asset_views[0].get(_FakeRequest(self.hass, {}))
        self.assertEqual(resp.status, 200)
        self.assertIn("hina-companion-panel", resp.body.decode("utf-8"))

    async def test_otp_exchange_and_rate_limit(self) -> None:
        create_res = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/auth/otp/create", "note": "Pixel 9"},
        )
        self.assertTrue(create_res["success"])
        otp_code = create_res["result"]["code"]
        self.assertEqual(len(otp_code), 6)

        list_res = await dispatch_ws(
            self.hass, {"id": self._next_id(), "type": "hina_companion/auth/otp/list"}
        )
        self.assertEqual(len(list_res["result"]["otps"]), 1)
        otp_id = create_res["result"].get("otp_id") or list_res["result"]["otps"][0]["otp_id"]

        otp_views = [v for v in self.hass.http.views if isinstance(v, HinaAuthExchangeOtpView)]
        self.assertEqual(len(otp_views), 1)
        view = otp_views[0]

        # Valid exchange keeps OTP active until login/revoke (consume=False)
        ok_resp = await view.post(
            _FakeRequest(self.hass, {"otp": otp_code}, remote="10.0.0.5")
        )
        self.assertEqual(ok_resp.status, 200)
        ok_data = json.loads(ok_resp.body.decode("utf-8"))
        self.assertTrue(ok_data["access_token"].startswith("ha_access_"))
        self.assertIn("home_signature", ok_data)
        self.assertTrue(self.hass.auth._last_client_name.startswith("Hina Family (SmartHome Device)"))

        # Re-using same OTP before login/revoke still succeeds
        reuse_resp = await view.post(
            _FakeRequest(self.hass, {"otp": otp_code, "device_name": "Pixel 9"}, remote="10.0.0.5")
        )
        self.assertEqual(reuse_resp.status, 200)

        # Revoking OTP invalidates it; subsequent exchange fails (attempt 1 of 5)
        revoke_res = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/auth/otp/revoke", "otp_id": otp_id},
        )
        self.assertTrue(revoke_res["success"])
        revoked_resp = await view.post(
            _FakeRequest(self.hass, {"otp": otp_code, "device_name": "Pixel 9"}, remote="10.0.0.5")
        )
        self.assertEqual(revoked_resp.status, 400)

        # Rate limit after 5 attempts in 60s
        for _ in range(4):
            bad_resp = await view.post(
                _FakeRequest(self.hass, {"otp": "000000"}, remote="10.0.0.5")
            )
            self.assertEqual(bad_resp.status, 400)
        limited_resp = await view.post(
            _FakeRequest(self.hass, {"otp": "000000"}, remote="10.0.0.5")
        )
        self.assertEqual(limited_resp.status, 429)

    async def test_account_crud_login_profile_and_events(self) -> None:
        create_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/accounts/create",
                "username": "Minh_01",
                "display_name": "Minh",
                "password": "secret123",
                "enabled": True,
                "permissions": {
                    "all_rooms": False,
                    "allowed_area_ids": ["living_room", UNASSIGNED_AREA_ID],
                    "modify_devices": True,
                    "manage_devices": False,
                    "modify_automations": False,
                },
            },
        )
        self.assertTrue(create_res["success"])
        account = create_res["result"]["account"]
        self.assertEqual(account["username"], "minh_01")
        account_id = account["account_id"]

        # Login with Sora credentials
        login_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/login",
                "username": "minh_01",
                "password": "secret123",
                "device_name": "Pixel 9",
                "app_version": "2.11.0",
            },
        )
        self.assertTrue(login_res["success"])
        sora_token = login_res["result"]["sora_token"]
        session_id = login_res["result"]["session_id"]
        self.assertIn("scene.good_night", login_res["result"]["scope_metadata"]["entity_referenced_areas"])

        # Patch & get Per-User Cloud Profile for Family account
        save_prof = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/profile/patch",
                "sora_token": sora_token,
                "device_id": "dev_px9",
                "device_name": "Pixel 9",
                "app_version": "2.16.0",
                "sections": {
                    "dashboard_and_sensors": {"favorite_device_ids": ["light.living"]}
                },
            },
        )
        self.assertTrue(save_prof["success"])

        get_prof = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/profile/get",
                "sora_token": sora_token,
            },
        )
        self.assertTrue(get_prof["result"]["exists"])
        self.assertEqual(
            get_prof["result"]["sections"]["dashboard_and_sensors"]["favorite_device_ids"],
            ["light.living"],
        )

        # Update permissions emits hina_companion_auth_updated
        upd_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/accounts/update",
                "account_id": account_id,
                "permissions": {
                    "all_rooms": True,
                    "allowed_area_ids": [],
                    "modify_devices": True,
                    "manage_devices": True,
                    "modify_automations": True,
                },
            },
        )
        self.assertTrue(upd_res["success"])
        self.assertTrue(
            any(
                ev == EVENT_AUTH_UPDATED and data.get("action") == "permissions_updated"
                for ev, data in self.hass.bus.events
            )
        )

        # Change password
        chg_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/change_password",
                "sora_token": sora_token,
                "current_password": "secret123",
                "new_password": "newpass456",
            },
        )
        self.assertTrue(chg_res["success"])

        # Revoke session emits session_revoked and invalidates sora_token
        rev_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/sessions/revoke",
                "session_id": session_id,
            },
        )
        self.assertTrue(rev_res["success"])
        me_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/me",
                "sora_token": sora_token,
            },
        )
        self.assertFalse(me_res["success"])
        self.assertEqual(me_res["error"]["code"], "invalid_sora_token")

        # Delete account
        del_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/accounts/delete",
                "account_id": account_id,
            },
        )
        self.assertTrue(del_res["success"])
        self.assertTrue(
            any(
                ev == EVENT_AUTH_UPDATED and data.get("action") == "account_deleted"
                for ev, data in self.hass.bus.events
            )
        )

    async def test_delete_account_cleans_up_cloud_sync_profile(self) -> None:
        """Deleting a Sora Family account also deletes its Tier-1 Cloud Sync profile."""
        create_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/accounts/create",
                "username": "lan",
                "display_name": "Lan",
                "password": "secret123",
                "enabled": True,
                "permissions": {"all_rooms": True},
            },
        )
        self.assertTrue(create_res["success"])
        account_id = create_res["result"]["account"]["account_id"]

        login_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/login",
                "username": "lan",
                "password": "secret123",
                "device_name": "Pixel 9",
                "app_version": "2.16.0",
            },
        )
        sora_token = login_res["result"]["sora_token"]

        save_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/profile/patch",
                "sora_token": sora_token,
                "device_id": "dev_px9",
                "device_name": "Pixel 9",
                "app_version": "2.16.0",
                "sections": {
                    "appearance_and_experience": {"theme_selection_mode": "dark"},
                    "dashboard_and_sensors": {"favorite_device_ids": ["light.bedroom"]},
                },
            },
        )
        self.assertTrue(save_res["success"])

        del_acc = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/accounts/delete",
                "account_id": account_id,
            },
        )
        self.assertTrue(del_acc["success"])

        list_after = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/profile/admin/list"},
        )
        self.assertEqual(list_after["result"]["profiles"], [])

        legacy_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/auth/profiles/list"},
        )
        self.assertFalse(legacy_resp["success"])
        self.assertEqual(legacy_resp["error"]["code"], "unknown_command")

    async def test_family_token_neutral_auth_flow_and_cleanup(self) -> None:
        """Neutral family_token works across me/scope_metadata/change_password/logout and dual-key cleanup."""
        create_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/accounts/create",
                "username": "hina_member",
                "display_name": "Hina Member",
                "password": "secret123",
                "enabled": True,
                "permissions": {"all_rooms": True},
            },
        )
        self.assertTrue(create_res["success"])
        account_id = create_res["result"]["account"]["account_id"]

        login_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/login",
                "username": "hina_member",
                "password": "secret123",
                "device_name": "iPhone 16",
                "app_version": "1.0.0",
            },
        )
        self.assertTrue(login_res["success"])
        family_token = login_res["result"]["family_token"]
        self.assertEqual(family_token, login_res["result"]["sora_token"])
        self.assertFalse(family_token.startswith("sora_"))

        me_res = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/auth/me", "family_token": family_token},
        )
        self.assertTrue(me_res["success"])
        self.assertEqual(me_res["result"]["account"]["account_id"], account_id)

        scope_res = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/auth/scope_metadata", "family_token": family_token},
        )
        self.assertTrue(scope_res["success"])
        self.assertIn("scene.good_night", scope_res["result"]["entity_referenced_areas"])

        chg_res = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/auth/change_password",
                "family_token": family_token,
                "current_password": "secret123",
                "new_password": "newpass456",
            },
        )
        self.assertTrue(chg_res["success"])

        missing_res = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/auth/me"},
        )
        self.assertFalse(missing_res["success"])
        self.assertEqual(missing_res["error"]["code"], "invalid_sora_token")

        logout_res = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/auth/logout", "family_token": family_token},
        )
        self.assertTrue(logout_res["success"])
        self.assertTrue(logout_res["result"]["logged_out"])

        # Seed a neutral family:<account_id> Cloud Sync profile and verify delete_account removes it
        cloud_mgr = self.hass.data[DOMAIN]["cloud_sync_manager"]
        await cloud_mgr.async_patch_user_profile(
            f"family:{account_id}",
            sections={"appearance_and_experience": {"theme_selection_mode": "dawn"}},
        )
        del_acc = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/auth/accounts/delete", "account_id": account_id},
        )
        self.assertTrue(del_acc["success"])
        prof_after = await cloud_mgr.async_get_user_profile(f"family:{account_id}")
        self.assertFalse(prof_after["exists"])

    async def test_tracker_binding_crud_uniqueness_and_validation(self) -> None:
        # 1. Accounts list includes discovered device_tracker.* entities
        list_res = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/auth/accounts/list"},
        )
        self.assertTrue(list_res["success"])
        trackers = {t["entity_id"]: t for t in list_res["result"]["device_trackers"]}
        self.assertIn("device_tracker.pixel_a", trackers)
        self.assertEqual(trackers["device_tracker.pixel_a"]["name"], "Pixel A")
        self.assertEqual(trackers["device_tracker.pixel_a"]["state"], "home")

        # 2. Create account with valid binding (uppercase/whitespace normalized)
        acc_a = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": "member_a",
                "display_name": "Thành viên A",
                "password": "secret123",
                "tracker_entity_id": "  device_tracker.Pixel_A  ",
                "notify_presence": True,
            },
        )
        self.assertTrue(acc_a["success"])
        id_a = acc_a["result"]["account"]["account_id"]
        self.assertEqual(acc_a["result"]["account"]["tracker_entity_id"], "device_tracker.pixel_a")
        self.assertTrue(acc_a["result"]["account"]["notify_presence"])

        # 3. Create second account & reassign same tracker -> automatically unbinds acc_a
        acc_b = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": "member_b",
                "display_name": "Thành viên B",
                "password": "secret123",
            },
        )
        self.assertTrue(acc_b["success"])
        id_b = acc_b["result"]["account"]["account_id"]

        bind_b = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/update",
                "account_id": id_b,
                "tracker_entity_id": "device_tracker.pixel_a",
                "notify_presence": False,
            },
        )
        self.assertTrue(bind_b["success"])
        self.assertEqual(bind_b["result"]["account"]["tracker_entity_id"], "device_tracker.pixel_a")
        self.assertFalse(bind_b["result"]["account"]["notify_presence"])

        auth_mgr = self.hass.data[DOMAIN]["auth_manager"]
        self.assertEqual(auth_mgr.find_account_by_tracker_entity("device_tracker.pixel_a").account_id, id_b)

        # Updating display_name without tracker_entity_id preserves existing binding & notify_presence
        keep_b = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/update",
                "account_id": id_b,
                "display_name": "Thành viên B2",
            },
        )
        self.assertTrue(keep_b["success"])
        self.assertEqual(keep_b["result"]["account"]["tracker_entity_id"], "device_tracker.pixel_a")
        self.assertFalse(keep_b["result"]["account"]["notify_presence"])

        list_after = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": f"{DOMAIN}/auth/accounts/list"},
        )
        by_id = {a["account_id"]: a for a in list_after["result"]["accounts"]}
        self.assertIsNone(by_id[id_a]["tracker_entity_id"])
        self.assertEqual(by_id[id_b]["tracker_entity_id"], "device_tracker.pixel_a")

        # 4. Unbind via empty string and via None
        unbind_empty = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/update",
                "account_id": id_b,
                "tracker_entity_id": "",
                "notify_presence": True,
            },
        )
        self.assertTrue(unbind_empty["success"])
        self.assertIsNone(unbind_empty["result"]["account"]["tracker_entity_id"])
        self.assertTrue(unbind_empty["result"]["account"]["notify_presence"])
        self.assertIsNone(auth_mgr.find_account_by_tracker_entity("device_tracker.pixel_a"))

        rebind_a = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/update",
                "account_id": id_a,
                "tracker_entity_id": "device_tracker.iphone_b",
            },
        )
        self.assertTrue(rebind_a["success"])
        unbind_none = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/update",
                "account_id": id_a,
                "tracker_entity_id": None,
            },
        )
        self.assertTrue(unbind_none["success"])
        self.assertIsNone(unbind_none["result"]["account"]["tracker_entity_id"])

        # 5. Invalid tracker_entity_id rejected with validation_error
        bad_bind = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": f"{DOMAIN}/auth/accounts/update",
                "account_id": id_a,
                "tracker_entity_id": "sensor.temp",
            },
        )
        self.assertFalse(bad_bind["success"])
        self.assertEqual(bad_bind["error"]["code"], "validation_error")

        # 6. Legacy from_dict defaults cleanly
        legacy = FamilyAccount.from_dict(
            {
                "account_id": "acc_legacy",
                "username": "legacy",
                "display_name": "Legacy",
                "password_hash": "hash",
            }
        )
        self.assertIsNone(legacy.tracker_entity_id)
        self.assertTrue(legacy.notify_presence)
