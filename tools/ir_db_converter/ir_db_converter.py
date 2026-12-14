#!/usr/bin/env python3
"""
IR Database Converter CLI.

Fetches and converts open-source IR remote databases (SmartIR & Flipper-IRDB)
as well as individual Broadlink / Pronto / Raw / Tuya IR codes into compact
JSON/GZIP packs under `tools/ir_db_converter/result/` for bundling in a
Home Assistant HACS Custom Component.

Zero external dependencies: uses Python 3.10+ standard library only.
"""

from __future__ import annotations

import argparse
import base64
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import gzip
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from typing import Any
import urllib.request
import zipfile


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_SOURCES_DIR = SCRIPT_DIR / "sources"
DEFAULT_OUT_DIR = SCRIPT_DIR / "result"

SMARTIR_REPO_URL = "https://github.com/smartHomeHub/SmartIR.git"
SMARTIR_ZIP_URL = "https://github.com/smartHomeHub/SmartIR/archive/refs/heads/master.zip"
FLIPPER_REPO_URL = "https://github.com/Lucaslhm/Flipper-IRDB.git"
FLIPPER_ZIP_URL = "https://github.com/Lucaslhm/Flipper-IRDB/archive/refs/heads/main.zip"

VN_PRESET_BRANDS: set[str] = {
    "daikin",
    "panasonic",
    "mitsubishi",
    "mitsubishi_electric",
    "mitsubishi_heavy",
    "lg",
    "samsung",
    "sony",
    "casper",
    "gree",
    "midea",
    "sharp",
    "toshiba",
    "funiki",
    "nagakawa",
    "aqua",
    "sanyo",
    "tcl",
    "xiaomi",
    "hisense",
    "carrier",
    "hitachi",
    "electrolux",
    "fujitsu",
    "reetech",
    "sumikura",
    "senko",
    "asia",
    "hatari",
    "dyson",
    "philips",
    "jbl",
    "bose",
    "viettel",
    "fpt",
    "haier",
    "beko",
    "comfee",
    "aux",
    "chigo",
    "kdk",
    "nikko",
    "kangaroo",
    "sunhouse",
    "karofi",
    "sanaky",
    "yamaha",
    "denon",
    "onkyo",
    "harmankardon",
    "harman_kardon",
    "epson",
    "benq",
    "optoma",
    "asanzo",
    "coocaa",
    "skyworth",
    "vsmart",
    "vnpt",
    "arirang",
}

BRAND_ALIASES: dict[str, tuple[str, str]] = {
    "lg": ("lg", "LG"),
    "tcl": ("tcl", "TCL"),
    "jbl": ("jbl", "JBL"),
    "fpt": ("fpt", "FPT"),
    "kdk": ("kdk", "KDK"),
    "aux": ("aux", "AUX"),
    "vnpt": ("vnpt", "VNPT"),
    "daikin": ("daikin", "Daikin"),
    "panasonic": ("panasonic", "Panasonic"),
    "samsung": ("samsung", "Samsung"),
    "sony": ("sony", "Sony"),
    "casper": ("casper", "Casper"),
    "gree": ("gree", "Gree"),
    "midea": ("midea", "Midea"),
    "sharp": ("sharp", "Sharp"),
    "toshiba": ("toshiba", "Toshiba"),
    "mitsubishi": ("mitsubishi", "Mitsubishi"),
    "mitsubishi_electric": ("mitsubishi_electric", "Mitsubishi Electric"),
    "mitsubishi_heavy": ("mitsubishi_heavy", "Mitsubishi Heavy"),
    "funiki": ("funiki", "Funiki"),
    "nagakawa": ("nagakawa", "Nagakawa"),
    "aqua": ("aqua", "Aqua"),
    "sanyo": ("sanyo", "Sanyo"),
    "xiaomi": ("xiaomi", "Xiaomi"),
    "hisense": ("hisense", "Hisense"),
    "carrier": ("carrier", "Carrier"),
    "hitachi": ("hitachi", "Hitachi"),
    "electrolux": ("electrolux", "Electrolux"),
    "fujitsu": ("fujitsu", "Fujitsu"),
    "reetech": ("reetech", "Reetech"),
    "sumikura": ("sumikura", "Sumikura"),
    "senko": ("senko", "Senko"),
    "asia": ("asia", "Asia"),
    "hatari": ("hatari", "Hatari"),
    "dyson": ("dyson", "Dyson"),
    "philips": ("philips", "Philips"),
    "bose": ("bose", "Bose"),
    "viettel": ("viettel", "Viettel"),
    "haier": ("haier", "Haier"),
    "beko": ("beko", "Beko"),
    "comfee": ("comfee", "Comfee"),
    "chigo": ("chigo", "Chigo"),
    "harman_kardon": ("harman_kardon", "Harman Kardon"),
    "harmankardon": ("harman_kardon", "Harman Kardon"),
}

BUTTON_KEY_ALIASES: dict[str, str] = {
    "power_on": "power_on",
    "power_off": "power_off",
    "poweron": "power_on",
    "poweroff": "power_off",
    "pwr": "power",
    "on_off": "power",
    "volume_up": "vol_up",
    "volumeup": "vol_up",
    "vol+": "vol_up",
    "volume_down": "vol_down",
    "volumedown": "vol_down",
    "vol-": "vol_down",
    "channel_up": "ch_up",
    "channelup": "ch_up",
    "ch+": "ch_up",
    "next_channel": "ch_up",
    "channel_down": "ch_down",
    "channeldown": "ch_down",
    "ch-": "ch_down",
    "previous_channel": "ch_down",
    "prev_channel": "ch_down",
    "mute": "mute",
    "unmute": "mute",
    "source": "input",
    "input_source": "input",
    "av": "input",
    "hdmi": "input",
    "navigate_up": "up",
    "navigate_down": "down",
    "navigate_left": "left",
    "navigate_right": "right",
    "dpad_up": "up",
    "dpad_down": "down",
    "dpad_left": "left",
    "dpad_right": "right",
    "select": "ok",
    "enter": "ok",
    "confirm": "ok",
    "return": "back",
    "exit": "exit",
    "home": "home",
    "menu": "menu",
    "play_pause": "play_pause",
    "play": "play",
    "pause": "pause",
    "stop": "stop",
    "next": "next",
    "next_track": "next",
    "previous": "prev",
    "previous_track": "prev",
    "fast_forward": "ff",
    "rewind": "rew",
    "oscillate": "swing",
    "oscillation": "swing",
    "increase_speed": "speed_up",
    "decrease_speed": "speed_down",
    "fan_speed_up": "speed_up",
    "fan_speed_down": "speed_down",
    "timer": "timer",
    "mode": "mode",
    "light": "light",
    "brightness_up": "bright_up",
    "brightness_down": "bright_down",
}


