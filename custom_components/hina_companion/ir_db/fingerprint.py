"""Multi-format IR waveform decoder, fingerprint extractor, and matcher for Hina Companion."""

from __future__ import annotations

import base64
from collections import defaultdict
from dataclasses import dataclass
import re
import struct
from typing import Any


@dataclass(frozen=True)
class IrFingerprint:
    """Jitter-tolerant IR pulse fingerprint."""

    mode: str  # "D" (pulse-distance), "W" (pulse-width), "B" (bi-phase)
    h0: int
    h1: int
    gap_count: int
    nbits: int
    bit_int: int

    @property
    def bit_hex(self) -> str:
        return hex(self.bit_int)[2:]


@dataclass(frozen=True)
class _IndexedProfile:
    brand_id: str
    brand: str
    category: str
    profile_id: str
    models: tuple[str, ...]
    command_count: int
    fingerprints: tuple[tuple[IrFingerprint, str], ...]


def decompress_tuya_fastlz(data: bytes) -> bytes:
    """Decompress Tuya FastLZ Level-1 compressed IR pulse bytes into LE uint16 timings."""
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
                raise ValueError("Invalid back-reference distance in Tuya FastLZ stream")
            for _ in range(match_len):
                out.append(out[-dist])

    if not out or len(out) % 2 != 0:
        raise ValueError("Decompressed Tuya FastLZ stream has invalid byte length")
    return bytes(out)


def decode_broadlink_bytes(raw: bytes) -> list[int]:
    """Decode Broadlink RM IR (0x26) packet bytes into microsecond timings."""
    if len(raw) < 6 or raw[0] != 0x26:
        raise ValueError("Not a valid Broadlink 0x26 IR packet")

    declared_len = struct.unpack_from("<H", raw, 2)[0]
    end = min(len(raw), 4 + declared_len)
    timings: list[int] = []
    i = 4

    while i < end:
        b = raw[i]
        if b == 0x0D and i + 1 < end and raw[i + 1] == 0x05:
            if all(x == 0 for x in raw[i + 2 : end]):
                break
        if b == 0x00:
            if i + 2 >= end:
                break
            ticks = (raw[i + 1] << 8) | raw[i + 2]
            i += 3
            if ticks == 0x0D05 and all(x == 0 for x in raw[i:end]):
                break
        else:
            ticks = b
            i += 1
        if ticks == 0:
            continue
        timings.append(max(1, round(ticks * 269_000 / 8192)))

    if not timings:
        raise ValueError("Broadlink packet produced no IR timings")
    return timings


def decode_tuya_uncompressed_bytes(raw: bytes) -> list[int]:
    """Decode raw little-endian uint16 microsecond timings (Tuya Local / DP 201)."""
    if len(raw) < 4 or len(raw) % 2 != 0:
        raise ValueError("Tuya uncompressed IR payload must be even-length >= 4 bytes")
    return [struct.unpack_from("<H", raw, idx)[0] for idx in range(0, len(raw), 2)]


