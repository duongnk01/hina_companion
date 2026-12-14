"""Unit tests for Sora Home IR fingerprint decoding, learned code resolution, and Smart-Match WS."""

from __future__ import annotations

import base64
import gzip
import json
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from typing import Any

TESTS_ROOT = Path(__file__).resolve().parent
COMPONENT_ROOT = Path(__file__).resolve().parents[1]
TOOLS_ROOT = Path(__file__).resolve().parents[1] / "tools" / "ir_db_converter"
for _path in (TESTS_ROOT, COMPONENT_ROOT, TOOLS_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from ha_test_harness import dispatch_ws  # noqa: E402
import ir_db_converter as conv  # noqa: E402

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402

from custom_components.hina_companion import async_setup_entry  # noqa: E402
from custom_components.hina_companion.const import (  # noqa: E402
    DOMAIN,
    IR_DB_FINGERPRINTS_CACHE_FILENAME,
)
from custom_components.hina_companion.ir_db.fingerprint import (  # noqa: E402
    decode_any_ir_code,
    extract_ir_fingerprint,
)
from custom_components.hina_companion.ir_db.learned_reader import (  # noqa: E402
    resolve_learned_ir_codes_sync,
)


def _encode_tuya_uncompressed(timings_us: list[int], pad_5000: bool = True) -> str:
    seq = list(timings_us)
    if pad_5000 and len(seq) % 2 == 1:
        seq.append(5000)
    raw = b"".join(struct.pack("<H", max(1, min(65_535, t))) for t in seq)
    return "b64:" + base64.b64encode(raw).decode("ascii")


def _encode_broadlink_0x26(timings_us: list[int]) -> str:
    body = bytearray()
    for us in timings_us:
        ticks = max(1, round(us * 8192 / 269_000))
        if ticks < 256:
            body.append(ticks)
        else:
            body.append(0x00)
            body.append((ticks >> 8) & 0xFF)
            body.append(ticks & 0xFF)
    body.extend(b"\x0D\x05")
    pkt = bytes([0x26, 0x00]) + struct.pack("<H", len(body)) + bytes(body)
    return "b64:" + base64.b64encode(pkt).decode("ascii")


def _make_ac_frame(bits_a: str, bits_b: str) -> list[int]:
    frame1 = [3500, 1750]
    for b in bits_a:
        frame1.extend([450, 1300 if b == "1" else 450])
    frame1.extend([450, 29_000])
    frame2 = [3500, 1750]
    for b in bits_b:
        frame2.extend([450, 1300 if b == "1" else 450])
    frame2.extend([450, 35_000])
    return frame1 + frame2


class TestHinaCompanionIrMatch(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.config_dir = Path(self._temp_dir.name)
        self.ir_db_dir = self.config_dir / "hina_companion" / "ir_db"
        self.brands_dir = self.ir_db_dir / "brands"
        self.brands_dir.mkdir(parents=True, exist_ok=True)

        self.hass = HomeAssistant(
            location_name="Nha Sora",
            instance_id="ha-instance-ir-match-001",
            config_dir=self.config_dir,
        )
        self.entry = ConfigEntry(domain=DOMAIN, title="Hina Companion", data={})
        self.hass._entries.append(self.entry)
        self._msg_id = 0
        self.assertTrue(await async_setup_entry(self.hass, self.entry))

        # Two closely related AC profiles + a distinct brand profile
        self.daikin_off = _make_ac_frame("10110000110011001010101000110011", "11001100101001010000111111110000")
        self.daikin_cool24 = _make_ac_frame("10110000110011001010101000110011", "11001100101001010110011011000011")
        self.daikin_alt_off = _make_ac_frame("10110000110011001010101000110011", "11001100101001010000111100001111")
        self.daikin_alt_cool24 = _make_ac_frame("10110000110011001010101000110011", "11001100101001011111000010101010")
        self.samsung_power = (
            [4500, 4500]
            + [v for i in range(32) for v in (560, 1690 if i % 2 == 0 else 560)]
            + [560, 40_000]
        )

        daikin_payload = {
            "schemaVersion": 1,
            "brandId": "daikin",
            "brand": "Daikin",
            "encoding": "tuya",
            "profiles": [
                {
                    "id": "daikin_arc480",
                    "brandId": "daikin",
                    "brand": "Daikin",
                    "category": "climate",
                    "models": ["ARC480A1", "FTKQ25"],
                    "commands": {
                        "off": conv.encode_tuya_ir(self.daikin_off),
                        "cool.auto.24": conv.encode_tuya_ir(self.daikin_cool24),
                    },
                },
                {
                    "id": "daikin_arc433",
                    "brandId": "daikin",
                    "brand": "Daikin",
                    "category": "climate",
                    "models": ["ARC433A70"],
                    "commands": {
                        "off": conv.encode_tuya_ir(self.daikin_alt_off),
                        "cool.auto.24": conv.encode_tuya_ir(self.daikin_alt_cool24),
                    },
                },
            ],
        }
        samsung_payload = {
            "schemaVersion": 1,
            "brandId": "samsung",
            "brand": "Samsung",
            "encoding": "tuya",
            "profiles": [
                {
                    "id": "samsung_tv_bn59",
                    "brandId": "samsung",
                    "brand": "Samsung",
                    "category": "tv",
                    "models": ["BN59-01315A"],
                    "commands": {"power": conv.encode_tuya_ir(self.samsung_power)},
                }
            ],
        }
        (self.brands_dir / "daikin.json.gz").write_bytes(gzip.compress(json.dumps(daikin_payload).encode("utf-8")))
        (self.brands_dir / "samsung.json.gz").write_bytes(gzip.compress(json.dumps(samsung_payload).encode("utf-8")))
        (self.ir_db_dir / "index.json").write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "encoding": "tuya",
                    "brands": [
                        {
                            "brandId": "daikin",
                            "brand": "Daikin",
                            "file": "brands/daikin.json.gz",
                            "categories": ["climate"],
                            "profileCount": 2,
                        },
                        {
                            "brandId": "samsung",
                            "brand": "Samsung",
                            "file": "brands/samsung.json.gz",
                            "categories": ["tv"],
                            "profileCount": 1,
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )

    async def asyncTearDown(self) -> None:
        self._temp_dir.cleanup()

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def test_decode_formats_and_noise_tolerance(self) -> None:
        noisy = [
            max(100, int(round(x * 1.03 + (65 if i % 2 == 0 else -55))))
            for i, x in enumerate(self.daikin_cool24)
        ]

        tuya_uncomp = _encode_tuya_uncompressed(noisy, pad_5000=True)
        decoded_u = decode_any_ir_code(tuya_uncomp, integration="tuya_local")
        self.assertIsNotNone(decoded_u)
        self.assertEqual(decoded_u[1], "tuya_uncompressed")

        tuya_fastlz = conv.encode_tuya_ir(noisy)
        decoded_f = decode_any_ir_code(tuya_fastlz, integration="mqtt")
        self.assertIsNotNone(decoded_f)
        self.assertEqual(decoded_f[1], "tuya_fastlz")

        broadlink_pkt = _encode_broadlink_0x26(noisy)
        decoded_b = decode_any_ir_code(broadlink_pkt, integration="broadlink")
        self.assertIsNotNone(decoded_b)
        self.assertEqual(decoded_b[1], "broadlink_0x26")

        fp_ref = extract_ir_fingerprint(self.daikin_cool24)
        fp_u = extract_ir_fingerprint(decoded_u[0])
        self.assertIsNotNone(fp_ref)
        self.assertIsNotNone(fp_u)
        self.assertEqual(fp_ref.mode, fp_u.mode)
        self.assertEqual(fp_ref.nbits, fp_u.nbits)
        self.assertEqual(fp_ref.bit_int, fp_u.bit_int)

    async def test_tuya_local_storage_match_and_fallback_cache(self) -> None:
        # 1. Verify capabilities reports smart_match=True
        info_resp = await dispatch_ws(self.hass, {"id": self._next_id(), "type": "hina_companion/info"})
        self.assertTrue(info_resp["success"])
        self.assertTrue(info_resp["result"]["capabilities"]["ir_db"]["smart_match"])

        # 2. Write learned codes into .storage/tuya_local_remote_s11_codes
        storage_dir = self.config_dir / ".storage"
        storage_dir.mkdir(parents=True, exist_ok=True)
        noisy_off = [max(100, x + (-50 if i % 2 else 50)) for i, x in enumerate(self.daikin_off)]
        noisy_c24 = [max(100, x + (40 if i % 2 else -40)) for i, x in enumerate(self.daikin_cool24)]
        device_key = "sora_learn_s11_sess1"
        (storage_dir / "tuya_local_remote_s11_codes").write_text(
            json.dumps(
                {
                    "version": 1,
                    "key": "tuya_local_remote_s11_codes",
                    "data": {
                        device_key: {
                            "off": _encode_tuya_uncompressed(noisy_off),
                            "cool_24": _encode_tuya_uncompressed(noisy_c24),
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        # Notice fingerprints.json.gz was NOT created yet -> catalog should lazy-build .fingerprints_cache.json.gz
        resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/ir_db/match",
                "blaster_remote_entity_id": "remote.tuya_s11",
                "blaster_integration": "tuya_local",
                "device_key": device_key,
                "commands": ["off", "cool_24"],
                "category": "climate",
                "limit": 5,
            },
        )
        self.assertTrue(resp["success"])
        result = resp["result"]
        self.assertGreaterEqual(len(result["matches"]), 1)
        top = result["matches"][0]
        self.assertEqual(top["profile_id"], "daikin_arc480")
        self.assertEqual(top["brand_id"], "daikin")
        self.assertGreaterEqual(top["confidence"], 0.90)
        self.assertEqual(top["matched_commands"], 2)
        self.assertIn("tuya_local_remote_s11_codes", result["diagnostics"]["source"])
        self.assertTrue((self.ir_db_dir / IR_DB_FINGERPRINTS_CACHE_FILENAME).is_file())

    async def test_precomputed_fingerprints_and_z2m_sensor_fallback(self) -> None:
        conv.generate_fingerprints_from_result_dir(self.ir_db_dir)
        self.assertTrue((self.ir_db_dir / "fingerprints.json.gz").is_file())

        self.hass.states.async_set(
            "sensor.ufo_r11_learned_ir_code",
            conv.encode_tuya_ir(self.samsung_power),
            {},
        )
        resp = await dispatch_ws(
            self.hass,
            {
                "id": self._next_id(),
                "type": "hina_companion/ir_db/match",
                "blaster_remote_entity_id": "remote.ufo_r11",
                "blaster_integration": "mqtt",
                "device_key": "sora_learn_z2m_1",
                "commands": ["power"],
                "category": "tv",
                "limit": 3,
            },
        )
        self.assertTrue(resp["success"])
        matches = resp["result"]["matches"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["profile_id"], "samsung_tv_bn59")
        self.assertIn("z2m_sensor:sensor.ufo_r11_learned_ir_code", resp["result"]["diagnostics"]["source"])

    async def test_broadlink_storage_resolution(self) -> None:
        storage_dir = self.config_dir / ".storage"
        storage_dir.mkdir(parents=True, exist_ok=True)
        device_key = "sora_learn_rm4_01"
        raw_b64 = _encode_broadlink_0x26(self.samsung_power)[4:]
        (storage_dir / "broadlink_remote_c8f742_codes").write_text(
            json.dumps({"data": {device_key: {"power": raw_b64}}}),
            encoding="utf-8",
        )
        pairs, source = resolve_learned_ir_codes_sync(
            self.config_dir,
            device_key=device_key,
            command_names=["power"],
            integration="broadlink",
        )
        self.assertEqual(source, "ha_storage:broadlink_remote_c8f742_codes")
        self.assertEqual(len(pairs), 1)
        decoded = decode_any_ir_code(pairs[0][1], integration="broadlink")
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded[1], "broadlink_0x26")


if __name__ == "__main__":
    unittest.main()
