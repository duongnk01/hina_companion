"""Unit tests for Hina Companion Kiosk 3D module and direct 6-digit PIN auth."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
import tempfile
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
from custom_components.hina_companion.const import (  # noqa: E402
    DOMAIN,
    EVENT_KIOSK3D_UPDATED,
    KIOSK_PIN_MAX_ATTEMPTS,
    KIOSK_STANDBY_ROOMS,
    KIOSK_STANDBY_VIEW_ONLY_HOUSE,
    UNASSIGNED_AREA_ID,
)
from custom_components.hina_companion.kiosk3d.filter import (  # noqa: E402
    NEONPLAN3D_SIGNAL_BUILDING_UPDATED,
)
from homeassistant.components import websocket_api  # noqa: E402
from homeassistant.helpers.dispatcher import async_dispatcher_send  # noqa: E402
from homeassistant.helpers import device_registry as dr, entity_registry as er  # noqa: E402


@dataclass
class _FakeUser:
    id: str
    name: str
    is_admin: bool = True


class _FakePlan:
    def __init__(self, building: dict[str, Any], revision: int = 1) -> None:
        self.building = building
        self.revision = revision


class _FakeNeonPlanData:
    def __init__(self, building: dict[str, Any], revision: int = 3) -> None:
        self.building = building
        self.revision = revision
        self._plans: dict[str, _FakePlan] = {}

    def plan(self, plan_id: str) -> _FakePlan | None:
        return self._plans.get(plan_id)


def _sample_building() -> dict[str, Any]:
    return {
        "version": 1,
        "settings": {
            "wall_exterior": 0.24,
            "wall_interior": 0.12,
            "energy": {"grid_sensor": "sensor.grid_power"},
            "presence": {"tracker": "device_tracker.dad"},
        },
        "floors": [
            {
                "id": "eg",
                "name": "Ground",
                "elevation": 0.0,
                "height": 2.5,
                "rooms": [
                    {
                        "id": "room_living",
                        "name": "Living Room",
                        "area_id": "area_living",
                        "points": [[0, 0], [5, 0], [5, 4], [0, 4]],
                        "floor_material": "wood",
                        "panel": ["light.living_main", "light.bedroom_secret"],
                        "hidden": [],
                        "cleaning": "script.clean_living",
                    },
                    {
                        "id": "room_bed",
                        "name": "Master Bedroom",
                        "area_id": "area_bed",
                        "points": [[5, 0], [9, 0], [9, 4], [5, 4]],
                        "floor_material": "carpet",
                        "panel": ["light.bedroom_secret"],
                        "hidden": [],
                        "cleaning": "script.clean_bed",
                    },
                    {
                        "id": "room_hall",
                        "name": "Hallway",
                        "area_id": None,
                        "points": [[0, 4], [5, 4], [5, 6], [0, 6]],
                        "floor_material": "tile",
                        "panel": ["light.hall"],
                        "hidden": [],
                    },
                ],
                "outdoor": [],
                "furniture": [],
                "openings": [
                    {
                        "id": "door_1",
                        "room_id": "room_bed",
                        "edge": 0,
                        "offset": 1.0,
                        "width": 0.9,
                        "type": "door",
                        "sill": 0.0,
                        "sensor": "binary_sensor.bed_door",
                    }
                ],
                "placements": [
                    {"id": "p1", "entity_id": "light.living_main", "x": 1.0, "y": 2.4, "z": 1.0},
                    {"id": "p2", "entity_id": "light.bedroom_secret", "x": 7.0, "y": 2.4, "z": 1.0},
                    {"id": "p3", "entity_id": "light.hall", "x": 2.0, "y": 2.4, "z": 5.0},
                ],
            }
        ],
    }


class TestHinaCompanionKiosk3d(unittest.IsolatedAsyncioTestCase):
    async def _ws(self, msg: dict[str, Any], *, user: _FakeUser | None = None) -> dict[str, Any]:
        self._msg_id += 1
        u = user or self.admin_user
        conn = websocket_api.ActiveConnection(user_id=u.id, is_admin=u.is_admin)
        return await dispatch_ws(self.hass, {"id": self._msg_id, **msg}, connection=conn)

    async def asyncSetUp(self) -> None:
        self._msg_id = 0
        self._tmpdir = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(config_dir=self._tmpdir.name)
        self.entry = ConfigEntry(entry_id="test_kiosk3d", domain=DOMAIN)
        self.admin_user = _FakeUser(id="ha_admin", name="Admin", is_admin=True)
        self.non_admin_user = _FakeUser(id="ha_member", name="Member", is_admin=False)
        self.hass.data["neonplan3d"] = _FakeNeonPlanData(_sample_building(), revision=7)

        # Register HA entities with areas
        er_reg = er.async_get(self.hass)
        dr_reg = dr.async_get(self.hass)
        dev_living = dr_reg.async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={(DOMAIN, "dev_living")},
            name="Living Light",
        )
        dr_reg.async_update_device(dev_living.id, area_id="area_living")
        er_reg.async_get_or_create(
            "light", "test", "living_main", suggested_object_id="living_main", device_id=dev_living.id, area_id="area_living"
        )
        er_reg.async_get_or_create(
            "light", "test", "bedroom_secret", suggested_object_id="bedroom_secret", area_id="area_bed"
        )
        er_reg.async_get_or_create("light", "test", "hall", suggested_object_id="hall")
        # intentionally leave light.hall unassigned
        er_reg.async_get_or_create(
            "script", "test", "clean_living", suggested_object_id="clean_living", area_id="area_living"
        )
        er_reg.async_get_or_create(
            "script", "test", "clean_bed", suggested_object_id="clean_bed", area_id="area_bed"
        )
        er_reg.async_get_or_create(
            "binary_sensor", "test", "bed_door", suggested_object_id="bed_door", area_id="area_bed"
        )

        await async_setup_entry(self.hass, self.entry)

    async def asyncTearDown(self) -> None:
        await async_unload_entry(self.hass, self.entry)
        self._tmpdir.cleanup()

    async def test_kiosk_pin_uniqueness_and_direct_login(self) -> None:
        # Invalid PIN format rejected
        err_res = await self._ws(
            {
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": "alice",
                "display_name": "Alice",
                "password": "password1",
                "kiosk_pin": "1234",
                "permissions": {"all_rooms": False, "allowed_area_ids": ["area_living"]},
            },
            user=self.admin_user,
        )
        self.assertFalse(err_res["success"])
        self.assertEqual(err_res["error"]["code"], "validation_error")

        # Create Alice with valid 6-digit PIN
        res_a = await self._ws(
            {
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": "alice",
                "display_name": "Alice",
                "password": "password1",
                "kiosk_pin": "112233",
                "permissions": {"all_rooms": False, "allowed_area_ids": ["area_living"]},
            },
            user=self.admin_user,
        )
        self.assertTrue(res_a["success"], res_a)
        self.assertTrue(res_a["result"]["account"]["has_kiosk_pin"])
        self.assertNotIn("kiosk_pin_hash", res_a["result"]["account"])

        # Duplicate PIN for Bob rejected
        res_dup = await self._ws(
            {
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": "bob",
                "display_name": "Bob",
                "password": "password2",
                "kiosk_pin": "112233",
                "permissions": {"all_rooms": False, "allowed_area_ids": ["area_bed"]},
            },
            user=self.admin_user,
        )
        self.assertFalse(res_dup["success"])
        self.assertEqual(res_dup["error"]["code"], "duplicate_kiosk_pin")

        # Admin PIN colliding with Alice's PIN rejected
        res_admin_dup = await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/config_set",
                "admin_pin": "112233",
            },
            user=self.admin_user,
        )
        self.assertFalse(res_admin_dup["success"])
        self.assertEqual(res_admin_dup["error"]["code"], "duplicate_kiosk_pin")

        # Set distinct Admin PIN
        res_admin_ok = await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/config_set",
                "admin_pin": "998877",
                "idle_timeout_seconds": 120,
            },
            user=self.admin_user,
        )
        self.assertTrue(res_admin_ok["success"], res_admin_ok)
        self.assertTrue(res_admin_ok["result"]["has_admin_pin"])
        self.assertEqual(res_admin_ok["result"]["standby_mode"], KIOSK_STANDBY_VIEW_ONLY_HOUSE)

        # Direct 6-digit PIN login resolves Alice without username
        login_alice = await self._ws(
            {"type": f"{DOMAIN}/kiosk3d/pin_login", "pin": "112233"},
            user=self.admin_user,
        )
        self.assertTrue(login_alice["success"], login_alice)
        self.assertEqual(login_alice["result"]["mode"], "family")
        self.assertEqual(login_alice["result"]["account"]["username"], "alice")
        self.assertTrue(login_alice["result"]["family_token"].startswith("fam_"))

        # Direct 6-digit Admin PIN resolves admin
        login_admin = await self._ws(
            {"type": f"{DOMAIN}/kiosk3d/pin_login", "pin": "998877"},
            user=self.admin_user,
        )
        self.assertTrue(login_admin["success"], login_admin)
        self.assertEqual(login_admin["result"]["mode"], "admin")

    async def test_rate_limit_lockout(self) -> None:
        for i in range(KIOSK_PIN_MAX_ATTEMPTS):
            res = await self._ws(
                {
                    "type": f"{DOMAIN}/kiosk3d/pin_login",
                    "pin": f"00000{i}",
                    "device_id": "tablet_living",
                },
                user=self.admin_user,
            )
            self.assertFalse(res["success"])
            if i < KIOSK_PIN_MAX_ATTEMPTS - 1:
                self.assertEqual(res["error"]["code"], "invalid_pin")
            else:
                self.assertEqual(res["error"]["code"], "rate_limited")

        # Next attempt while locked out returns rate_limited immediately
        blocked = await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/pin_login",
                "pin": "123456",
                "device_id": "tablet_living",
            },
            user=self.admin_user,
        )
        self.assertFalse(blocked["success"])
        self.assertEqual(blocked["error"]["code"], "rate_limited")

    async def test_server_side_building_filtering_and_zero_room_guard(self) -> None:
        # Default Standby is view_only_house
        standby = await self._ws(
            {"type": f"{DOMAIN}/kiosk3d/building"},
            user=self.admin_user,
        )
        self.assertTrue(standby["success"], standby)
        self.assertTrue(standby["result"]["has_access"])
        self.assertTrue(standby["result"]["all_rooms"])
        self.assertTrue(standby["result"]["view_only"])
        self.assertEqual(standby["result"]["revision"], 7)

        # Create scoped user with only area_living
        await self._ws(
            {
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": "kid_living",
                "display_name": "Kid",
                "password": "password1",
                "kiosk_pin": "224466",
                "permissions": {"all_rooms": False, "allowed_area_ids": ["area_living"]},
            },
            user=self.admin_user,
        )
        tok_res = await self._ws(
            {"type": f"{DOMAIN}/kiosk3d/pin_login", "pin": "224466"},
            user=self.admin_user,
        )
        token = tok_res["result"]["family_token"]

        scoped = await self._ws(
            {"type": f"{DOMAIN}/kiosk3d/building", "family_token": token},
            user=self.admin_user,
        )
        self.assertTrue(scoped["success"], scoped)
        self.assertTrue(scoped["result"]["has_access"])
        self.assertFalse(scoped["result"]["all_rooms"])
        self.assertFalse(scoped["result"]["view_only"])
        self.assertEqual(scoped["result"]["allowed_room_ids"], ["room_living"])
        self.assertIn("light.living_main", scoped["result"]["allowed_entity_ids"])
        self.assertNotIn("light.bedroom_secret", scoped["result"]["allowed_entity_ids"])
        self.assertNotIn("light.hall", scoped["result"]["allowed_entity_ids"])

        # Ensure forbidden room metadata and placements are stripped from JSON payload
        floor0 = scoped["result"]["building"]["floors"][0]
        placement_ids = {p["entity_id"] for p in floor0["placements"]}
        self.assertEqual(placement_ids, {"light.living_main"})
        room_bed = next(r for r in floor0["rooms"] if r["id"] == "room_bed")
        self.assertEqual(room_bed["name"], "")
        self.assertIsNone(room_bed["area_id"])
        self.assertEqual(room_bed["panel"], [])
        self.assertNotIn("cleaning", room_bed)
        # Ensure cross-area entity in living room's panel was scrubbed too
        room_living = next(r for r in floor0["rooms"] if r["id"] == "room_living")
        self.assertEqual(room_living["panel"], ["light.living_main"])

        # Ensure unassigned area works properly
        await self._ws(
            {
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": "hall_user",
                "display_name": "Hall",
                "password": "password1",
                "kiosk_pin": "335577",
                "permissions": {"all_rooms": False, "allowed_area_ids": [UNASSIGNED_AREA_ID]},
            },
            user=self.admin_user,
        )
        tok_hall = (
            await self._ws(
                {"type": f"{DOMAIN}/kiosk3d/pin_login", "pin": "335577"},
                user=self.admin_user,
            )
        )["result"]["family_token"]
        hall_bld = await self._ws(
            {"type": f"{DOMAIN}/kiosk3d/building", "family_token": tok_hall},
            user=self.admin_user,
        )
        self.assertEqual(hall_bld["result"]["allowed_room_ids"], ["room_hall"])
        self.assertEqual(hall_bld["result"]["allowed_entity_ids"], ["light.hall"])

        # Zero-room user gets has_access=False and building=None
        await self._ws(
            {
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": "nobody",
                "display_name": "Nobody",
                "password": "password1",
                "kiosk_pin": "446688",
                "permissions": {"all_rooms": False, "allowed_area_ids": ["area_nonexistent"]},
            },
            user=self.admin_user,
        )
        tok_zero = (
            await self._ws(
                {"type": f"{DOMAIN}/kiosk3d/pin_login", "pin": "446688"},
                user=self.admin_user,
            )
        )["result"]["family_token"]
        zero_bld = await self._ws(
            {"type": f"{DOMAIN}/kiosk3d/building", "family_token": tok_zero},
            user=self.admin_user,
        )
        self.assertTrue(zero_bld["success"])
        self.assertFalse(zero_bld["result"]["has_access"])
        self.assertIsNone(zero_bld["result"]["building"])
        self.assertEqual(zero_bld["result"]["allowed_room_ids"], [])

    async def test_service_call_enforcement_and_standby_lock(self) -> None:
        # Standby view_only_house blocks control
        denied_standby = await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/call_service",
                "domain": "light",
                "service": "turn_on",
                "service_data": {"entity_id": "light.living_main"},
            },
            user=self.admin_user,
        )
        self.assertFalse(denied_standby["success"])
        self.assertEqual(denied_standby["error"]["code"], "forbidden")

        # Create scoped user for living room only
        await self._ws(
            {
                "type": f"{DOMAIN}/auth/accounts/create",
                "username": "member_l",
                "display_name": "Living Member",
                "password": "password1",
                "kiosk_pin": "556677",
                "permissions": {"all_rooms": False, "allowed_area_ids": ["area_living"]},
            },
            user=self.admin_user,
        )
        token = (
            await self._ws(
                {"type": f"{DOMAIN}/kiosk3d/pin_login", "pin": "556677"},
                user=self.admin_user,
            )
        )["result"]["family_token"]

        # Allowed entity succeeds
        ok_call = await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/call_service",
                "domain": "light",
                "service": "turn_on",
                "service_data": {"entity_id": "light.living_main", "brightness_pct": 80},
                "family_token": token,
            },
            user=self.admin_user,
        )
        self.assertTrue(ok_call["success"], ok_call)

        # Out-of-room entity forbidden
        bad_entity = await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/call_service",
                "domain": "light",
                "service": "turn_off",
                "service_data": {"entity_id": "light.bedroom_secret"},
                "family_token": token,
            },
            user=self.admin_user,
        )
        self.assertFalse(bad_entity["success"])
        self.assertEqual(bad_entity["error"]["code"], "forbidden")

        # Dangerous service forbidden
        bad_svc = await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/call_service",
                "domain": "homeassistant",
                "service": "restart",
                "service_data": {"entity_id": "light.living_main"},
                "family_token": token,
            },
            user=self.admin_user,
        )
        self.assertFalse(bad_svc["success"])
        self.assertEqual(bad_svc["error"]["code"], "forbidden")

        # neonplan3d domain forbidden even for admin
        bad_np = await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/call_service",
                "domain": "neonplan3d",
                "service": "reload_screens",
                "service_data": {"entity_id": "light.living_main"},
                "mode": "admin",
            },
            user=self.admin_user,
        )
        self.assertFalse(bad_np["success"])
        self.assertEqual(bad_np["error"]["code"], "forbidden")

        # standby_rooms allows controlling configured area without token
        await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/config_set",
                "standby_mode": KIOSK_STANDBY_ROOMS,
                "standby_area_ids": ["area_living"],
            },
            user=self.admin_user,
        )
        ok_sb = await self._ws(
            {
                "type": f"{DOMAIN}/kiosk3d/call_service",
                "domain": "light",
                "service": "turn_off",
                "service_data": {"entity_id": "light.living_main"},
            },
            user=self.admin_user,
        )
        self.assertTrue(ok_sb["success"], ok_sb)

    async def test_neonplan3d_missing_and_dispatcher_relay(self) -> None:
        events: list[tuple[str, dict[str, Any]]] = []
        self.hass.bus.async_listen(EVENT_KIOSK3D_UPDATED, lambda ev: events.append((ev.event_type, ev.data)))

        async_dispatcher_send(self.hass, NEONPLAN3D_SIGNAL_BUILDING_UPDATED, 12, "main")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][1]["action"], "building_updated")
        self.assertEqual(events[0][1]["revision"], 12)
        self.assertEqual(events[0][1]["plan_id"], "main")

        # Missing neonplan3d returns clean error
        self.hass.data.pop("neonplan3d", None)
        res = await self._ws(
            {"type": f"{DOMAIN}/kiosk3d/building"},
            user=self.admin_user,
        )
        self.assertFalse(res["success"])
        self.assertEqual(res["error"]["code"], "neonplan3d_not_installed")


if __name__ == "__main__":
    unittest.main()