# ---------------------------------------------------------------------------
# Tuya IR FastLZ-variant Codec
# ---------------------------------------------------------------------------

TUYA_WINDOW_SIZE = 8192
TUYA_MIN_MATCH = 3
TUYA_MAX_MATCH = 264  # 2 + 7 + 255


def _emit_literal_blocks(out: bytearray, data: bytes | bytearray) -> None:
    for i in range(0, len(data), 32):
        chunk = data[i : i + 32]
        out.append(len(chunk) - 1)
        out.extend(chunk)


def _emit_distance_block(out: bytearray, length: int, distance: int) -> None:
    if not (1 <= distance <= TUYA_WINDOW_SIZE):
        raise ValueError(f"Distance out of range: {distance}")
    if not (TUYA_MIN_MATCH <= length <= TUYA_MAX_MATCH):
        raise ValueError(f"Match length out of range: {length}")
    dist_m1 = distance - 1
    len_m2 = length - 2
    if len_m2 < 7:
        out.append((len_m2 << 5) | (dist_m1 >> 8))
        out.append(dist_m1 & 0xFF)
    else:
        out.append((7 << 5) | (dist_m1 >> 8))
        out.append(len_m2 - 7)
        out.append(dist_m1 & 0xFF)


def compress_tuya_fastlz(data: bytes, level: int = 2) -> bytes:
    """
    Compress raw little-endian uint16 pulse timings using Tuya's FastLZ Level-1 variant.
    """
    n = len(data)
    if n == 0:
        return b""

    out = bytearray()
    if level <= 0 or n < TUYA_MIN_MATCH:
        _emit_literal_blocks(out, data)
        return bytes(out)

    max_candidates = 16 if level == 1 else 64
    positions: dict[bytes, deque[int]] = defaultdict(lambda: deque(maxlen=max_candidates))
    literals = bytearray()
    pos = 0

    while pos < n:
        best_len = 0
        best_dist = 0

        if pos + TUYA_MIN_MATCH <= n:
            trigram = data[pos : pos + 3]
            candidates = positions.get(trigram)
            if candidates:
                max_possible = min(TUYA_MAX_MATCH, n - pos)
                for cand in reversed(candidates):
                    dist = pos - cand
                    if dist > TUYA_WINDOW_SIZE or dist <= 0:
                        continue
                    if data[cand + best_len : cand + best_len + 1] != data[pos + best_len : pos + best_len + 1]:
                        if best_len >= TUYA_MIN_MATCH:
                            continue
                    match_len = 3
                    while (
                        match_len < max_possible
                        and data[cand + match_len] == data[pos + match_len]
                    ):
                        match_len += 1
                    if match_len > best_len:
                        best_len = match_len
                        best_dist = dist
                        if best_len == max_possible:
                            break

        if best_len >= TUYA_MIN_MATCH:
            if literals:
                _emit_literal_blocks(out, literals)
                literals.clear()
            _emit_distance_block(out, best_len, best_dist)
            end_pos = pos + best_len
            limit = min(end_pos, n - 2)
            for idx in range(pos, limit):
                positions[data[idx : idx + 3]].append(idx)
            pos = end_pos
        else:
            if pos + 3 <= n:
                positions[data[pos : pos + 3]].append(pos)
            literals.append(data[pos])
            pos += 1
            if len(literals) == 32:
                _emit_literal_blocks(out, literals)
                literals.clear()

    if literals:
        _emit_literal_blocks(out, literals)

    return bytes(out)


def decompress_tuya_fastlz(data: bytes) -> bytes:
    """
    Decompress Tuya's FastLZ Level-1 compressed IR byte stream.
    """
    out = bytearray()
    i = 0
    n = len(data)

    while i < n:
        ctrl = data[i]
        i += 1
        tag = ctrl >> 5
        low = ctrl & 0x1F

        if tag == 0:
            lit_len = low + 1
            if i + lit_len > n:
                raise ValueError("Truncated literal block in Tuya FastLZ stream")
            out.extend(data[i : i + lit_len])
            i += lit_len
        else:
            if tag == 7:
                if i >= n:
                    raise ValueError("Truncated extended length byte in Tuya FastLZ stream")
                match_len = 9 + data[i]
                i += 1
            else:
                match_len = tag + 2

            if i >= n:
                raise ValueError("Truncated distance byte in Tuya FastLZ stream")
            dist = ((low << 8) | data[i]) + 1
            i += 1

            if dist <= 0 or dist > len(out):
                raise ValueError(f"Invalid back-reference distance {dist} at output size {len(out)}")

            for _ in range(match_len):
                out.append(out[-dist])

    return bytes(out)


def encode_tuya_ir(timings_us: list[int], level: int = 2, with_prefix: bool = True) -> str:
    """
    Encode raw IR timings (in microseconds) to Tuya IR Base64 format (`b64:...`).
    """
    if not timings_us:
        raise ValueError("Cannot encode empty IR timing sequence")
    clamped = [max(1, min(65535, int(round(t)))) for t in timings_us]
    payload = b"".join(struct.pack("<H", t) for t in clamped)
    compressed = compress_tuya_fastlz(payload, level=level)
    b64 = base64.b64encode(compressed).decode("ascii")
    return f"b64:{b64}" if with_prefix else b64


def decode_tuya_ir(code: str) -> list[int]:
    """
    Decode a Tuya IR Base64 code (with or without `b64:` prefix) into µs timings.
    """
    cleaned = code.strip()
    if cleaned.lower().startswith("b64:"):
        cleaned = cleaned[4:].strip()
    if not cleaned:
        raise ValueError("Empty Tuya IR Base64 string")
    raw = base64.b64decode(cleaned, validate=True)
    decompressed = decompress_tuya_fastlz(raw)
    if len(decompressed) % 2 != 0:
        raise ValueError(f"Decompressed Tuya IR byte length must be even, got {len(decompressed)}")
    return [struct.unpack_from("<H", decompressed, idx)[0] for idx in range(0, len(decompressed), 2)]


# ---------------------------------------------------------------------------
# Input IR Decoders -> Raw Timings (µs)
# ---------------------------------------------------------------------------


def decode_broadlink_bytes(raw: bytes) -> list[int]:
    """
    Decode Broadlink RM IR packet bytes (0x26 header) into µs pulse timings.
    """
    if len(raw) < 6:
        raise ValueError("Broadlink packet too short")
    packet_type = raw[0]
    if packet_type != 0x26:
        raise ValueError(
            f"Unsupported Broadlink packet type 0x{packet_type:02X} (only IR 0x26 is supported)"
        )

    declared_len = struct.unpack_from("<H", raw, 2)[0]
    end = min(len(raw), 4 + declared_len)
    timings: list[int] = []
    i = 4

    while i < end:
        byte = raw[i]
        if byte == 0x0D and i + 1 < end and raw[i + 1] == 0x05:
            tail = raw[i + 2 : end]
            if all(b == 0 for b in tail):
                break

        if byte == 0x00:
            if i + 2 >= end:
                # Trailing zero padding
                break
            ticks = (raw[i + 1] << 8) | raw[i + 2]
            i += 3
            if ticks == 0x0D05 and all(b == 0 for b in raw[i:end]):
                break
        else:
            ticks = byte
            i += 1

        if ticks == 0:
            continue
        us = round(ticks * 269000 / 8192)
        timings.append(max(1, us))

    if not timings:
        raise ValueError("Broadlink packet produced no IR timings")
    return timings


