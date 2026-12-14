"""Unit tests for Sora Home virtual IR/RF remotes lifecycle and entity platforms."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import unittest
from typing import Any

TESTS_ROOT = Path(__file__).resolve().parent
COMPONENT_ROOT = Path(__file__).resolve().parents[1]
for _path in (TESTS_ROOT, COMPONENT_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from ha_test_harness import dispatch_ws  # noqa: E402

from homeassistant.components.climate import HVACMode  # noqa: E402
from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import device_registry as dr  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

from custom_components.hina_companion import (  # noqa: E402
    async_remove_config_entry_device,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.hina_companion.const import DOMAIN  # noqa: E402


class TestHinaCompanionRemotes(unittest.IsolatedAsyncioTestCase):
    """Test suite for sora_home/remotes creation, persistence, entity platforms, and deletion."""

    async def asyncSetUp(self) -> None:
        self.hass = HomeAssistant(
            location_name="Nha Sora",
            instance_id="ha-instance-remotes-001",
        )
        self.entry = ConfigEntry(domain=DOMAIN, title="Hina Companion", data={})
        self.hass._entries.append(self.entry)
        self._msg_id = 0

        # Seed parent IR/RF Hub device in Device Registry
        dev_reg = dr.async_get(self.hass)
        self.parent_hub = dev_reg.async_get_or_create(
            config_entry_id="broadlink_entry",
            identifiers={("broadlink", "aa:bb:cc:dd:ee:ff")},
            name="Broadlink RM4 Pro",
            manufacturer="Broadlink",
            model="RM4 pro",
        )
        self.hass.states.async_set("remote.rm4_pro", "off")
        self.assertTrue(await async_setup_entry(self.hass, self.entry))

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def test_create_climate_remote_links_hub_room_and_dispatches_commands(self) -> None:
        """Creating a climate remote creates HA device + climate entity with via_device & area_id."""
        create_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/remotes/create",
                "name": "Daikin Phòng khách",
                "category": "climate",
                "signal_type": "ir",
                "source": "catalog",
                "blaster_device_id": self.parent_hub.id,
                "blaster_remote_entity_id": "remote.rm4_pro",
                "blaster_integration": "broadlink",
                "area_id": "living_room",
                "brand_id": "daikin",
                "brand": "Daikin",
                "profile_id": "daikin_arc480",
                "climate": {
                    "min_temp": 18,
                    "max_temp": 30,
                    "precision": 1,
                    "operation_modes": ["cool", "heat", "dry"],
                    "fan_modes": ["auto", "high"],
                    "swing_modes": ["off", "vertical"],
                },
                "commands": {
                    "off": {"command": "b64:off_pkt"},
                    "cool.auto.24": {"command": "b64:cool_auto_24"},
                    "cool.high.22": {"command": "b64:cool_high_22"},
                },
            },
        )
        self.assertTrue(create_resp["success"])
        result = create_resp["result"]
        self.assertTrue(result["remote_id"].startswith("ir_climate_"))
        self.assertIsNotNone(result["ha_device_id"])
        self.assertEqual(result["area_id"], "living_room")
        self.assertEqual(len(result["entity_ids"]), 1)
        climate_eid = result["entity_ids"][0]
        self.assertTrue(climate_eid.startswith("climate."))

        dev_reg = dr.async_get(self.hass)
        created_dev = dev_reg.async_get(result["ha_device_id"])
        self.assertIsNotNone(created_dev)
        self.assertEqual(created_dev.via_device_id, self.parent_hub.id)
        self.assertEqual(created_dev.area_id, "living_room")
        self.assertIn("IR", created_dev.model)

        entity = self.hass._entities[climate_eid]
        await entity.async_set_hvac_mode(HVACMode.COOL)
        await entity.async_set_fan_mode("high")
        await entity.async_set_temperature(temperature=22)

        last_call = self.hass.services.calls[-1]
        self.assertEqual(last_call[0], "remote")
        self.assertEqual(last_call[1], "send_command")
        self.assertEqual(
            last_call[2],
            {"entity_id": "remote.rm4_pro", "command": "b64:cool_high_22"},
        )

    async def test_create_rf_cover_with_learned_device_commands_and_reload(self) -> None:
        """RF curtain creates cover entity, sends {device, command}, and persists across reload."""
        create_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/remotes/create",
                "name": "Rèm Cửa Sổ",
                "category": "cover",
                "signal_type": "rf",
                "source": "custom_learn",
                "blaster_device_id": self.parent_hub.id,
                "blaster_remote_entity_id": "remote.rm4_pro",
                "blaster_integration": "broadlink",
                "area_id": "bedroom",
                "buttons": [
                    {"id": "open", "label": "Mở", "icon_key": "open"},
                    {"id": "stop", "label": "Dừng", "icon_key": "stop"},
                    {"id": "close", "label": "Đóng", "icon_key": "close"},
                ],
                "commands": {
                    "open": {"device": "sora_s1", "command": "open"},
                    "stop": {"device": "sora_s1", "command": "stop"},
                    "close": {"device": "sora_s1", "command": "close"},
                },
            },
        )
        self.assertTrue(create_resp["success"])
        result = create_resp["result"]
        self.assertEqual(len(result["entity_ids"]), 1)
        cover_eid = result["entity_ids"][0]
        self.assertTrue(cover_eid.startswith("cover."))

        dev_reg = dr.async_get(self.hass)
        created_dev = dev_reg.async_get(result["ha_device_id"])
        self.assertIn("RF", created_dev.model)

        cover_ent = self.hass._entities[cover_eid]
        await cover_ent.async_open_cover()
        self.assertFalse(cover_ent.is_closed)
        self.assertEqual(
            self.hass.services.calls[-1][2],
            {"entity_id": "remote.rm4_pro", "command": "open", "device": "sora_s1"},
        )

        # Simulate HA reload -> stored cover entity re-created automatically
        self.assertTrue(await async_unload_entry(self.hass, self.entry))
        self.hass._entities.clear()
        self.assertTrue(await async_setup_entry(self.hass, self.entry))
        await asyncio.sleep(0)

        self.assertIn(cover_eid, self.hass._entities)
        list_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/remotes/list"},
        )
        self.assertTrue(list_resp["success"])
        self.assertEqual(len(list_resp["result"]["remotes"]), 1)
        self.assertEqual(list_resp["result"]["remotes"][0]["remote_id"], result["remote_id"])

    async def test_fan_with_extra_custom_button_and_delete_cleanup(self) -> None:
        """Fan with custom button spawns fan + button entities, and delete cleans everything."""
        create_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/remotes/create",
                "name": "Quạt Senko",
                "category": "fan",
                "signal_type": "ir",
                "source": "custom_learn",
                "blaster_device_id": self.parent_hub.id,
                "blaster_remote_entity_id": "remote.rm4_pro",
                "buttons": [
                    {"id": "power", "label": "Nguồn", "icon_key": "power"},
                    {"id": "low", "label": "Nhẹ", "icon_key": "fan"},
                    {"id": "ion_mode", "label": "Ion âm", "icon_key": "toggle"},
                ],
                "commands": {
                    "power": {"command": "b64:fan_pwr"},
                    "low": {"command": "b64:fan_low"},
                    "ion_mode": {"command": "b64:fan_ion"},
                },
            },
        )
        self.assertTrue(create_resp["success"])
        result = create_resp["result"]
        eids = result["entity_ids"]
        self.assertEqual(len(eids), 2)
        fan_eid = next(e for e in eids if e.startswith("fan."))
        btn_eid = next(e for e in eids if e.startswith("button."))

        await self.hass._entities[fan_eid].async_set_percentage(50)
        self.assertEqual(
            self.hass.services.calls[-1][2],
            {"entity_id": "remote.rm4_pro", "command": "b64:fan_low"},
        )
        await self.hass._entities[btn_eid].async_press()
        self.assertEqual(
            self.hass.services.calls[-1][2],
            {"entity_id": "remote.rm4_pro", "command": "b64:fan_ion"},
        )

        # Delete via WS
        del_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/remotes/delete",
                "remote_id": result["remote_id"],
            },
        )
        self.assertTrue(del_resp["success"])
        self.assertTrue(del_resp["result"]["deleted"])
        await asyncio.sleep(0)

        self.assertIsNone(dr.async_get(self.hass).async_get(result["ha_device_id"]))
        self.assertEqual(
            er.async_entries_for_device(er.async_get(self.hass), result["ha_device_id"]),
            [],
        )

    async def test_remove_device_from_ha_ui_deletes_stored_remote(self) -> None:
        """Deleting the HA device entry removes the remote from persistent storage."""
        create_resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/remotes/create",
                "name": "Cổng RF",
                "category": "other",
                "signal_type": "rf",
                "blaster_remote_entity_id": "remote.rm4_pro",
                "buttons": [{"id": "toggle", "label": "Đóng/Mở"}],
                "commands": {"toggle": {"command": "rf_gate_toggle"}},
            },
        )
        self.assertTrue(create_resp["success"])
        ha_dev = dr.async_get(self.hass).async_get(create_resp["result"]["ha_device_id"])
        self.assertIsNotNone(ha_dev)

        removed = await async_remove_config_entry_device(self.hass, self.entry, ha_dev)
        self.assertTrue(removed)

        list_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/remotes/list"},
        )
        self.assertEqual(list_resp["result"]["remotes"], [])


if __name__ == "__main__":
    unittest.main()
