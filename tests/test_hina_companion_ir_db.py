"""Unit tests for Sora Home IR database catalog, WebSocket index, and HTTP serving."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from typing import Any

TESTS_ROOT = Path(__file__).resolve().parent
COMPONENT_ROOT = Path(__file__).resolve().parents[1]
for _path in (TESTS_ROOT, COMPONENT_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from ha_test_harness import dispatch_ws  # noqa: E402

from aiohttp import web  # noqa: E402
from homeassistant.components.http import KEY_HASS  # noqa: E402
from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402

from custom_components.hina_companion import (  # noqa: E402
    async_setup_entry,
    async_unload_entry,
)
from custom_components.hina_companion.const import DOMAIN  # noqa: E402
from custom_components.hina_companion.ir_db import HinaCompanionIrDbBrandView  # noqa: E402


def _make_request(
    hass: HomeAssistant,
    headers: dict[str, str] | None = None,
    *,
    use_legacy_key: bool = False,
) -> Any:
    """Create a minimal aiohttp Request stub bound to hass via KEY_HASS or 'hass'."""
    app_dict: dict[Any, Any] = {("hass" if use_legacy_key else KEY_HASS): hass}
    try:
        from aiohttp.test_utils import make_mocked_request  # type: ignore

        app = web.Application()
        for k, v in app_dict.items():
            app[k] = v
        return make_mocked_request("GET", "/", headers=headers, app=app)
    except Exception:
        return web.Request(app=app_dict, headers=headers or {})


class TestHinaCompanionIrDb(unittest.IsolatedAsyncioTestCase):
    """Test suite for Sora Home IR DB catalog, WS index, and HTTP view."""

    async def asyncSetUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.config_dir = Path(self._temp_dir.name)
        self.ir_db_dir = self.config_dir / "hina_companion" / "ir_db"
        self.brands_dir = self.ir_db_dir / "brands"

        self.hass = HomeAssistant(
            location_name="Nha Sora",
            instance_id="ha-instance-irdb-001",
            config_dir=self.config_dir,
        )
        self.entry = ConfigEntry(domain=DOMAIN, title="Hina Companion", data={})
        self.hass._entries.append(self.entry)
        self._msg_id = 0
        self.assertTrue(await async_setup_entry(self.hass, self.entry))
        self.view = HinaCompanionIrDbBrandView()

    async def asyncTearDown(self) -> None:
        self._temp_dir.cleanup()

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    def _write_brand_gzip(self, filename: str, payload: dict[str, Any]) -> bytes:
        self.brands_dir.mkdir(parents=True, exist_ok=True)
        raw = gzip.compress(json.dumps(payload).encode("utf-8"))
        (self.brands_dir / filename).write_bytes(raw)
        return raw

    def _write_brand_plain(self, filename: str, payload: dict[str, Any]) -> bytes:
        self.brands_dir.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(payload).encode("utf-8")
        (self.brands_dir / filename).write_bytes(raw)
        return raw

    def _write_index(self, payload: dict[str, Any]) -> None:
        self.ir_db_dir.mkdir(parents=True, exist_ok=True)
        (self.ir_db_dir / "index.json").write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )

    def _write_rf_models(self, models: list[Any]) -> None:
        self.ir_db_dir.mkdir(parents=True, exist_ok=True)
        (self.ir_db_dir / "rf_models.json").write_text(
            json.dumps({"schemaVersion": 1, "models": models}, ensure_ascii=False),
            encoding="utf-8",
        )

    async def test_info_and_index_when_missing_catalog(self) -> None:
        """Missing /config/hina_companion/ir_db/ reports available=False cleanly."""
        info_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/info"},
        )
        self.assertTrue(info_resp["success"])
        self.assertEqual(
            info_resp["result"]["capabilities"]["ir_db"],
            {
                "enabled": True,
                "schema_version": 1,
                "available": False,
                "smart_match": True,
                "brand_count": 0,
                "profile_count": 0,
                "generated_at_utc": None,
            },
        )

        index_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/ir_db/index"},
        )
        self.assertTrue(index_resp["success"])
        self.assertFalse(index_resp["result"]["available"])
        self.assertEqual(index_resp["result"]["brands"], [])
        self.assertEqual(index_resp["result"]["rf_capable_models"], [])

    async def test_no_reload_ws_command_registered(self) -> None:
        """Reload WS command must not exist because disk updates auto-invalidate."""
        resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/ir_db/reload"},
        )
        self.assertFalse(resp["success"])
        self.assertEqual(resp["error"]["code"], "unknown_command")

    async def test_index_info_windows_safe_file_and_rf_models(self) -> None:
        """Valid catalog populates info, index, sha256, aux_brand mapping, and rf_models."""
        daikin_bytes = self._write_brand_gzip(
            "daikin.json.gz",
            {"brandId": "daikin", "profiles": [{"id": "p1"}]},
        )
        aux_bytes = self._write_brand_gzip(
            "aux_brand.json.gz",
            {"brandId": "aux", "profiles": [{"id": "p2"}]},
        )
        self._write_rf_models(
            [
                {
                    "integration": "Broadlink",
                    "model_id": "0x520b",
                    "model": "RM4 pro",
                },
                {
                    "integration": "tuya_local",
                    "modelId": "ufo_r2_rf",
                    "model": "UFO-R2-RF",
                },
                "RM4-Pro",
                "RM4 pro",
                {"integration": "broadlink"},
            ]
        )
        self._write_index(
            {
                "schemaVersion": 1,
                "generatedAtUtc": "2026-11-30T07:00:00Z",
                "encoding": "tuya",
                "commandPrefix": "b64:",
                "gzipped": True,
                "stats": {
                    "brandCount": 2,
                    "profileCount": 14,
                    "commandsConverted": 500,
                    "commandsSkipped": 2,
                    "categories": {"climate": 14},
                },
                "brands": [
                    {
                        "brandId": "daikin",
                        "brand": "Daikin",
                        "file": "brands/daikin.json.gz",
                        "gzipped": True,
                        "categories": ["climate", "CLIMATE"],
                        "profileCount": 10,
                        "sizeBytes": len(daikin_bytes),
                    },
                    {
                        "brandId": "aux",
                        "brand": "AUX",
                        "file": "brands/aux_brand.json.gz",
                        "gzipped": True,
                        "categories": ["climate"],
                        "profileCount": 4,
                        "sizeBytes": len(aux_bytes),
                    },
                ],
            }
        )

        info_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/info"},
        )
        self.assertTrue(info_resp["success"])
        self.assertEqual(
            info_resp["result"]["capabilities"]["ir_db"],
            {
                "enabled": True,
                "schema_version": 1,
                "available": True,
                "smart_match": True,
                "brand_count": 2,
                "profile_count": 14,
                "generated_at_utc": "2026-11-30T07:00:00Z",
            },
        )

        index_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/ir_db/index"},
        )
        self.assertTrue(index_resp["success"])
        res = index_resp["result"]
        self.assertTrue(res["available"])
        self.assertEqual(
            res["rf_capable_models"],
            [
                {
                    "integration": "broadlink",
                    "manufacturer": None,
                    "model_id": "0x520b",
                    "model": "RM4 pro",
                },
                {
                    "integration": "tuya_local",
                    "manufacturer": None,
                    "model_id": "ufo_r2_rf",
                    "model": "UFO-R2-RF",
                },
                {
                    "integration": None,
                    "manufacturer": None,
                    "model_id": None,
                    "model": "RM4-Pro",
                },
            ],
        )
        self.assertEqual(len(res["brands"]), 2)
        self.assertEqual(
            res["brands"][0]["sha256"],
            hashlib.sha256(daikin_bytes).hexdigest(),
        )
        self.assertEqual(res["brands"][0]["categories"], ["climate"])
        self.assertEqual(res["brands"][0]["category_counts"], {"climate": 10})
        self.assertEqual(res["brands"][1]["brand_id"], "aux")
        self.assertEqual(res["brands"][1]["file"], "brands/aux_brand.json.gz")
        self.assertEqual(res["brands"][1]["category_counts"], {"climate": 4})

    async def test_multi_category_brand_computes_category_counts_from_payload(self) -> None:
        """Multi-category brand missing categoryCounts in index.json resolves exact per-category counts."""
        lg_bytes = self._write_brand_gzip(
            "lg.json.gz",
            {
                "brandId": "lg",
                "profiles": [
                    {"id": "lg_tv_1", "category": "tv"},
                    {"id": "lg_tv_2", "category": "tv"},
                    {"id": "lg_ac_1", "category": "climate"},
                    {"id": "lg_other_1", "category": "other"},
                ],
            },
        )
        self._write_index(
            {
                "schemaVersion": 1,
                "brands": [
                    {
                        "brandId": "lg",
                        "brand": "LG",
                        "file": "brands/lg.json.gz",
                        "gzipped": True,
                        "categories": ["climate", "other", "tv"],
                        "profileCount": 4,
                        "sizeBytes": len(lg_bytes),
                    }
                ],
            }
        )

        index_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/ir_db/index"},
        )
        self.assertTrue(index_resp["success"])
        lg_entry = index_resp["result"]["brands"][0]
        self.assertEqual(lg_entry["profile_count"], 4)
        self.assertEqual(
            lg_entry["category_counts"],
            {"tv": 2, "climate": 1, "other": 1},
        )

    async def test_auto_invalidation_on_disk_changes(self) -> None:
        """Replacing index.json, brand file, or rf_models.json updates output without reload."""
        v1_bytes = self._write_brand_gzip("daikin.json.gz", {"v": 1})
        self._write_rf_models(["RM4 Pro"])
        self._write_index(
            {
                "schemaVersion": 1,
                "generatedAtUtc": "2026-11-30T07:00:00Z",
                "brands": [
                    {
                        "brandId": "daikin",
                        "brand": "Daikin",
                        "file": "brands/daikin.json.gz",
                        "gzipped": True,
                        "categories": ["climate"],
                        "profileCount": 5,
                    }
                ],
            }
        )

        first = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/ir_db/index"},
        )
        self.assertEqual(
            first["result"]["brands"][0]["sha256"],
            hashlib.sha256(v1_bytes).hexdigest(),
        )
        self.assertEqual(
            first["result"]["rf_capable_models"],
            [
                {
                    "integration": None,
                    "manufacturer": None,
                    "model_id": None,
                    "model": "RM4 Pro",
                }
            ],
        )

        # Update disk files directly (longer payload guarantees size change even on coarse mtime)
        v2_bytes = self._write_brand_gzip(
            "daikin.json.gz",
            {"v": 2, "extra": "updated-payload-contents"},
        )
        self._write_rf_models(
            [
                {"integration": "broadlink", "model_id": "0x520b", "model": "RM4 pro"},
                {"integration": "tuya_local", "model_id": "s11_rf", "model": "S11+ RF"},
            ]
        )
        self._write_index(
            {
                "schemaVersion": 1,
                "generatedAtUtc": "2026-11-30T08:00:00Z",
                "brands": [
                    {
                        "brandId": "daikin",
                        "brand": "Daikin",
                        "file": "brands/daikin.json.gz",
                        "gzipped": True,
                        "categories": ["climate"],
                        "profileCount": 8,
                    }
                ],
            }
        )

        second = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/ir_db/index"},
        )
        self.assertEqual(
            second["result"]["generated_at_utc"], "2026-11-30T08:00:00Z"
        )
        self.assertEqual(second["result"]["brands"][0]["profile_count"], 8)
        self.assertEqual(
            second["result"]["brands"][0]["sha256"],
            hashlib.sha256(v2_bytes).hexdigest(),
        )
        self.assertEqual(
            second["result"]["rf_capable_models"],
            [
                {
                    "integration": "broadlink",
                    "manufacturer": None,
                    "model_id": "0x520b",
                    "model": "RM4 pro",
                },
                {
                    "integration": "tuya_local",
                    "manufacturer": None,
                    "model_id": "s11_rf",
                    "model": "S11+ RF",
                },
            ],
        )

    async def test_http_view_binary_etag_and_security(self) -> None:
        """HTTP endpoint streams raw bytes, honors If-None-Match 304, and blocks unsafe paths."""
        gz_bytes = self._write_brand_gzip("daikin.json.gz", {"brand": "Daikin"})
        plain_bytes = self._write_brand_plain("senko.json", {"brand": "Senko"})

        outside_secret = self.config_dir / "secrets.yaml"
        outside_secret.write_text("secret: true\n", encoding="utf-8")

        self._write_index(
            {
                "schemaVersion": 1,
                "generatedAtUtc": "2026-11-30T07:00:00Z",
                "brands": [
                    {
                        "brandId": "daikin",
                        "brand": "Daikin",
                        "file": "brands/daikin.json.gz",
                        "gzipped": True,
                        "categories": ["climate"],
                        "profileCount": 1,
                    },
                    {
                        "brandId": "senko",
                        "brand": "Senko",
                        "file": "brands/senko.json",
                        "gzipped": False,
                        "categories": ["fan"],
                        "profileCount": 1,
                    },
                    {
                        "brandId": "evil_escape",
                        "brand": "Evil",
                        "file": "../../secrets.yaml",
                        "gzipped": False,
                        "categories": ["other"],
                        "profileCount": 1,
                    },
                ],
            }
        )

        # Path traversal entry is excluded from index and rejected with 404
        index_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/ir_db/index"},
        )
        returned_ids = [b["brand_id"] for b in index_resp["result"]["brands"]]
        self.assertEqual(returned_ids, ["daikin", "senko"])

        escape_resp = await self.view.get(_make_request(self.hass), "evil_escape")
        self.assertEqual(escape_resp.status, 404)

        # Invalid brand_id -> 400
        bad_resp = await self.view.get(_make_request(self.hass), "../daikin")
        self.assertEqual(bad_resp.status, 400)

        # Missing brand -> 404
        missing_resp = await self.view.get(_make_request(self.hass), "unknown_brand")
        self.assertEqual(missing_resp.status, 404)

        # Valid gzipped brand -> 200 Response with raw bytes, ETag, no Content-Encoding
        daikin_sha = hashlib.sha256(gz_bytes).hexdigest()
        ok_resp = await self.view.get(_make_request(self.hass), "daikin")
        self.assertEqual(ok_resp.status, 200)
        self.assertEqual(ok_resp.headers["Content-Type"], "application/gzip")
        self.assertNotIn("Content-Encoding", ok_resp.headers)
        self.assertIn("no-transform", ok_resp.headers["Cache-Control"])
        self.assertEqual(ok_resp.headers["X-Hina-Ir-Gzipped"], "true")
        self.assertEqual(ok_resp.headers["X-Hina-Ir-Sha256"], daikin_sha)
        self.assertEqual(ok_resp.headers["ETag"], f'"{daikin_sha}"')
        self.assertEqual(ok_resp.body, gz_bytes)

        # Also works when app only exposes legacy "hass" string key
        legacy_resp = await self.view.get(
            _make_request(self.hass, use_legacy_key=True), "daikin"
        )
        self.assertEqual(legacy_resp.status, 200)
        self.assertEqual(legacy_resp.body, gz_bytes)

        # Uncompressed brand -> 200 Response with application/json & no Content-Encoding
        plain_sha = hashlib.sha256(plain_bytes).hexdigest()
        plain_resp = await self.view.get(_make_request(self.hass), "senko")
        self.assertEqual(plain_resp.status, 200)
        self.assertEqual(plain_resp.headers["Content-Type"], "application/json")
        self.assertNotIn("Content-Encoding", plain_resp.headers)
        self.assertEqual(plain_resp.headers["X-Hina-Ir-Gzipped"], "false")
        self.assertEqual(plain_resp.headers["X-Hina-Ir-Sha256"], plain_sha)
        self.assertEqual(plain_resp.body, plain_bytes)

        # Conditional ETag -> 304 Not Modified (exact, weak, and multi-tag)
        for etag_header in (
            f'"{daikin_sha}"',
            f'W/"{daikin_sha}"',
            f'"other-etag", "{daikin_sha}"',
        ):
            not_mod = await self.view.get(
                _make_request(self.hass, {"If-None-Match": etag_header}),
                "daikin",
            )
            self.assertEqual(not_mod.status, 304)

    async def test_unload_and_single_http_view_registration(self) -> None:
        """Unloading unregisters WS command and causes 503 on HTTP view; re-setup avoids duplicate view."""
        ir_views_before = [
            v for v in self.hass.http.views if getattr(v, "name", "") == "api:hina_companion:ir_db:brand"
        ]
        self.assertEqual(len(ir_views_before), 1)
        total_views_before = len(self.hass.http.views)
        await async_setup_entry(self.hass, self.entry)
        self.assertEqual(len(self.hass.http.views), total_views_before)

        await async_unload_entry(self.hass, self.entry)
        ws_resp = await dispatch_ws(
            self.hass,
            {"id": self._next_id(), "type": "hina_companion/ir_db/index"},
        )
        self.assertFalse(ws_resp["success"])
        self.assertEqual(ws_resp["error"]["code"], "unknown_command")

        http_resp = await self.view.get(_make_request(self.hass), "daikin")
        self.assertEqual(http_resp.status, 503)


if __name__ == "__main__":
    unittest.main()