def decode_broadlink_b64(b64_str: str) -> list[int]:
    cleaned = b64_str.strip()
    if cleaned.lower().startswith("b64:"):
        cleaned = cleaned[4:].strip()
    raw = base64.b64decode(cleaned)
    return decode_broadlink_bytes(raw)


def decode_broadlink_hex(hex_str: str) -> list[int]:
    cleaned = re.sub(r"[\s:,-]+", "", hex_str.strip())
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    raw = bytes.fromhex(cleaned)
    return decode_broadlink_bytes(raw)


def decode_pronto_hex(pronto_str: str) -> list[int]:
    """
    Decode raw Pronto Hex (`0000 FREQ SEQ1 SEQ2 ...`) into µs timings.
    """
    tokens = re.findall(r"[0-9a-fA-F]{4}", pronto_str)
    if len(tokens) < 6:
        raise ValueError("Pronto Hex string too short")
    words = [int(t, 16) for t in tokens]
    if words[0] != 0x0000:
        raise ValueError(f"Only raw Pronto Hex (0000) is supported, got {words[0]:04X}")
    freq_word = words[1]
    if freq_word == 0:
        raise ValueError("Invalid Pronto carrier frequency word 0000")
    unit_us = freq_word * 0.241246
    seq1_pairs = words[2]
    seq2_pairs = words[3]

    data_words = words[4:]
    if seq1_pairs > 0:
        pair_words = data_words[: seq1_pairs * 2]
    elif seq2_pairs > 0:
        pair_words = data_words[: seq2_pairs * 2]
    else:
        raise ValueError("Pronto Hex has zero burst pairs")

    timings = [max(1, round(w * unit_us)) for w in pair_words if w > 0]
    if not timings:
        raise ValueError("Pronto Hex produced empty timings")
    return timings


def decode_raw_timings(value: Any) -> list[int]:
    """
    Parse raw timing arrays from either a JSON list or a delimited string.
    """
    if isinstance(value, list):
        timings = [max(1, abs(round(float(v)))) for v in value if abs(float(v)) > 0]
    elif isinstance(value, str):
        cleaned = value.strip()
        if cleaned.lower().startswith("raw:"):
            cleaned = cleaned[4:].strip()
        parts = re.split(r"[\s,;]+", cleaned)
        timings = []
        for part in parts:
            if not part:
                continue
            num = abs(round(float(part)))
            if num > 0:
                timings.append(num)
    else:
        raise ValueError(f"Unsupported raw timings value type: {type(value).__name__}")

    if not timings:
        raise ValueError("Empty raw timing list")
    return timings


def decode_any_ir_command(value: Any, encoding_hint: str | None = None) -> list[int]:
    """
    Decode Broadlink B64/Hex, Pronto Hex, Raw timings, or Tuya IR B64 into µs timings.
    """
    if isinstance(value, list):
        return decode_raw_timings(value)
    if not isinstance(value, str):
        raise ValueError(f"Unsupported command value: {type(value).__name__}")

    s = value.strip()
    if not s:
        raise ValueError("Empty command string")

    hint = (encoding_hint or "").strip().lower()
    if hint == "raw" or s.lower().startswith("raw:"):
        return decode_raw_timings(s)
    if hint == "pronto" or re.match(r"^0000\s+[0-9a-fA-F]{4}\s+", s):
        return decode_pronto_hex(s)
    if hint == "tuya":
        return decode_tuya_ir(s)
    if hint in ("broadlink_hex", "hex"):
        return decode_broadlink_hex(s)

    if s.lower().startswith("b64:"):
        raw = base64.b64decode(s[4:].strip())
        if raw and raw[0] == 0x26:
            return decode_broadlink_bytes(raw)
        return decode_tuya_ir(s)

    # Raw space/comma-separated numbers
    if re.fullmatch(r"[+\-\d\s,;]+", s):
        return decode_raw_timings(s)

    # Hex string starting with 2600...
    compact_hex = re.sub(r"[\s:,-]+", "", s)
    if len(compact_hex) >= 12 and re.fullmatch(r"[0-9a-fA-F]+", compact_hex) and compact_hex.lower().startswith("26"):
        return decode_broadlink_hex(compact_hex)

    # Default: Broadlink Base64 (SmartIR default)
    raw = base64.b64decode(s)
    if raw and raw[0] == 0x26:
        return decode_broadlink_bytes(raw)
    return decode_tuya_ir(s)


# ---------------------------------------------------------------------------
# IR Fingerprint Extraction (Smart-Match Index)
# ---------------------------------------------------------------------------


def _bimodal_threshold(values: list[int]) -> float:
    """Compute adaptive 1D 2-means threshold separating short and long IR pulses (µs)."""
    vals = sorted(v for v in values if 150 <= v <= 5000)
    if len(vals) < 4:
        return 1000.0
    lo = vals[max(0, int(len(vals) * 0.05))]
    hi = vals[min(len(vals) - 1, int(len(vals) * 0.95))]
    if hi < lo * 1.45:
        return (lo + hi) / 2.0
    c0, c1 = float(lo), float(hi)
    for _ in range(6):
        thr = (c0 + c1) / 2.0
        g0 = [v for v in vals if v <= thr]
        g1 = [v for v in vals if v > thr]
        if not g0 or not g1:
            break
        c0 = sum(g0) / len(g0)
        c1 = sum(g1) / len(g1)
    return (c0 + c1) / 2.0


