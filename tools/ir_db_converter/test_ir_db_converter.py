import base64
import gzip
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ir_db_converter as conv


def _build_broadlink_ir_packet(timings_us: list[int], trailer_word: bool = False) -> bytes:
    """Build a synthetic Broadlink 0x26 IR packet from microsecond timings."""
    body = bytearray()
    for us in timings_us:
        ticks = max(1, round(us * 8192 / 269000))
        if ticks <= 0xFF:
            body.append(ticks)
        else:
            body.append(0x00)
            body.append((ticks >> 8) & 0xFF)
            body.append(ticks & 0xFF)
    if trailer_word:
        body.extend(b"\x00\x0d\x05")
    else:
        body.extend(b"\x0d\x05")
    header = bytes([0x26, 0x00]) + struct.pack("<H", len(body))
    return header + bytes(body)


class TuyaFastLzCodecTests(unittest.TestCase):
    def test_round_trip_levels_and_long_patterns(self) -> None:
        # Build a realistic repeating NEC/AC-like sequence long enough to trigger:
        # - short distance matches (len 3..8)
        # - extended matches (len >= 9 -> tag == 7)
        # - > 256 byte lookback distance
        unit = [9000, 4500] + [562, 1687, 562, 562] * 30 + [562, 20000]
        timings = unit * 4

        for level in (0, 1, 2):
            raw_bytes = b"".join(struct.pack("<H", t) for t in timings)
            compressed = conv.compress_tuya_fastlz(raw_bytes, level=level)
            decompressed = conv.decompress_tuya_fastlz(compressed)
            self.assertEqual(decompressed, raw_bytes, f"Mismatch at level={level}")

            encoded = conv.encode_tuya_ir(timings, level=level, with_prefix=True)
            self.assertTrue(encoded.startswith("b64:"))
            decoded = conv.decode_tuya_ir(encoded)
            self.assertEqual(decoded, timings)

        # Level 2 should compress repeating AC frames significantly smaller than level 0
        c0 = conv.compress_tuya_fastlz(b"".join(struct.pack("<H", t) for t in timings), level=0)
        c2 = conv.compress_tuya_fastlz(b"".join(struct.pack("<H", t) for t in timings), level=2)
        self.assertLess(len(c2), len(c0))

    def test_large_distance_near_window_limit(self) -> None:
        # Create > 300 distinct 16-bit timings (~600 bytes) then repeat a 20-byte block
        prefix = [400 + i * 7 for i in range(300)]
        repeated = prefix[:20]
        timings = prefix + repeated
        encoded = conv.encode_tuya_ir(timings, level=2, with_prefix=False)
        decoded = conv.decode_tuya_ir(encoded)
        self.assertEqual(decoded, timings)

    def test_clamping_and_empty_rejection(self) -> None:
        with self.assertRaises(ValueError):
            conv.encode_tuya_ir([])
        encoded = conv.encode_tuya_ir([0, -50, 99999])
        self.assertEqual(conv.decode_tuya_ir(encoded), [1, 1, 65535])


class InputDecodersTests(unittest.TestCase):
    def test_broadlink_b64_and_hex_decoding(self) -> None:
        timings = [9000, 4500, 560, 560, 560, 1690, 560, 35000]
        for trailer_word in (False, True):
            pkt = _build_broadlink_ir_packet(timings, trailer_word=trailer_word)
            b64 = base64.b64encode(pkt).decode("ascii")
            decoded_b64 = conv.decode_broadlink_b64(b64)
            decoded_hex = conv.decode_broadlink_hex(pkt.hex())
            self.assertEqual(len(decoded_b64), len(timings))
            self.assertEqual(decoded_b64, decoded_hex)
            for got, expected in zip(decoded_b64, timings):
                self.assertAlmostEqual(got, expected, delta=40)

    def test_broadlink_rejects_rf_packet(self) -> None:
        rf_pkt = bytes([0xB2, 0x00, 0x04, 0x00, 0x10, 0x20, 0x0D, 0x05])
        with self.assertRaises(ValueError):
            conv.decode_broadlink_bytes(rf_pkt)

    def test_pronto_hex_decoding(self) -> None:
        # 38kHz (~006D -> unit ~26.3us), 2 pairs: [9000, 4500, 560, 560]
        pronto = "0000 006D 0002 0000 0156 00AB 0015 0015"
        timings = conv.decode_pronto_hex(pronto)
        self.assertEqual(len(timings), 4)
        self.assertAlmostEqual(timings[0], 9000, delta=60)
        self.assertAlmostEqual(timings[1], 4500, delta=60)
        self.assertAlmostEqual(timings[2], 560, delta=30)

    def test_raw_timings_parsing(self) -> None:
        self.assertEqual(conv.decode_raw_timings("raw: +9000 -4500 562 -562"), [9000, 4500, 562, 562])
        self.assertEqual(conv.decode_raw_timings([9000, 4500, 562]), [9000, 4500, 562])


