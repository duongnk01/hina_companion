"""Local IR database catalog reader with automatic mtime/size invalidation."""

from __future__ import annotations

from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import (
    BRAND_ID_PATTERN,
    IR_DB_BRANDS_DIR_NAME,
    IR_DB_DIR_NAME,
    IR_DB_FINGERPRINTS_CACHE_FILENAME,
    IR_DB_FINGERPRINTS_FILENAME,
    IR_DB_INDEX_FILENAME,
    IR_DB_RF_MODELS_FILENAME,
    IR_DB_SCHEMA_VERSION,
)
from .fingerprint import (
    IrDbFingerprintIndex,
    IrFingerprint,
    decode_any_ir_code,
    extract_ir_fingerprint,
)
from .learned_reader import async_resolve_learned_ir_codes

_HASH_CHUNK_BYTES = 65_536
_NON_ALNUM_PATTERN = re.compile(r"[^a-z0-9]+")


def _normalize_match_key(value: str | None) -> str:
    """Normalize identifier/model strings by stripping non-alphanumerics and lowercasing."""
    if not value:
        return ""
    return _NON_ALNUM_PATTERN.sub("", value.lower())


def _clean_optional_text(value: Any, *, lowercase: bool = False) -> str | None:
    """Return stripped whitespace-collapsed text or None if empty/invalid."""
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    if not cleaned:
        return None
    return cleaned.lower() if lowercase else cleaned


def _normalize_rf_model_entry(raw: Any) -> dict[str, str | None] | None:
    """Normalize an rf_models.json entry (object or shorthand string)."""
    if isinstance(raw, str):
        cleaned = _clean_optional_text(raw)
        if cleaned is None:
            return None
        return {
            "integration": None,
            "manufacturer": None,
            "model_id": None,
            "model": cleaned,
        }

    if not isinstance(raw, dict):
        return None

    integration = _clean_optional_text(raw.get("integration"), lowercase=True)
    manufacturer = _clean_optional_text(raw.get("manufacturer"))
    model_id = _clean_optional_text(
        raw.get("model_id", raw.get("modelId"))
    )
    model = _clean_optional_text(raw.get("model"))

    if model_id is None and model is None:
        return None

    return {
        "integration": integration,
        "manufacturer": manufacturer,
        "model_id": model_id,
        "model": model,
    }


class InvalidBrandIdError(ValueError):
    """Raised when a brand_id fails validation."""


@dataclass(frozen=True)
class IrDbBrandFileRecord:
    """Resolved on-disk brand IR file metadata."""

    brand_id: str
    path: Path
    gzipped: bool
    sha256: str
    size_bytes: int


def _file_signature(path: Path) -> tuple[int, int] | None:
    """Return (mtime_ns, size) if path is a regular file, else None."""
    try:
        st = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    return (st.st_mtime_ns, st.st_size)