def _plausibility_score(timings: list[int]) -> float:
    """Return 0.0..1.0 indicating how physically plausible an IR timing array looks."""
    n = len(timings)
    if n < 6:
        return 0.0
    in_range = sum(1 for x in timings if 100 <= x <= 65_535)
    if in_range / n < 0.85:
        return 0.0
    typical_data = sum(1 for x in timings if 180 <= x <= 12_000)
    data_ratio = typical_data / n
    if data_ratio < 0.60:
        return 0.0
    sorted_t = sorted(timings)
    median = sorted_t[n // 2]
    if not (180 <= median <= 4500):
        return 0.0
    return 0.5 + 0.5 * data_ratio


def decode_any_ir_code(
    raw_code: Any,
    integration: str | None = None,
) -> tuple[list[int], str] | None:
    """Auto-detect and decode Broadlink 0x26, Tuya uncompressed, Tuya FastLZ, or raw timings."""
    if isinstance(raw_code, list):
        timings = [max(1, int(round(float(v)))) for v in raw_code if int(round(float(v))) > 0]
        return (timings, "raw_timings") if _plausibility_score(timings) > 0.5 else None

    if not isinstance(raw_code, str):
        return None
    cleaned = raw_code.strip()
    if not cleaned:
        return None

    if cleaned.lower().startswith("raw:"):
        nums = [int(x) for x in re.findall(r"\d+", cleaned[4:]) if int(x) > 0]
        return (nums, "raw_timings") if _plausibility_score(nums) > 0.5 else None

    if re.fullmatch(r"[\d\s,;]+", cleaned):
        nums = [int(x) for x in re.findall(r"\d+", cleaned) if int(x) > 0]
        return (nums, "raw_timings") if _plausibility_score(nums) > 0.5 else None

    b64_part = cleaned[4:].strip() if cleaned.lower().startswith("b64:") else cleaned
    try:
        raw_bytes = base64.b64decode(b64_part, validate=True)
    except Exception:
        return None
    if len(raw_bytes) < 4:
        return None

    # Broadlink 0x26 IR packet
    if raw_bytes[0] == 0x26 and len(raw_bytes) >= 6:
        try:
            timings = decode_broadlink_bytes(raw_bytes)
            if _plausibility_score(timings) > 0.5:
                return timings, "broadlink_0x26"
        except Exception:
            pass

    norm_int = (integration or "").strip().lower()
    prefer_uncompressed = norm_int in ("tuya_local", "localtuya", "tuya")

    candidates: list[tuple[float, int, str, list[int]]] = []
    try:
        t_uncomp = decode_tuya_uncompressed_bytes(raw_bytes)
        s_uncomp = _plausibility_score(t_uncomp)
        if s_uncomp > 0.5:
            candidates.append((s_uncomp, 1 if prefer_uncompressed else 0, "tuya_uncompressed", t_uncomp))
    except Exception:
        pass

    try:
        decompressed = decompress_tuya_fastlz(raw_bytes)
        t_fastlz = decode_tuya_uncompressed_bytes(decompressed)
        s_fastlz = _plausibility_score(t_fastlz)
        if s_fastlz > 0.5:
            candidates.append((s_fastlz, 0 if prefer_uncompressed else 1, "tuya_fastlz", t_fastlz))
    except Exception:
        pass

    if not candidates:
        return None

    candidates.sort(key=lambda item: (round(item[0], 4), item[1], len(item[3])), reverse=True)
    best = candidates[0]
    return best[3], best[2]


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


def extract_ir_fingerprint(timings_us: list[int]) -> IrFingerprint | None:
    """Extract a jitter-tolerant IR fingerprint from microsecond pulse timings."""
    t = [int(x) for x in timings_us if int(x) > 0]
    if len(t) < 6:
        return None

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
    return IrFingerprint(
        mode=mode,
        h0=h0,
        h1=h1,
        gap_count=gap_count,
        nbits=len(bits),
        bit_int=int(bits, 2),
    )


def _score_fingerprint_pair(qfp: IrFingerprint, cfp: IrFingerprint) -> float:
    """Score similarity (0.0..1.0) between a learned fingerprint and a DB fingerprint."""
    if qfp.mode != cfp.mode:
        return 0.0
    h0_err = abs(qfp.h0 - cfp.h0) / max(300, cfp.h0)
    h1_err = abs(qfp.h1 - cfp.h1) / max(300, cfp.h1)
    if h0_err > 0.35 or h1_err > 0.35:
        return 0.0

    nb_diff = abs(qfp.nbits - cfp.nbits)
    if nb_diff > 2:
        return 0.0

    if qfp.nbits == cfp.nbits:
        diff_bits = (qfp.bit_int ^ cfp.bit_int).bit_count()
        bit_sim = 1.0 - (diff_bits / max(1, qfp.nbits))
    else:
        shift = qfp.nbits - cfp.nbits
        qa = qfp.bit_int >> shift if shift > 0 else qfp.bit_int
        ca = cfp.bit_int >> (-shift) if shift < 0 else cfp.bit_int
        common = min(qfp.nbits, cfp.nbits)
        diff_bits = (qa ^ ca).bit_count()
        bit_sim = (1.0 - (diff_bits / max(1, common))) * (1.0 - 0.04 * nb_diff)

    if bit_sim < 0.78:
        return 0.0
    return bit_sim * (1.0 - 0.12 * (h0_err + h1_err))


class IrDbFingerprintIndex:
    """Inverted bucket index over Hina Companion IR DB profile fingerprints."""

    def __init__(self, profiles: list[_IndexedProfile]) -> None:
        self._profiles = profiles
        self._buckets: dict[tuple[str, int], list[int]] = defaultdict(list)
        for idx, prof in enumerate(profiles):
            seen: set[tuple[str, int]] = set()
            for fp, _ in prof.fingerprints:
                bkey = (fp.mode, fp.nbits // 4)
                if bkey not in seen:
                    seen.add(bkey)
                    self._buckets[bkey].append(idx)

    @property
    def profile_count(self) -> int:
        return len(self._profiles)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "IrDbFingerprintIndex":
        """Construct an index from compact `fingerprints.json.gz` payload."""
        profiles: list[_IndexedProfile] = []
        raw_profiles = payload.get("profiles")
        if not isinstance(raw_profiles, list):
            return cls(profiles)

        for entry in raw_profiles:
            if not isinstance(entry, dict):
                continue
            fps: list[tuple[IrFingerprint, str]] = []
            for raw_fp in entry.get("f") or []:
                if not isinstance(raw_fp, list) or len(raw_fp) < 7:
                    continue
                try:
                    mode = str(raw_fp[0])
                    h0 = int(raw_fp[1])
                    h1 = int(raw_fp[2])
                    gap_count = int(raw_fp[3])
                    nbits = int(raw_fp[4])
                    bit_hex = str(raw_fp[5])
                    cmd_key = str(raw_fp[6])
                    bit_int = int(bit_hex, 16) if bit_hex else 0
                except (TypeError, ValueError):
                    continue
                fps.append(
                    (
                        IrFingerprint(
                            mode=mode,
                            h0=h0,
                            h1=h1,
                            gap_count=gap_count,
                            nbits=nbits,
                            bit_int=bit_int,
                        ),
                        cmd_key,
                    )
                )
            if not fps:
                continue
            raw_models = entry.get("m")
            models = tuple(str(m) for m in raw_models if isinstance(m, str) and m.strip()) if isinstance(raw_models, list) else ()
            profiles.append(
                _IndexedProfile(
                    brand_id=str(entry.get("b") or ""),
                    brand=str(entry.get("bn") or ""),
                    category=str(entry.get("c") or "other").strip().lower() or "other",
                    profile_id=str(entry.get("p") or ""),
                    models=models,
                    command_count=int(entry.get("n") or len(fps)),
                    fingerprints=tuple(fps),
                )
            )
        return cls(profiles)

    @classmethod
    def build_from_brand_payloads(cls, brand_payloads: list[dict[str, Any]]) -> tuple["IrDbFingerprintIndex", dict[str, Any]]:
        """Build an index directly from raw brand JSON payloads and return compact dict for caching."""
        raw_entries: list[dict[str, Any]] = []
        for brand_payload in brand_payloads:
            if not isinstance(brand_payload, dict):
                continue
            enc = str(brand_payload.get("encoding") or "tuya").strip().lower()
            for profile in brand_payload.get("profiles") or []:
                if not isinstance(profile, dict):
                    continue
                cmds = profile.get("commands")
                if not isinstance(cmds, dict) or not cmds:
                    continue
                unique_fps: dict[tuple[str, int, int, str], list[Any]] = {}
                for cmd_key, raw_val in cmds.items():
                    decoded = decode_any_ir_code(raw_val, integration=None if enc == "tuya" else enc)
                    if decoded is None:
                        continue
                    fp = extract_ir_fingerprint(decoded[0])
                    if fp is None:
                        continue
                    sig = (fp.mode, fp.gap_count, fp.nbits, fp.bit_hex)
                    if sig not in unique_fps:
                        unique_fps[sig] = [
                            fp.mode,
                            fp.h0,
                            fp.h1,
                            fp.gap_count,
                            fp.nbits,
                            fp.bit_hex,
                            str(cmd_key),
                        ]
                if not unique_fps:
                    continue
                models = profile.get("models")
                top_models = [str(m) for m in models[:3]] if isinstance(models, list) else []
                raw_entries.append(
                    {
                        "b": str(profile.get("brandId") or brand_payload.get("brandId") or ""),
                        "bn": str(profile.get("brand") or brand_payload.get("brand") or ""),
                        "c": str(profile.get("category") or "other"),
                        "p": str(profile.get("id") or ""),
                        "m": top_models,
                        "n": len(cmds),
                        "f": list(unique_fps.values()),
                    }
                )
        compact_payload = {"v": 1, "profiles": raw_entries}
        return cls.from_payload(compact_payload), compact_payload

    def match(
        self,
        query_fps: list[IrFingerprint],
        category: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Return top candidate IR profiles ranked by fingerprint match score."""
        if not query_fps or not self._profiles:
            return []

        clean_cat = category.strip().lower() if isinstance(category, str) and category.strip() else None
        cand_indices: set[int] = set()
        for qfp in query_fps:
            b = qfp.nbits // 4
            for db in (-1, 0, 1):
                cand_indices.update(self._buckets.get((qfp.mode, b + db), ()))

        def _score_candidates(restrict_category: str | None) -> list[tuple[float, int, int, _IndexedProfile, list[str]]]:
            ranked: list[tuple[float, int, int, _IndexedProfile, list[str]]] = []
            for ci in cand_indices:
                prof = self._profiles[ci]
                if restrict_category is not None and prof.category != restrict_category:
                    continue
                score_sum = 0.0
                matched_count = 0
                matched_keys: list[str] = []
                for qfp in query_fps:
                    best_sc = 0.0
                    best_key: str | None = None
                    for cfp, cmd_key in prof.fingerprints:
                        sc = _score_fingerprint_pair(qfp, cfp)
                        if sc > best_sc:
                            best_sc = sc
                            best_key = cmd_key
                            if best_sc > 0.99:
                                break
                    if best_sc > 0.0 and best_key is not None:
                        matched_count += 1
                        score_sum += best_sc
                        if best_key not in matched_keys:
                            matched_keys.append(best_key)
                if matched_count == 0:
                    continue
                avg_score = score_sum / len(query_fps)
                if avg_score < 0.72:
                    continue
                ranked.append((avg_score, matched_count, prof.command_count, prof, matched_keys))
            ranked.sort(key=lambda item: (round(item[0], 4), item[1], item[2]), reverse=True)
            return ranked

        results = _score_candidates(clean_cat)
        if not results and clean_cat is not None:
            results = _score_candidates(None)

        capped_limit = max(1, min(20, int(limit)))
        return [
            {
                "brand_id": prof.brand_id,
                "brand": prof.brand,
                "profile_id": prof.profile_id,
                "category": prof.category,
                "models": list(prof.models),
                "command_count": prof.command_count,
                "confidence": round(min(1.0, avg_score), 3),
                "matched_commands": matched_count,
                "total_queries": len(query_fps),
                "matched_keys": matched_keys,
            }
            for avg_score, matched_count, _, prof, matched_keys in results[:capped_limit]
        ]