class FlipperProtocolTests(unittest.TestCase):
    def test_nec_and_necext(self) -> None:
        nec = conv.encode_flipper_parsed_to_timings("NEC", "04 00 00 00", "08 00 00 00")
        # Leader (2) + 32 bits (64) + trailing mark (1) = 67 pulses
        self.assertEqual(len(nec), 67)
        self.assertEqual(nec[:2], [9000, 4500])
        self.assertEqual(nec[-1], 562)

        necext = conv.encode_flipper_parsed_to_timings("NECext", "04 FB 00 00", "08 F7 00 00")
        self.assertEqual(necext, nec)

    def test_samsung32_and_sirc(self) -> None:
        sam = conv.encode_flipper_parsed_to_timings("Samsung32", "07 00 00 00", "02 00 00 00")
        self.assertEqual(len(sam), 67)
        self.assertEqual(sam[:2], [4500, 4500])

        sirc12 = conv.encode_flipper_parsed_to_timings("SIRC", "01 00 00 00", "15 00 00 00")
        self.assertEqual(len(sirc12), 2 + 12 * 2)
        self.assertEqual(sirc12[:2], [2400, 600])

    def test_rc5_and_rc6(self) -> None:
        rc5 = conv.encode_flipper_parsed_to_timings("RC5", "00 00 00 00", "0C 00 00 00")
        self.assertTrue(len(rc5) >= 10)
        self.assertTrue(all(t in (889, 1778) for t in rc5))

        rc6 = conv.encode_flipper_parsed_to_timings("RC6", "00 00 00 00", "0C 00 00 00")
        self.assertEqual(rc6[0], 2666)
        self.assertEqual(rc6[1], 889)