def extract_ir_fingerprint(
    timings_us: list[int],
) -> tuple[str, int, int, int, int, str] | None:
    """Extract a jitter-tolerant IR fingerprint `(mode, h0, h1, gap_count, nbits, bit_hex)`."""
    t = [int(x) for x in timings_us if int(x) > 0]
    if len(t) < 6:
        return None

    # Strip trailing padding gaps (e.g. 5000 µs added by Tuya S11+ hardware/encoder)
    while len(t) > 6 and len(t) % 2 == 0 and t[-1] >= 2500:
        t.pop()

    h0, h1 = t[0], t[1]
    body_marks: list[int] = []
    body_spaces: list[int] = []
    gap_count = 0

    i = 2 if (h0 > 2000 or h1 > 1500) else 0
    while i + 1 < len(t):
        m, s = t[i], t[i + 1]
        if s > 6000:
            gap_count += 1
            i += 2
            if i + 1 < len(t) and (t[i] > 2000 or t[i + 1] > 1500):
                i += 2
            continue
        body_marks.append(m)
        body_spaces.append(s)
        i += 2

    if len(body_spaces) < 4:
        return None

    s_sorted = sorted(body_spaces)
    m_sorted = sorted(body_marks)
    s_lo = s_sorted[len(s_sorted) // 10]
    s_hi = s_sorted[int(len(s_sorted) * 0.9)]
    m_lo = m_sorted[len(m_sorted) // 10]
    m_hi = m_sorted[int(len(m_sorted) * 0.9)]

    s_ratio = s_hi / max(1, s_lo)
    m_ratio = m_hi / max(1, m_lo)

    if max(s_ratio, m_ratio) < 1.5:
        # Bi-phase / Manchester (e.g. Philips RC5/RC6): quantize all body pulses relative to base half-bit T
        all_body = [p for p in (*body_marks, *body_spaces) if 150 <= p <= 5000]
        if len(all_body) < 6:
            return None
        sorted_all = sorted(all_body)
        lower_half = sorted_all[: max(1, len(sorted_all) // 2)]
        unit_t = lower_half[len(lower_half) // 2]
        thr = unit_t * 1.45
        bits = "".join("1" if p > thr else "0" for p in all_body)
        mode = "B"
    elif s_ratio >= m_ratio:
        thr = _bimodal_threshold(body_spaces)
        bits = "".join("1" if x > thr else "0" for x in body_spaces)
        mode = "D"
    else:
        thr = _bimodal_threshold(body_marks)
        bits = "".join("1" if x > thr else "0" for x in body_marks)
        mode = "W"

    if not bits:
        return None
    nbits = len(bits)
    bit_hex = hex(int(bits, 2))[2:]
    return (mode, h0, h1, gap_count, nbits, bit_hex)


def build_profile_fingerprint_entry(
    profile: dict[str, Any],
    out_format: str = "tuya",
) -> dict[str, Any] | None:
    """Build a compact deduplicated fingerprint entry for a converted IR profile."""
    cmds = profile.get("commands")
    if not isinstance(cmds, dict) or not cmds:
        return None

    unique_fps: dict[tuple[str, int, int, str], list[Any]] = {}
    for cmd_key, raw_val in cmds.items():
        try:
            timings = decode_any_ir_command(raw_val, encoding_hint=out_format)
            fp = extract_ir_fingerprint(timings)
        except Exception:
            continue
        if fp is None:
            continue
        mode, h0, h1, gap_count, nbits, bit_hex = fp
        sig = (mode, gap_count, nbits, bit_hex)
        if sig not in unique_fps:
            unique_fps[sig] = [mode, h0, h1, gap_count, nbits, bit_hex, str(cmd_key)]

    if not unique_fps:
        return None

    models = profile.get("models")
    top_models = [str(m) for m in models[:3]] if isinstance(models, list) else []
    return {
        "b": str(profile.get("brandId") or ""),
        "bn": str(profile.get("brand") or ""),
        "c": str(profile.get("category") or "other"),
        "p": str(profile.get("id") or ""),
        "m": top_models,
        "n": len(cmds),
        "f": list(unique_fps.values()),
    }


def generate_fingerprints_from_result_dir(result_dir: Path) -> Path:
    """Build `<result_dir>/fingerprints.json.gz` from an existing converted `index.json` + `brands/`."""
    index_path = result_dir / "index.json"
    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    out_format = str(index_data.get("encoding") or "tuya").strip().lower()
    entries: list[dict[str, Any]] = []

    for brand_entry in index_data.get("brands") or []:
        rel_file = brand_entry.get("file")
        if not isinstance(rel_file, str) or not rel_file.strip():
            continue
        brand_path = result_dir / rel_file
        if not brand_path.is_file():
            continue
        raw_bytes = brand_path.read_bytes()
        if brand_path.name.endswith(".gz") or raw_bytes[:2] == b"\x1f\x8b":
            raw_bytes = gzip.decompress(raw_bytes)
        brand_payload = json.loads(raw_bytes.decode("utf-8"))
        brand_enc = str(brand_payload.get("encoding") or out_format).strip().lower()
        for profile in brand_payload.get("profiles") or []:
            if not isinstance(profile, dict):
                continue
            entry = build_profile_fingerprint_entry(profile, out_format=brand_enc)
            if entry is not None:
                entries.append(entry)

    out_path = result_dir / "fingerprints.json.gz"
    raw_json = json.dumps({"v": 1, "profiles": entries}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(out_path, "wb", compresslevel=9) as gz:
        gz.write(raw_json)
    return out_path


# ---------------------------------------------------------------------------
# Flipper Zero .ir Protocol Encoders -> Raw Timings (µs)
# ---------------------------------------------------------------------------


def _parse_flipper_hex_bytes(field: str) -> bytes:
    tokens = re.findall(r"[0-9a-fA-F]{2}", field)
    return bytes(int(t, 16) for t in tokens)


def _lsb_bits(value: int, bit_count: int) -> list[int]:
    return [(value >> i) & 1 for i in range(bit_count)]


def _msb_bits(value: int, bit_count: int) -> list[int]:
    return [(value >> (bit_count - 1 - i)) & 1 for i in range(bit_count)]


def _coalesce_levels(levels: list[tuple[bool, int]]) -> list[int]:
    """
    Merge consecutive (is_mark, duration_us) segments of identical level,
    trimming leading space, and returning alternating [mark, space, ...] timings.
    """
    idx = 0
    while idx < len(levels) and not levels[idx][0]:
        idx += 1
    if idx >= len(levels):
        return []

    merged: list[tuple[bool, int]] = []
    for is_mark, dur in levels[idx:]:
        if dur <= 0:
            continue
        if merged and merged[-1][0] == is_mark:
            merged[-1] = (is_mark, merged[-1][1] + dur)
        else:
            merged.append((is_mark, dur))

    return [dur for _, dur in merged]


def encode_flipper_parsed_to_timings(
    protocol: str,
    address_str: str,
    command_str: str,
) -> list[int]:
    """
    Convert Flipper Zero `type: parsed` IR protocol fields to raw µs pulse timings.
    """
    proto = protocol.strip()
    proto_lower = proto.lower()
    addr_bytes = _parse_flipper_hex_bytes(address_str)
    cmd_bytes = _parse_flipper_hex_bytes(command_str)
    if not addr_bytes or not cmd_bytes:
        raise ValueError("Missing address or command bytes")

    def le_u32(b: bytes) -> int:
        padded = (b + b"\x00\x00\x00\x00")[:4]
        return struct.unpack("<I", padded)[0]

    if proto_lower in ("nec", "necext"):
        if proto_lower == "nec":
            a = addr_bytes[0]
            c = cmd_bytes[0]
            bits = (
                _lsb_bits(a, 8)
                + _lsb_bits(a ^ 0xFF, 8)
                + _lsb_bits(c, 8)
                + _lsb_bits(c ^ 0xFF, 8)
            )
        else:
            a16 = le_u32(addr_bytes) & 0xFFFF
            c16 = le_u32(cmd_bytes) & 0xFFFF
            bits = _lsb_bits(a16, 16) + _lsb_bits(c16, 16)

        timings = [9000, 4500]
        for bit in bits:
            timings.extend([562, 1687 if bit else 562])
        timings.append(562)
        return timings

    if proto_lower in ("nec42", "nec42ext"):
        a_val = le_u32(addr_bytes)
        c_val = le_u32(cmd_bytes)
        if proto_lower == "nec42":
            a13 = a_val & 0x1FFF
            c8 = c_val & 0xFF
            bits = (
                _lsb_bits(a13, 13)
                + _lsb_bits(a13 ^ 0x1FFF, 13)
                + _lsb_bits(c8, 8)
                + _lsb_bits(c8 ^ 0xFF, 8)
            )
        else:
            bits = _lsb_bits(a_val & 0x3FFFFFF, 26) + _lsb_bits(c_val & 0xFFFF, 16)

        timings = [9000, 4500]
        for bit in bits:
            timings.extend([562, 1687 if bit else 562])
        timings.append(562)
        return timings

    if proto_lower == "samsung32":
        a = addr_bytes[0]
        c = cmd_bytes[0]
        bits = (
            _lsb_bits(a, 8)
            + _lsb_bits(a, 8)
            + _lsb_bits(c, 8)
            + _lsb_bits(c ^ 0xFF, 8)
        )
        timings = [4500, 4500]
        for bit in bits:
            timings.extend([560, 1690 if bit else 560])
        timings.append(560)
        return timings

    if proto_lower in ("sirc", "sirc15", "sirc20"):
        a_val = le_u32(addr_bytes)
        c_val = le_u32(cmd_bytes)
        if proto_lower == "sirc":
            bits = _lsb_bits(c_val & 0x7F, 7) + _lsb_bits(a_val & 0x1F, 5)
        elif proto_lower == "sirc15":
            bits = _lsb_bits(c_val & 0x7F, 7) + _lsb_bits(a_val & 0xFF, 8)
        else:
            bits = (
                _lsb_bits(c_val & 0x7F, 7)
                + _lsb_bits(a_val & 0x1F, 5)
                + _lsb_bits((a_val >> 8) & 0xFF, 8)
            )
        timings = [2400, 600]
        for bit in bits:
            timings.extend([1200 if bit else 600, 600])
        return timings

    if proto_lower in ("rc5", "rc5x"):
        a5 = addr_bytes[0] & 0x1F
        c_raw = cmd_bytes[0] & 0x7F
        if proto_lower == "rc5x":
            s2 = 0 if (c_raw & 0x40) else 1
        else:
            s2 = 1
        c6 = c_raw & 0x3F
        bits = [1, s2, 0] + _msb_bits(a5, 5) + _msb_bits(c6, 6)
        levels: list[tuple[bool, int]] = []
        for bit in bits:
            if bit == 1:
                levels.append((False, 889))
                levels.append((True, 889))
            else:
                levels.append((True, 889))
                levels.append((False, 889))
        return _coalesce_levels(levels)

    if proto_lower == "rc6":
        a8 = addr_bytes[0] & 0xFF
        c8 = cmd_bytes[0] & 0xFF
        levels = [(True, 2666), (False, 889)]
        header_bits = [1, 0, 0, 0]
        for bit in header_bits:
            if bit == 1:
                levels.append((True, 444))
                levels.append((False, 444))
            else:
                levels.append((False, 444))
                levels.append((True, 444))
        # Toggle bit (double period)
        levels.append((False, 889))
        levels.append((True, 889))
        for bit in _msb_bits(a8, 8) + _msb_bits(c8, 8):
            if bit == 1:
                levels.append((True, 444))
                levels.append((False, 444))
            else:
                levels.append((False, 444))
                levels.append((True, 444))
        return _coalesce_levels(levels)

    raise ValueError(f"Unsupported Flipper parsed IR protocol: {protocol}")


# ---------------------------------------------------------------------------
# Normalization Helpers
# ---------------------------------------------------------------------------


WINDOWS_RESERVED_STEMS: set[str] = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def slugify(text: str) -> str:
    s = text.strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    return s.strip("_") or "unknown"


def safe_file_stem(slug: str) -> str:
    """Avoid Windows reserved device filenames such as AUX, CON, PRN, NUL, COM1..9, LPT1..9."""
    return f"{slug}_brand" if slug.lower() in WINDOWS_RESERVED_STEMS else slug


def normalize_brand(raw_brand: str) -> tuple[str, str]:
    slug = slugify(raw_brand)
    if slug in BRAND_ALIASES:
        return BRAND_ALIASES[slug]
    display = re.sub(r"\s+", " ", raw_brand.strip())
    if display.islower() or "_" in display:
        display = display.replace("_", " ").title()
    return slug, display or "Unknown"


def normalize_button_key(raw_key: str) -> str:
    lower = raw_key.strip().lower()
    if lower in BUTTON_KEY_ALIASES:
        return BUTTON_KEY_ALIASES[lower]
    if lower.endswith("+"):
        lower = f"{lower[:-1]}_up"
    elif lower.endswith("-"):
        lower = f"{lower[:-1]}_down"
    s = slugify(lower)
    return BUTTON_KEY_ALIASES.get(s, s)


def format_output_command(timings_us: list[int], out_format: str, raw_source: str | None = None) -> str:
    fmt = out_format.lower()
    if fmt == "tuya":
        return encode_tuya_ir(timings_us, level=2, with_prefix=True)
    if fmt == "raw":
        return ",".join(str(t) for t in timings_us)
    if fmt == "broadlink":
        if raw_source is not None:
            return raw_source
        raise ValueError("Cannot format non-Broadlink source as 'broadlink'")
    raise ValueError(f"Unsupported output format: {out_format}")


@dataclass
class ConversionStats:
    profiles_parsed: int = 0
    profiles_kept: int = 0
    commands_converted: int = 0
    commands_skipped: int = 0
    files_scanned: int = 0
    files_failed: int = 0
    skipped_protocols: dict[str, int] = field(default_factory=lambda: defaultdict(int))


# ---------------------------------------------------------------------------
# SmartIR & Flipper-IRDB Parsers
# ---------------------------------------------------------------------------


def _flatten_smartir_commands(
    node: Any,
    prefix_parts: list[str],
    out_commands: dict[str, str],
    out_format: str,
    encoding_hint: str | None,
    stats: ConversionStats,
) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            key_str = str(k).strip()
            part = normalize_button_key(key_str) if not prefix_parts else slugify(key_str)
            _flatten_smartir_commands(
                v,
                prefix_parts + [part],
                out_commands,
                out_format,
                encoding_hint,
                stats,
            )
    elif isinstance(node, (str, list)):
        flat_key = ".".join(prefix_parts)
        if not flat_key:
            return
        try:
            if out_format == "broadlink" and isinstance(node, str) and not encoding_hint:
                out_commands[flat_key] = node.strip()
            else:
                timings = decode_any_ir_command(node, encoding_hint=encoding_hint)
                out_commands[flat_key] = format_output_command(
                    timings, out_format=out_format, raw_source=node if isinstance(node, str) else None
                )
            stats.commands_converted += 1
        except Exception:
            stats.commands_skipped += 1


def _pick_test_command(category: str, commands: dict[str, str]) -> str | None:
    if not commands:
        return None
    if category == "climate":
        for preferred in ("off", "power", "cool.auto.24", "cool.low.24", "auto.auto.24"):
            if preferred in commands:
                return preferred
        cool_key = next((k for k in sorted(commands) if k.startswith("cool.")), None)
        return cool_key or next(iter(commands))
    for preferred in ("power", "power_on", "off", "mute"):
        if preferred in commands:
            return preferred
    return next(iter(commands))


def parse_smartir_file(
    path: Path,
    smartir_category: str,
    out_format: str,
    stats: ConversionStats,
) -> dict[str, Any] | None:
    data = json.loads(path.read_text(encoding="utf-8"))
    manufacturer = str(data.get("manufacturer") or "").strip()
    if not manufacturer:
        return None

    brand_id, brand_name = normalize_brand(manufacturer)
    category_map = {
        "climate": "climate",
        "media_player": "tv",
        "fan": "fan",
        "light": "light",
    }
    category = category_map.get(smartir_category, smartir_category)

    controller = str(data.get("supportedController") or "").strip().lower()
    encoding = str(data.get("commandsEncoding") or "").strip().lower()
    if controller and controller != "broadlink" and encoding not in ("raw", "pronto", "tuya"):
        # Non-Broadlink SmartIR packs (MQTT/ESPHome) without raw encoding are skipped
        if encoding == "base64":
            encoding_hint = None
        elif encoding:
            encoding_hint = encoding
        else:
            return None
    else:
        encoding_hint = encoding if encoding in ("raw", "pronto", "tuya") else None

    raw_commands = data.get("commands")
    if not isinstance(raw_commands, dict) or not raw_commands:
        return None

    commands: dict[str, str] = {}
    _flatten_smartir_commands(raw_commands, [], commands, out_format, encoding_hint, stats)
    if not commands:
        return None

    models = [str(m).strip() for m in data.get("supportedModels", []) if str(m).strip()]
    profile: dict[str, Any] = {
        "id": f"smartir_{category}_{path.stem}",
        "source": "smartir",
        "sourceCode": path.stem,
        "brandId": brand_id,
        "brand": brand_name,
        "category": category,
        "models": models,
        "testCommand": _pick_test_command(category, commands),
        "commands": commands,
    }

    if category == "climate":
        climate_meta: dict[str, Any] = {}
        for src_key, dst_key in (
            ("minTemperature", "minTemp"),
            ("minTemp", "minTemp"),
            ("maxTemperature", "maxTemp"),
            ("maxTemp", "maxTemp"),
            ("precision", "precision"),
            ("operationModes", "operationModes"),
            ("fanModes", "fanModes"),
            ("swingModes", "swingModes"),
        ):
            if src_key in data and data[src_key] is not None:
                climate_meta[dst_key] = data[src_key]
        if climate_meta:
            profile["climate"] = climate_meta
    elif category == "fan" and "speedModes" in data and data["speedModes"]:
        profile["speedModes"] = data["speedModes"]

    return profile


def _infer_flipper_category(rel_parts: tuple[str, ...]) -> str:
    if not rel_parts:
        return "other"
    top = rel_parts[0].lower()
    if any(tok in top for tok in ("ac", "air_con", "aircon", "climate", "hvac", "heater")):
        return "climate"
    if "tv" in top or "monitor" in top or "display" in top:
        return "tv"
    if "fan" in top:
        return "fan"
    if any(tok in top for tok in ("audio", "soundbar", "speaker", "receiver", "amp", "avr", "stereo")):
        return "audio"
    if any(tok in top for tok in ("led", "light", "lamp", "bulb")):
        return "light"
    if any(tok in top for tok in ("projector",)):
        return "projector"
    if any(tok in top for tok in ("dvd", "blu", "stb", "set_top", "cable", "satellite", "media")):
        return "media"
    return "other"


def parse_flipper_ir_file(
    path: Path,
    root_dir: Path,
    out_format: str,
    stats: ConversionStats,
) -> dict[str, Any] | None:
    rel = path.relative_to(root_dir)
    parts = rel.parts
    category = _infer_flipper_category(parts)

    if len(parts) >= 3:
        raw_brand = parts[1]
    elif len(parts) == 2:
        raw_brand = path.stem.split("_")[0].split("-")[0]
    else:
        raw_brand = "Generic"

    brand_id, brand_name = normalize_brand(raw_brand)
    model_name = path.stem.replace("_", " ").strip()

    text = path.read_text(encoding="utf-8", errors="replace")
    signals: list[dict[str, str]] = []
    current: dict[str, str] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("Filetype:") or line.startswith("Version:"):
            continue
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        val = v.strip()
        if key == "name":
            if current is not None:
                signals.append(current)
            current = {"name": val}
        elif current is not None:
            current[key] = val

    if current is not None:
        signals.append(current)

    if not signals:
        return None

    commands: dict[str, str] = {}
    for sig in signals:
        sig_name = sig.get("name", "").strip()
        if not sig_name:
            continue
        btn_key = normalize_button_key(sig_name)
        sig_type = sig.get("type", "").strip().lower()
        try:
            if sig_type == "raw":
                timings = decode_raw_timings(sig.get("data", ""))
            elif sig_type == "parsed":
                proto = sig.get("protocol", "")
                timings = encode_flipper_parsed_to_timings(
                    protocol=proto,
                    address_str=sig.get("address", ""),
                    command_str=sig.get("command", ""),
                )
            else:
                stats.commands_skipped += 1
                continue

            encoded = format_output_command(timings, out_format=out_format)
            if btn_key not in commands:
                commands[btn_key] = encoded
            else:
                suffix = 2
                while f"{btn_key}_{suffix}" in commands:
                    suffix += 1
                commands[f"{btn_key}_{suffix}"] = encoded
            stats.commands_converted += 1
        except Exception:
            proto_label = sig.get("protocol", sig_type or "unknown")
            stats.skipped_protocols[proto_label] += 1
            stats.commands_skipped += 1

    if not commands:
        return None

    rel_slug = slugify("_".join(parts[:-1] + (path.stem,)))
    return {
        "id": f"flipper_{rel_slug}",
        "source": "flipper_irdb",
        "brandId": brand_id,
        "brand": brand_name,
        "category": category,
        "models": [model_name] if model_name else [],
        "testCommand": _pick_test_command(category, commands),
        "commands": commands,
    }


# ---------------------------------------------------------------------------
# Fetching Open-Source Repositories
# ---------------------------------------------------------------------------


def _download_zip_repo(zip_url: str, target_dir: Path) -> None:
    print(f"Downloading archive from {zip_url} ...")
    zip_path = target_dir.parent / f"{target_dir.name}.zip"
    urllib.request.urlretrieve(zip_url, zip_path)
    try:
        extract_tmp = target_dir.parent / f"{target_dir.name}_tmp"
        if extract_tmp.exists():
            shutil.rmtree(extract_tmp)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_tmp)
        subdirs = [p for p in extract_tmp.iterdir() if p.is_dir()]
        if not subdirs:
            raise RuntimeError(f"Empty archive extracted from {zip_url}")
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.move(str(subdirs[0]), str(target_dir))
        shutil.rmtree(extract_tmp, ignore_errors=True)
    finally:
        if zip_path.exists():
            zip_path.unlink()


def fetch_repo(name: str, repo_url: str, zip_url: str, sources_dir: Path) -> Path:
    sources_dir.mkdir(parents=True, exist_ok=True)
    target_dir = sources_dir / name
    git_exe = shutil.which("git")

    if (target_dir / ".git").exists() and git_exe:
        print(f"Updating {name} via git pull...")
        res = subprocess.run(
            [git_exe, "-C", str(target_dir), "pull", "--ff-only"],
            check=False,
        )
        if res.returncode == 0:
            return target_dir

    if not target_dir.exists() and git_exe:
        print(f"Cloning {name} (shallow) from {repo_url} ...")
        res = subprocess.run(
            [git_exe, "clone", "--depth", "1", repo_url, str(target_dir)],
            check=False,
        )
        if res.returncode == 0:
            return target_dir

    if target_dir.exists():
        print(f"Using existing local source directory: {target_dir}")
        return target_dir

    _download_zip_repo(zip_url, target_dir)
    return target_dir


# ---------------------------------------------------------------------------
# Conversion Pipeline
# ---------------------------------------------------------------------------


def _matches_brand_filter(
    brand_id: str,
    allowed_brands: set[str] | None,
) -> bool:
    if not allowed_brands:
        return True
    if brand_id in allowed_brands:
        return True
    return any(brand_id.startswith(f"{b}_") for b in allowed_brands)


def convert_databases(
    smartir_dir: Path | None,
    flipper_dir: Path | None,
    out_dir: Path,
    out_format: str = "tuya",
    allowed_brands: set[str] | None = None,
    allowed_categories: set[str] | None = None,
    use_gzip: bool = True,
    max_profiles_per_brand: int | None = None,
) -> tuple[dict[str, Any], ConversionStats]:
    stats = ConversionStats()
    profiles_by_brand: dict[str, list[dict[str, Any]]] = defaultdict(list)
    brand_display_names: dict[str, str] = {}

    if smartir_dir is not None and smartir_dir.exists():
        codes_root = smartir_dir / "codes"
        if not codes_root.exists():
            codes_root = smartir_dir
        for cat_dir in sorted(codes_root.iterdir()):
            if not cat_dir.is_dir():
                continue
            smartir_cat = cat_dir.name.lower()
            for json_file in sorted(cat_dir.glob("*.json")):
                stats.files_scanned += 1
                try:
                    profile = parse_smartir_file(json_file, smartir_cat, out_format, stats)
                except Exception:
                    stats.files_failed += 1
                    continue
                if profile is None:
                    continue
                stats.profiles_parsed += 1
                if allowed_categories and profile["category"] not in allowed_categories:
                    continue
                if not _matches_brand_filter(profile["brandId"], allowed_brands):
                    continue
                bid = profile["brandId"]
                brand_display_names.setdefault(bid, profile["brand"])
                profiles_by_brand[bid].append(profile)

    if flipper_dir is not None and flipper_dir.exists():
        for ir_file in sorted(flipper_dir.rglob("*.ir")):
            if ".git" in ir_file.parts:
                continue
            stats.files_scanned += 1
            try:
                profile = parse_flipper_ir_file(ir_file, flipper_dir, out_format, stats)
            except Exception:
                stats.files_failed += 1
                continue
            if profile is None:
                continue
            stats.profiles_parsed += 1
            if allowed_categories and profile["category"] not in allowed_categories:
                continue
            if not _matches_brand_filter(profile["brandId"], allowed_brands):
                continue
            bid = profile["brandId"]
            brand_display_names.setdefault(bid, profile["brand"])
            profiles_by_brand[bid].append(profile)

    # Prepare clean output directory
    if out_dir.exists():
        shutil.rmtree(out_dir)
    brands_out_dir = out_dir / "brands"
    brands_out_dir.mkdir(parents=True, exist_ok=True)

    brand_entries: list[dict[str, Any]] = []
    fingerprint_entries: list[dict[str, Any]] = []
    category_counts: dict[str, int] = defaultdict(int)
    ext = ".json.gz" if use_gzip else ".json"

    for bid in sorted(profiles_by_brand.keys()):
        brand_profiles = profiles_by_brand[bid]
        if max_profiles_per_brand is not None and max_profiles_per_brand > 0:
            brand_profiles = brand_profiles[:max_profiles_per_brand]
        if not brand_profiles:
            continue

        stats.profiles_kept += len(brand_profiles)
        brand_cat_counts: dict[str, int] = {}
        for p in brand_profiles:
            cat_key = str(p.get("category") or "other")
            brand_cat_counts[cat_key] = brand_cat_counts.get(cat_key, 0) + 1
            category_counts[cat_key] += 1
            fp_entry = build_profile_fingerprint_entry(p, out_format=out_format)
            if fp_entry is not None:
                fingerprint_entries.append(fp_entry)
        cats = sorted(brand_cat_counts.keys())

        payload = {
            "schemaVersion": 1,
            "brandId": bid,
            "brand": brand_display_names.get(bid, bid.title()),
            "encoding": out_format,
            "profiles": brand_profiles,
        }
        raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        file_stem = safe_file_stem(bid)
        out_file = brands_out_dir / f"{file_stem}{ext}"
        if use_gzip:
            with gzip.open(out_file, "wb", compresslevel=9) as gz:
                gz.write(raw_json)
        else:
            out_file.write_bytes(raw_json)

        brand_entries.append(
            {
                "brandId": bid,
                "brand": brand_display_names.get(bid, bid.title()),
                "file": f"brands/{file_stem}{ext}",
                "gzipped": use_gzip,
                "categories": cats,
                "categoryCounts": dict(sorted(brand_cat_counts.items())),
                "profileCount": len(brand_profiles),
                "sizeBytes": out_file.stat().st_size,
            }
        )

    index_payload = {
        "schemaVersion": 1,
        "generatedAtUtc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "encoding": out_format,
        "commandPrefix": "b64:" if out_format == "tuya" else "",
        "gzipped": use_gzip,
        "stats": {
            "brandCount": len(brand_entries),
            "profileCount": stats.profiles_kept,
            "commandsConverted": stats.commands_converted,
            "commandsSkipped": stats.commands_skipped,
            "categories": dict(sorted(category_counts.items())),
        },
        "brands": brand_entries,
    }

    (out_dir / "index.json").write_text(
        json.dumps(index_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    fp_raw = json.dumps(
        {"v": 1, "profiles": fingerprint_entries},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    with gzip.open(out_dir / "fingerprints.json.gz", "wb", compresslevel=9) as gz:
        gz.write(fp_raw)
    return index_payload, stats


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert SmartIR & Flipper-IRDB codes into Tuya S11+ packs under result/ for HACS Custom Component."
    )
    parser.add_argument(
        "--fetch",
        choices=["smartir", "flipper", "all"],
        help="Download/update open-source IR repositories into --sources-dir.",
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=DEFAULT_SOURCES_DIR,
        help=f"Directory holding smartir/ and flipper_irdb/ sources (default: {DEFAULT_SOURCES_DIR}).",
    )
    parser.add_argument(
        "--smartir-dir",
        type=Path,
        help="Explicit path to SmartIR repository directory.",
    )
    parser.add_argument(
        "--flipper-dir",
        type=Path,
        help="Explicit path to Flipper-IRDB repository directory.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help=f"Output directory for converted index.json and brands/ (default: {DEFAULT_OUT_DIR}).",
    )
    parser.add_argument(
        "--format",
        choices=["tuya", "raw", "broadlink"],
        default="tuya",
        help="Target IR encoding format (default: tuya -> b64:<FastLZ>).",
    )
    parser.add_argument(
        "--preset",
        choices=["vn", "all"],
        default="all",
        help="Brand filter preset: 'vn' (popular brands in Vietnam) or 'all' (default: all).",
    )
    parser.add_argument(
        "--brands",
        type=str,
        help="Comma-separated brand filter (overrides --preset), e.g. daikin,panasonic,lg,samsung.",
    )
    parser.add_argument(
        "--categories",
        type=str,
        help="Comma-separated category filter, e.g. climate,tv,fan,audio.",
    )
    parser.add_argument(
        "--max-profiles-per-brand",
        type=int,
        default=None,
        help="Optional cap on profiles emitted per brand.",
    )
    parser.add_argument(
        "--no-gzip",
        action="store_true",
        help="Emit plain .json instead of .json.gz brand packs.",
    )
    parser.add_argument(
        "--convert-broadlink",
        type=str,
        help="Single-code utility: convert a Broadlink Base64 string to Tuya `b64:...`.",
    )
    parser.add_argument(
        "--decode-tuya",
        type=str,
        help="Single-code utility: decode a Tuya IR Base64 string (`b64:...`) into raw µs timings.",
    )
    parser.add_argument(
        "--build-fingerprints",
        type=Path,
        default=None,
        help="Generate fingerprints.json.gz from an existing converted result/ directory.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.build_fingerprints is not None:
        out_fp = generate_fingerprints_from_result_dir(args.build_fingerprints)
        print(f"Fingerprints written -> {out_fp} ({out_fp.stat().st_size / 1024:.1f} KB)")
        return 0

    if args.convert_broadlink:
        timings = decode_broadlink_b64(args.convert_broadlink)
        tuya_code = encode_tuya_ir(timings, level=2, with_prefix=True)
        print(f"Pulses ({len(timings)}): {timings}")
        print(f"Tuya IR: {tuya_code}")
        return 0

    if args.decode_tuya:
        timings = decode_tuya_ir(args.decode_tuya)
        print(f"Pulses ({len(timings)}): {timings}")
        return 0

    smartir_dir = args.smartir_dir
    flipper_dir = args.flipper_dir

    if args.fetch in ("smartir", "all"):
        smartir_dir = fetch_repo("smartir", SMARTIR_REPO_URL, SMARTIR_ZIP_URL, args.sources_dir)
    elif smartir_dir is None:
        candidate = args.sources_dir / "smartir"
        if candidate.exists():
            smartir_dir = candidate

    if args.fetch in ("flipper", "all"):
        flipper_dir = fetch_repo("flipper_irdb", FLIPPER_REPO_URL, FLIPPER_ZIP_URL, args.sources_dir)
    elif flipper_dir is None:
        candidate = args.sources_dir / "flipper_irdb"
        if candidate.exists():
            flipper_dir = candidate

    if (smartir_dir is None or not smartir_dir.exists()) and (flipper_dir is None or not flipper_dir.exists()):
        print(
            "No IR source directories found. Pass --fetch smartir|flipper|all or --smartir-dir / --flipper-dir.",
            file=sys.stderr,
        )
        return 2

    allowed_brands: set[str] | None = None
    if args.brands:
        allowed_brands = {slugify(b) for b in args.brands.split(",") if b.strip()}
    elif args.preset == "vn":
        allowed_brands = set(VN_PRESET_BRANDS)

    allowed_categories: set[str] | None = None
    if args.categories:
        allowed_categories = {slugify(c) for c in args.categories.split(",") if c.strip()}

    index_payload, stats = convert_databases(
        smartir_dir=smartir_dir,
        flipper_dir=flipper_dir,
        out_dir=args.out,
        out_format=args.format,
        allowed_brands=allowed_brands,
        allowed_categories=allowed_categories,
        use_gzip=not args.no_gzip,
        max_profiles_per_brand=args.max_profiles_per_brand,
    )

    total_bytes = sum(b["sizeBytes"] for b in index_payload["brands"]) + (args.out / "index.json").stat().st_size
    print(f"Conversion complete -> {args.out}")
    print(
        f"  Brands: {index_payload['stats']['brandCount']} | "
        f"Profiles: {index_payload['stats']['profileCount']} | "
        f"Commands: {stats.commands_converted} (skipped {stats.commands_skipped}) | "
        f"Total size: {total_bytes / 1024:.1f} KB"
    )
    if stats.skipped_protocols:
        top_skipped = ", ".join(f"{k}:{v}" for k, v in sorted(stats.skipped_protocols.items()))
        print(f"  Skipped protocols: {top_skipped}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
