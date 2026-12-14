"""Authenticated HTTP binary file view for Hina Companion IR database."""

from __future__ import annotations

import hashlib

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

try:
    from homeassistant.components.http import KEY_HASS
except ImportError:  # pragma: no cover - legacy HA compatibility
    KEY_HASS = None  # type: ignore[assignment]

from ..const import DOMAIN, IR_DB_HTTP_VIEW_REGISTERED_KEY
from .catalog import InvalidBrandIdError, IrDbCatalog

IR_DB_BRAND_HTTP_URL = f"/api/{DOMAIN}/ir_db/brands/{{brand_id}}"


def _get_hass(request: web.Request) -> HomeAssistant | None:
    """Resolve HomeAssistant instance from request.app (KEY_HASS first, 'hass' fallback)."""
    app = getattr(request, "app", None)
    if app is None:
        return None
    hass = app.get(KEY_HASS) if KEY_HASS is not None else None
    if not isinstance(hass, HomeAssistant):
        hass = app.get("hass")
    return hass if isinstance(hass, HomeAssistant) else None


def _get_ir_db_catalog(hass: HomeAssistant) -> IrDbCatalog | None:
    """Return the active IrDbCatalog from hass.data if loaded."""
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict):
        return None
    catalog = domain_data.get("ir_db_catalog")
    return catalog if isinstance(catalog, IrDbCatalog) else None


def _etag_matches(if_none_match: str | None, sha256_hex: str) -> bool:
    """Check whether an HTTP If-None-Match header matches the given SHA-256 ETag."""
    if not if_none_match:
        return False
    target = sha256_hex.lower()
    for raw_token in if_none_match.split(","):
        token = raw_token.strip()
        if not token:
            continue
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if len(token) >= 2 and token.startswith('"') and token.endswith('"'):
            token = token[1:-1]
        if token.lower() == target:
            return True
    return False


class HinaCompanionIrDbBrandView(HomeAssistantView):
    """Stream per-brand IR database files over authenticated HTTP with ETag support."""

    url = IR_DB_BRAND_HTTP_URL
    name = f"api:{DOMAIN}:ir_db:brand"
    requires_auth = True

    async def get(
        self,
        request: web.Request,
        brand_id: str,
    ) -> web.StreamResponse:
        """Serve the requested brand's .json.gz (or .json) binary payload."""
        hass = _get_hass(request)
        catalog = _get_ir_db_catalog(hass) if hass is not None else None
        if catalog is None or hass is None:
            return web.json_response(
                {"error": "not_loaded", "message": "Hina Companion is not loaded."},
                status=503,
            )

        try:
            record = await catalog.async_get_brand_file(brand_id)
        except InvalidBrandIdError as err:
            return web.json_response(
                {"error": "invalid_brand_id", "message": str(err)},
                status=400,
            )

        if record is None:
            return web.json_response(
                {"error": "not_found", "message": f"IR brand '{brand_id}' not found."},
                status=404,
            )

        try:
            raw_bytes = await hass.async_add_executor_job(record.path.read_bytes)
        except OSError:
            return web.json_response(
                {"error": "not_found", "message": f"IR brand '{brand_id}' not found."},
                status=404,
            )

        payload_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        etag_header = f'"{payload_sha256}"'
        common_headers = {
            "ETag": etag_header,
            "X-Hina-Ir-Sha256": payload_sha256,
            "X-Hina-Ir-Gzipped": "true" if record.gzipped else "false",
            "Cache-Control": "private, no-cache, no-transform",
        }

        if _etag_matches(request.headers.get("If-None-Match"), payload_sha256):
            return web.Response(status=304, headers=common_headers)

        content_type = (
            "application/gzip" if record.gzipped else "application/json"
        )
        return web.Response(
            status=200,
            body=raw_bytes,
            content_type=content_type,
            headers=common_headers,
        )


async def async_register_ir_db_http_views(hass: HomeAssistant) -> None:
    """Register HTTP views once per Home Assistant instance."""
    if hass.data.get(IR_DB_HTTP_VIEW_REGISTERED_KEY):
        return
    http_component = getattr(hass, "http", None)
    if http_component is None:
        return
    http_component.register_view(HinaCompanionIrDbBrandView())
    hass.data[IR_DB_HTTP_VIEW_REGISTERED_KEY] = True