def _compute_sha256(path: Path) -> str:
    """Stream-compute SHA-256 hex digest for a file without loading it all in RAM."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_category_counts(raw: Any) -> dict[str, int]:
    """Normalize optional per-category count map to lowercase keys and non-negative ints."""
    if not isinstance(raw, dict):
        return {}
    counts: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool):
            clean = key.strip().lower()
            if clean:
                counts[clean] = max(0, value)
    return counts


def _compute_category_counts(path: Path, gzipped: bool) -> dict[str, int]:
    """Count profiles per category directly from a brand .json.gz or .json file."""
    try:
        raw_bytes = path.read_bytes()
        if gzipped or raw_bytes[:2] == b"\x1f\x8b":
            raw_bytes = gzip.decompress(raw_bytes)
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, ValueError, EOFError):
        return {}

    profiles = parsed.get("profiles") if isinstance(parsed, dict) else None
    if not isinstance(profiles, list):
        return {}

    counts: dict[str, int] = {}
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        raw_cat = profile.get("category")
        cat = raw_cat.strip().lower() if isinstance(raw_cat, str) and raw_cat.strip() else "other"
        counts[cat] = counts.get(cat, 0) + 1
    return counts


def _normalize_categories(raw: Any) -> list[str]:
    """Normalize category list to unique lower-case strings preserving order."""
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        cleaned = item.strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def _normalize_stats(
    raw_stats: Any,
    brand_count: int,
    profile_count: int,
) -> dict[str, Any]:
    """Normalize optional stats dictionary to snake_case keys."""
    stats = raw_stats if isinstance(raw_stats, dict) else {}
    raw_categories = stats.get("categories")
    categories: dict[str, int] = {}
    if isinstance(raw_categories, dict):
        for key, value in raw_categories.items():
            if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool):
                categories[key.strip().lower()] = max(0, value)

    commands_converted = stats.get(
        "commands_converted", stats.get("commandsConverted", 0)
    )
    commands_skipped = stats.get(
        "commands_skipped", stats.get("commandsSkipped", 0)
    )
    return {
        "brand_count": brand_count,
        "profile_count": profile_count,
        "commands_converted": int(commands_converted)
        if isinstance(commands_converted, int) and not isinstance(commands_converted, bool)
        else 0,
        "commands_skipped": int(commands_skipped)
        if isinstance(commands_skipped, int) and not isinstance(commands_skipped, bool)
        else 0,
        "categories": categories,
    }


def _resolve_brand_file_path(
    ir_db_dir: Path,
    brands_dir: Path,
    rel_file: Any,
) -> Path | None:
    """Resolve a relative brand file path strictly inside brands_dir."""
    if not isinstance(rel_file, str):
        return None
    cleaned = rel_file.strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("/") or ".." in cleaned.split("/"):
        return None

    try:
        brands_root = brands_dir.resolve()
        candidate = (ir_db_dir / cleaned).resolve()
    except OSError:
        return None

    if not candidate.is_relative_to(brands_root) or candidate == brands_root:
        return None
    if not candidate.is_file():
        return None
    return candidate


class IrDbCatalog:
    """Reads and caches /config/hina_companion/ir_db/ with automatic mtime/size invalidation."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._lock = threading.Lock()
        self._index_cache: tuple[tuple[int, int], dict[str, Any]] | None = None
        self._rf_models_cache: tuple[
            tuple[int, int], list[dict[str, str | None]]
        ] | None = None
        self._sha256_cache: dict[Path, tuple[int, int, str]] = {}
        self._category_counts_cache: dict[Path, tuple[int, int, dict[str, int]]] = {}
        self._fingerprint_index_cache: tuple[tuple[Any, ...], IrDbFingerprintIndex] | None = None

    @property
    def base_dir(self) -> Path:
        """Return the base IR database directory under Home Assistant config."""
        return Path(self._hass.config.path(IR_DB_DIR_NAME))

    @staticmethod
    def validate_brand_id(brand_id: str) -> str:
        """Validate brand_id against strict safe character pattern."""
        if not isinstance(brand_id, str) or not BRAND_ID_PATTERN.fullmatch(brand_id):
            raise InvalidBrandIdError(
                "brand_id must match ^[a-z0-9_-]{1,64}$."
            )
        return brand_id

    def _get_sha256_cached(self, path: Path, sig: tuple[int, int]) -> str:
        """Return cached SHA-256 hex digest or recompute if (mtime_ns, size) changed."""
        with self._lock:
            cached = self._sha256_cache.get(path)
            if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
                return cached[2]

        digest = _compute_sha256(path)
        with self._lock:
            self._sha256_cache[path] = (sig[0], sig[1], digest)
        return digest

    def _get_category_counts_cached(
        self,
        path: Path,
        sig: tuple[int, int],
        gzipped: bool,
    ) -> dict[str, int]:
        """Return cached per-category counts or recompute from payload if file changed."""
        with self._lock:
            cached = self._category_counts_cache.get(path)
            if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
                return dict(cached[2])

        counts = _compute_category_counts(path, gzipped=gzipped)
        with self._lock:
            self._category_counts_cache[path] = (sig[0], sig[1], counts)
        return dict(counts)

    def _read_rf_models_sync(
        self, ir_db_dir: Path
    ) -> list[dict[str, str | None]]:
        """Read and cache optional rf_models.json keyed by (mtime_ns, size)."""
        rf_path = ir_db_dir / IR_DB_RF_MODELS_FILENAME
        sig = _file_signature(rf_path)
        if sig is None:
            with self._lock:
                self._rf_models_cache = None
            return []

        with self._lock:
            if self._rf_models_cache is not None and self._rf_models_cache[0] == sig:
                return [dict(item) for item in self._rf_models_cache[1]]

        try:
            raw = json.loads(rf_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

        raw_models = raw.get("models") if isinstance(raw, dict) else raw
        models: list[dict[str, str | None]] = []
        seen: set[tuple[str, str, str, str]] = set()
        if isinstance(raw_models, list):
            for item in raw_models:
                normalized = _normalize_rf_model_entry(item)
                if normalized is None:
                    continue
                dedupe_key = (
                    _normalize_match_key(normalized["integration"]),
                    _normalize_match_key(normalized["manufacturer"]),
                    _normalize_match_key(normalized["model_id"]),
                    _normalize_match_key(normalized["model"]),
                )
                if dedupe_key not in seen:
                    seen.add(dedupe_key)
                    models.append(normalized)

        with self._lock:
            self._rf_models_cache = (sig, models)
        return [dict(item) for item in models]

    def _read_raw_index_sync(self, ir_db_dir: Path) -> dict[str, Any] | None:
        """Read and cache index.json keyed by (mtime_ns, size)."""
        index_path = ir_db_dir / IR_DB_INDEX_FILENAME
        sig = _file_signature(index_path)
        if sig is None:
            with self._lock:
                self._index_cache = None
            return None

        with self._lock:
            if self._index_cache is not None and self._index_cache[0] == sig:
                return self._index_cache[1]

        try:
            parsed = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

        if not isinstance(parsed, dict):
            return None

        with self._lock:
            self._index_cache = (sig, parsed)
        return parsed

    def _build_index_sync(self) -> tuple[dict[str, Any], dict[str, IrDbBrandFileRecord]]:
        """Assemble full index payload and lookup map synchronously."""
        ir_db_dir = self.base_dir
        brands_dir = ir_db_dir / IR_DB_BRANDS_DIR_NAME
        rf_capable_models = self._read_rf_models_sync(ir_db_dir)
        raw_index = self._read_raw_index_sync(ir_db_dir)

        if raw_index is None:
            return (
                {
                    "available": False,
                    "schema_version": IR_DB_SCHEMA_VERSION,
                    "generated_at_utc": None,
                    "encoding": None,
                    "command_prefix": None,
                    "gzipped": None,
                    "stats": None,
                    "rf_capable_models": rf_capable_models,
                    "brands": [],
                },
                {},
            )

        schema_version = raw_index.get(
            "schema_version", raw_index.get("schemaVersion", IR_DB_SCHEMA_VERSION)
        )
        if not isinstance(schema_version, int) or isinstance(schema_version, bool):
            schema_version = IR_DB_SCHEMA_VERSION

        generated_at_utc = raw_index.get(
            "generated_at_utc", raw_index.get("generatedAtUtc")
        )
        if not isinstance(generated_at_utc, str):
            generated_at_utc = None

        encoding = raw_index.get("encoding")
        if not isinstance(encoding, str):
            encoding = "tuya"

        command_prefix = raw_index.get(
            "command_prefix", raw_index.get("commandPrefix", "b64:")
        )
        if not isinstance(command_prefix, str):
            command_prefix = "b64:"

        default_gzipped = raw_index.get("gzipped")
        if not isinstance(default_gzipped, bool):
            default_gzipped = True

        raw_brands = raw_index.get("brands")
        resolved_brands: list[dict[str, Any]] = []
        brand_records: dict[str, IrDbBrandFileRecord] = {}
        total_profiles = 0

        if isinstance(raw_brands, list):
            for entry in raw_brands:
                if not isinstance(entry, dict):
                    continue
                brand_id = entry.get("brand_id", entry.get("brandId"))
                if not isinstance(brand_id, str) or not BRAND_ID_PATTERN.fullmatch(brand_id):
                    continue
                if brand_id in brand_records:
                    continue

                rel_file = entry.get("file")
                resolved_path = _resolve_brand_file_path(ir_db_dir, brands_dir, rel_file)
                if resolved_path is None:
                    continue

                sig = _file_signature(resolved_path)
                if sig is None:
                    continue

                sha256_hex = self._get_sha256_cached(resolved_path, sig)
                size_bytes = sig[1]

                gzipped = entry.get("gzipped")
                if not isinstance(gzipped, bool):
                    gzipped = resolved_path.name.endswith(".gz")

                brand_name = entry.get("brand")
                if not isinstance(brand_name, str) or not brand_name.strip():
                    brand_name = brand_id

                profile_count = entry.get(
                    "profile_count", entry.get("profileCount", 0)
                )
                if not isinstance(profile_count, int) or isinstance(profile_count, bool):
                    profile_count = 0
                profile_count = max(0, profile_count)
                total_profiles += profile_count

                categories = _normalize_categories(entry.get("categories"))
                category_counts = _normalize_category_counts(
                    entry.get("category_counts", entry.get("categoryCounts"))
                )
                if not category_counts:
                    if len(categories) == 1:
                        category_counts = {categories[0]: profile_count}
                    elif categories:
                        category_counts = self._get_category_counts_cached(
                            resolved_path, sig, gzipped=gzipped
                        )
                normalized_file = str(rel_file).strip().replace("\\", "/")

                resolved_brands.append(
                    {
                        "brand_id": brand_id,
                        "brand": brand_name,
                        "file": normalized_file,
                        "gzipped": gzipped,
                        "categories": categories,
                        "category_counts": category_counts,
                        "profile_count": profile_count,
                        "size_bytes": size_bytes,
                        "sha256": sha256_hex,
                    }
                )
                brand_records[brand_id] = IrDbBrandFileRecord(
                    brand_id=brand_id,
                    path=resolved_path,
                    gzipped=gzipped,
                    sha256=sha256_hex,
                    size_bytes=size_bytes,
                )

        stats = _normalize_stats(
            raw_index.get("stats"),
            brand_count=len(resolved_brands),
            profile_count=total_profiles,
        )

        payload = {
            "available": True,
            "schema_version": schema_version,
            "generated_at_utc": generated_at_utc,
            "encoding": encoding,
            "command_prefix": command_prefix,
            "gzipped": default_gzipped,
            "stats": stats,
            "rf_capable_models": rf_capable_models,
            "brands": resolved_brands,
        }
        return payload, brand_records

    async def async_get_index_payload(self) -> dict[str, Any]:
        """Return full IR DB index payload for WebSocket response."""
        payload, _ = await self._hass.async_add_executor_job(self._build_index_sync)
        return payload

    async def async_get_capability(self) -> dict[str, Any]:
        """Return lightweight capabilities.ir_db summary for sora_home/info."""
        payload, _ = await self._hass.async_add_executor_job(self._build_index_sync)
        if not payload["available"]:
            return {
                "enabled": True,
                "schema_version": IR_DB_SCHEMA_VERSION,
                "available": False,
                "smart_match": True,
                "brand_count": 0,
                "profile_count": 0,
                "generated_at_utc": None,
            }

        stats = payload.get("stats") or {}
        return {
            "enabled": True,
            "schema_version": payload["schema_version"],
            "available": True,
            "smart_match": True,
            "brand_count": stats.get("brand_count", len(payload["brands"])),
            "profile_count": stats.get("profile_count", 0),
            "generated_at_utc": payload["generated_at_utc"],
        }

    async def async_get_brand_file(self, brand_id: str) -> IrDbBrandFileRecord | None:
        """Validate brand_id and return the resolved brand file record if available."""
        clean_id = self.validate_brand_id(brand_id)
        _, records = await self._hass.async_add_executor_job(self._build_index_sync)
        return records.get(clean_id)

    def _load_or_build_fingerprint_index_sync(self) -> IrDbFingerprintIndex | None:
        """Load precomputed `fingerprints.json.gz` or build & cache from brand files."""
        ir_db_dir = self.base_dir
        precomputed_path = ir_db_dir / IR_DB_FINGERPRINTS_FILENAME
        pre_sig = _file_signature(precomputed_path)
        if pre_sig is not None:
            cache_key = ("precomputed", precomputed_path, pre_sig[0], pre_sig[1])
            with self._lock:
                if self._fingerprint_index_cache is not None and self._fingerprint_index_cache[0] == cache_key:
                    return self._fingerprint_index_cache[1]
            try:
                raw_json = gzip.decompress(precomputed_path.read_bytes()).decode("utf-8")
                parsed = json.loads(raw_json)
                index = IrDbFingerprintIndex.from_payload(parsed)
                with self._lock:
                    self._fingerprint_index_cache = (cache_key, index)
                return index
            except (OSError, ValueError, EOFError):
                pass

        index_payload, brand_records = self._build_index_sync()
        if not index_payload.get("available") or not brand_records:
            return None

        index_path = ir_db_dir / IR_DB_INDEX_FILENAME
        index_sig = _file_signature(index_path)
        index_sha = self._get_sha256_cached(index_path, index_sig) if index_sig is not None else ""

        cache_path = ir_db_dir / IR_DB_FINGERPRINTS_CACHE_FILENAME
        cache_sig = _file_signature(cache_path)
        if cache_sig is not None:
            fallback_key = ("cached_fallback", cache_path, cache_sig[0], cache_sig[1], index_sha)
            with self._lock:
                if self._fingerprint_index_cache is not None and self._fingerprint_index_cache[0] == fallback_key:
                    return self._fingerprint_index_cache[1]
            try:
                cached_parsed = json.loads(gzip.decompress(cache_path.read_bytes()).decode("utf-8"))
                if isinstance(cached_parsed, dict) and cached_parsed.get("index_sha256") == index_sha:
                    index = IrDbFingerprintIndex.from_payload(cached_parsed)
                    with self._lock:
                        self._fingerprint_index_cache = (fallback_key, index)
                    return index
            except (OSError, ValueError, EOFError):
                pass

        brand_payloads: list[dict[str, Any]] = []
        for record in brand_records.values():
            try:
                raw_bytes = record.path.read_bytes()
                if record.gzipped or raw_bytes[:2] == b"\x1f\x8b":
                    raw_bytes = gzip.decompress(raw_bytes)
                parsed_brand = json.loads(raw_bytes.decode("utf-8"))
                if isinstance(parsed_brand, dict):
                    brand_payloads.append(parsed_brand)
            except (OSError, ValueError, EOFError):
                continue

        index, compact_payload = IrDbFingerprintIndex.build_from_brand_payloads(brand_payloads)
        compact_payload["index_sha256"] = index_sha
        try:
            tmp_path = cache_path.with_suffix(".tmp")
            tmp_path.write_bytes(
                gzip.compress(
                    json.dumps(compact_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                    compresslevel=6,
                )
            )
            tmp_path.replace(cache_path)
        except OSError:
            pass

        new_sig = _file_signature(cache_path)
        built_key = ("built_fallback", new_sig[0] if new_sig else 0, new_sig[1] if new_sig else 0, index_sha)
        with self._lock:
            self._fingerprint_index_cache = (built_key, index)
        return index

    def _match_resolved_codes_sync(
        self,
        resolved_pairs: list[tuple[str, Any]],
        integration: str | None,
        category: str | None,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int, list[str], str | None]:
        index = self._load_or_build_fingerprint_index_sync()
        if index is None:
            return [], 0, [], "ir_db_unavailable"

        query_fps: list[IrFingerprint] = []
        decode_formats: list[str] = []
        for _, raw_code in resolved_pairs:
            decoded = decode_any_ir_code(raw_code, integration=integration)
            if decoded is None:
                continue
            timings, fmt = decoded
            if fmt not in decode_formats:
                decode_formats.append(fmt)
            fp = extract_ir_fingerprint(timings)
            if fp is not None:
                query_fps.append(fp)

        if not query_fps:
            return [], 0, decode_formats, "no_decodable_ir_codes"

        matches = index.match(query_fps, category=category, limit=limit)
        reason = None if matches else "no_matching_profile"
        return matches, len(query_fps), decode_formats, reason

    async def async_match_learned_ir(
        self,
        *,
        blaster_remote_entity_id: str | None = None,
        blaster_integration: str | None = None,
        device_key: str | None = None,
        commands: list[str] | None = None,
        raw_codes: list[Any] | None = None,
        category: str | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        """Resolve learned IR waveforms and match against the IR fingerprint index."""
        t0 = time.perf_counter()
        clean_cmds = [str(c).strip() for c in (commands or []) if isinstance(c, str) and c.strip()]
        raw_list = list(raw_codes or [])

        resolved_pairs, source = await async_resolve_learned_ir_codes(
            self._hass,
            remote_entity_id=blaster_remote_entity_id,
            integration=blaster_integration,
            device_key=device_key,
            command_names=clean_cmds,
            raw_codes=raw_list,
        )
        if not resolved_pairs:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return {
                "matches": [],
                "diagnostics": {
                    "codes_resolved": 0,
                    "codes_decoded": 0,
                    "source": source,
                    "elapsed_ms": elapsed_ms,
                    "reason": "learned_codes_not_found",
                },
            }

        matches, decoded_count, decode_formats, reason = await self._hass.async_add_executor_job(
            self._match_resolved_codes_sync,
            resolved_pairs,
            blaster_integration,
            category,
            limit,
        )
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "matches": matches,
            "diagnostics": {
                "codes_resolved": len(resolved_pairs),
                "codes_decoded": decoded_count,
                "source": (
                    f"{source} ({','.join(decode_formats)})"
                    if source and decode_formats
                    else source
                ),
                "elapsed_ms": elapsed_ms,
                "reason": reason,
            },
        }