class EndToEndPipelineTests(unittest.TestCase):
    def test_smartir_and_flipper_conversion_to_result_dir(self) -> None:
        nec_pkt = _build_broadlink_ir_packet([9000, 4500] + [562, 562, 562, 1687] * 8 + [562])
        nec_b64 = base64.b64encode(nec_pkt).decode("ascii")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            smartir_dir = root / "smartir"
            (smartir_dir / "codes" / "climate").mkdir(parents=True)
            (smartir_dir / "codes" / "media_player").mkdir(parents=True)
            (smartir_dir / "codes" / "fan").mkdir(parents=True)

            (smartir_dir / "codes" / "climate" / "1100.json").write_text(
                json.dumps(
                    {
                        "manufacturer": "Daikin",
                        "supportedModels": ["ARC480A1"],
                        "supportedController": "Broadlink",
                        "minTemperature": 16,
                        "maxTemperature": 30,
                        "precision": 1.0,
                        "operationModes": ["cool", "dry"],
                        "fanModes": ["auto", "low"],
                        "commands": {
                            "off": nec_b64,
                            "cool": {"auto": {"24": nec_b64}},
                        },
                    }
                ),
                encoding="utf-8",
            )

            (smartir_dir / "codes" / "media_player" / "2000.json").write_text(
                json.dumps(
                    {
                        "manufacturer": "LG",
                        "supportedModels": ["OLED-C2"],
                        "supportedController": "Broadlink",
                        "commands": {
                            "power": nec_b64,
                            "volumeUp": nec_b64,
                        },
                    }
                ),
                encoding="utf-8",
            )

            # Brand outside VN preset to test filtering
            (smartir_dir / "codes" / "fan" / "3000.json").write_text(
                json.dumps(
                    {
                        "manufacturer": "ObscureBrandXYZ",
                        "supportedModels": ["Fan-1"],
                        "supportedController": "Broadlink",
                        "commands": {"off": nec_b64},
                    }
                ),
                encoding="utf-8",
            )

            flipper_dir = root / "flipper_irdb"
            (flipper_dir / "TVs" / "Sony").mkdir(parents=True)
            (flipper_dir / "TVs" / "Sony" / "Bravia_X90.ir").write_text(
                "\n".join(
                    [
                        "Filetype: IR signals file",
                        "Version: 1",
                        "#",
                        "name: Power",
                        "type: parsed",
                        "protocol: SIRC",
                        "address: 01 00 00 00",
                        "command: 15 00 00 00",
                        "#",
                        "name: Vol+",
                        "type: raw",
                        "frequency: 38000",
                        "duty_cycle: 0.330000",
                        "data: 2400 600 1200 600 600 600",
                        "#",
                        "name: BadProto",
                        "type: parsed",
                        "protocol: UnsupportedProto",
                        "address: 00 00 00 00",
                        "command: 00 00 00 00",
                    ]
                ),
                encoding="utf-8",
            )

            result_dir = root / "result"

            rc = conv.main(
                [
                    "--smartir-dir",
                    str(smartir_dir),
                    "--flipper-dir",
                    str(flipper_dir),
                    "--out",
                    str(result_dir),
                    "--preset",
                    "vn",
                ]
            )
            self.assertEqual(rc, 0)

            index = json.loads((result_dir / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(index["encoding"], "tuya")
            self.assertEqual(index["commandPrefix"], "b64:")
            brand_ids = {b["brandId"] for b in index["brands"]}
            self.assertEqual(brand_ids, {"daikin", "lg", "sony"})

            daikin_pack = json.loads(gzip.decompress((result_dir / "brands" / "daikin.json.gz").read_bytes()))
            daikin_profile = daikin_pack["profiles"][0]
            self.assertEqual(daikin_profile["category"], "climate")
            self.assertIn("cool.auto.24", daikin_profile["commands"])
            self.assertTrue(daikin_profile["commands"]["cool.auto.24"].startswith("b64:"))
            # Ensure encoded Tuya IR round-trips cleanly back to timings
            decoded_timings = conv.decode_tuya_ir(daikin_profile["commands"]["off"])
            self.assertEqual(len(decoded_timings), 35)

            lg_pack = json.loads(gzip.decompress((result_dir / "brands" / "lg.json.gz").read_bytes()))
            self.assertIn("vol_up", lg_pack["profiles"][0]["commands"])

            sony_pack = json.loads(gzip.decompress((result_dir / "brands" / "sony.json.gz").read_bytes()))
            sony_cmds = sony_pack["profiles"][0]["commands"]
            self.assertIn("power", sony_cmds)
            self.assertIn("vol_up", sony_cmds)
            self.assertNotIn("badproto", sony_cmds)

            # Verify --brands, --categories, and --no-gzip flags
            plain_out = root / "plain_out"
            rc2 = conv.main(
                [
                    "--smartir-dir",
                    str(smartir_dir),
                    "--flipper-dir",
                    str(flipper_dir),
                    "--out",
                    str(plain_out),
                    "--brands",
                    "daikin,lg",
                    "--categories",
                    "climate",
                    "--no-gzip",
                ]
            )
            self.assertEqual(rc2, 0)
            plain_index = json.loads((plain_out / "index.json").read_text(encoding="utf-8"))
            self.assertFalse(plain_index["gzipped"])
            self.assertEqual([b["brandId"] for b in plain_index["brands"]], ["daikin"])
            self.assertTrue((plain_out / "brands" / "daikin.json").exists())

    def test_windows_reserved_brand_filenames(self) -> None:
        nec_pkt = _build_broadlink_ir_packet([9000, 4500, 562, 562, 562])
        nec_b64 = base64.b64encode(nec_pkt).decode("ascii")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            smartir_dir = root / "smartir"
            (smartir_dir / "codes" / "climate").mkdir(parents=True)
            for code, brand in (("1001", "AUX"), ("1002", "CON")):
                (smartir_dir / "codes" / "climate" / f"{code}.json").write_text(
                    json.dumps(
                        {
                            "manufacturer": brand,
                            "supportedModels": [f"{brand}-1"],
                            "supportedController": "Broadlink",
                            "commands": {"off": nec_b64},
                        }
                    ),
                    encoding="utf-8",
                )

            out_dir = root / "result"
            rc = conv.main(
                [
                    "--smartir-dir",
                    str(smartir_dir),
                    "--out",
                    str(out_dir),
                    "--preset",
                    "all",
                ]
            )
            self.assertEqual(rc, 0)
            index = json.loads((out_dir / "index.json").read_text(encoding="utf-8"))
            by_id = {b["brandId"]: b for b in index["brands"]}
            self.assertEqual(by_id["aux"]["file"], "brands/aux_brand.json.gz")
            self.assertEqual(by_id["con"]["file"], "brands/con_brand.json.gz")
            self.assertTrue((out_dir / "brands" / "aux_brand.json.gz").exists())
            self.assertTrue((out_dir / "brands" / "con_brand.json.gz").exists())
            self.assertTrue((out_dir / "fingerprints.json.gz").exists())


class FingerprintExtractionTests(unittest.TestCase):
    def test_extract_pulse_distance_with_jitter_and_tuya_trailing_gap(self) -> None:
        # 32-bit NEC-like pulse-distance frame
        clean = [9000, 4500]
        bits = "10100101110000110011110001011010"
        for b in bits:
            clean.extend([560, 1690 if b == "1" else 560])
        clean.extend([560, 35000])

        noisy = [
            max(100, int(round(x * 1.02 + (55 if idx % 2 == 0 else -45))))
            for idx, x in enumerate(clean)
        ] + [5000]

        fp_clean = conv.extract_ir_fingerprint(clean)
        fp_noisy = conv.extract_ir_fingerprint(noisy)
        self.assertIsNotNone(fp_clean)
        self.assertIsNotNone(fp_noisy)
        self.assertEqual(fp_clean[0], "D")
        self.assertEqual(fp_noisy[0], "D")
        self.assertEqual(fp_clean[4], fp_noisy[4])
        self.assertEqual(fp_clean[5], fp_noisy[5])

    def test_extract_pulse_width_and_biphase(self) -> None:
        sony = [2400, 600] + [1200, 600, 600, 600] * 6
        fp_w = conv.extract_ir_fingerprint(sony)
        self.assertIsNotNone(fp_w)
        self.assertEqual(fp_w[0], "W")

        rc5_like = [889, 889, 1778, 889, 889, 1778, 889, 889, 1778, 889, 889, 889]
        fp_b = conv.extract_ir_fingerprint(rc5_like)
        self.assertIsNotNone(fp_b)
        self.assertIn(fp_b[0], ("B", "D", "W"))

    def test_multiframe_ac_and_generate_fingerprints_cli(self) -> None:
        frame1 = [3500, 1750] + [450, 1300, 450, 450] * 16 + [450, 29000]
        frame2 = [3500, 1750] + [450, 450, 450, 1300] * 16 + [450, 35000]
        fp_multi = conv.extract_ir_fingerprint(frame1 + frame2)
        self.assertIsNotNone(fp_multi)
        self.assertEqual(fp_multi[3], 1)  # 1 inter-frame gap

        tuya_cmd = conv.encode_tuya_ir(frame1 + frame2)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            brands_dir = root / "brands"
            brands_dir.mkdir(parents=True)
            (brands_dir / "daikin.json.gz").write_bytes(
                gzip.compress(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "brandId": "daikin",
                            "brand": "Daikin",
                            "encoding": "tuya",
                            "profiles": [
                                {
                                    "id": "daikin_test_1",
                                    "brandId": "daikin",
                                    "brand": "Daikin",
                                    "category": "climate",
                                    "models": ["ARC480A1"],
                                    "commands": {"off": tuya_cmd},
                                }
                            ],
                        }
                    ).encode("utf-8")
                )
            )
            (root / "index.json").write_text(
                json.dumps(
                    {
                        "encoding": "tuya",
                        "brands": [{"brandId": "daikin", "file": "brands/daikin.json.gz"}],
                    }
                ),
                encoding="utf-8",
            )
            rc = conv.main(["--build-fingerprints", str(root)])
            self.assertEqual(rc, 0)
            fp_payload = json.loads(gzip.decompress((root / "fingerprints.json.gz").read_bytes()).decode("utf-8"))
            self.assertEqual(fp_payload["v"], 1)
            self.assertEqual(len(fp_payload["profiles"]), 1)
            self.assertEqual(fp_payload["profiles"][0]["p"], "daikin_test_1")


if __name__ == "__main__":
    unittest.main()
