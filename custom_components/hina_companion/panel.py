"""Unified sidebar panel registration and frontend asset view for Hina Companion."""

from __future__ import annotations

import hashlib
from pathlib import Path

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

try:
    from homeassistant.components.http import KEY_HASS
except ImportError:  # pragma: no cover - legacy HA compatibility
    KEY_HASS = None  # type: ignore[assignment]

from .const import (
    DOMAIN,
    PANEL_ASSET_URL,
    PANEL_HTTP_VIEW_REGISTERED_KEY,
    PANEL_SIDEBAR_ICON,
    PANEL_SIDEBAR_TITLE,
    PANEL_URL_PATH,
    PANEL_WEBCOMPONENT_NAME,
    VERSION,
)

_FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"
_PANEL_JS_PATH = _FRONTEND_DIR / "hina-companion-panel.js"


def _compute_panel_asset_hash() -> str:
    """Return a short SHA-256 digest of the panel JS file for cache-busting."""
    if not _PANEL_JS_PATH.is_file():
        return "missing"
    return hashlib.sha256(_PANEL_JS_PATH.read_bytes()).hexdigest()[:12]


class HinaCompanionPanelAssetView(HomeAssistantView):
    """Serve the Hina Companion admin panel Web Component JavaScript bundle."""

    url = PANEL_ASSET_URL
    name = f"api:{DOMAIN}:panel_js"
    requires_auth = False

    async def get(self, request: web.Request) -> web.StreamResponse:
        """Return the Hina Companion panel JavaScript module."""
        if not _PANEL_JS_PATH.is_file():
            return web.Response(
                status=404,
                text="Hina Companion panel asset not found.",
                content_type="text/plain",
            )

        app = getattr(request, "app", None)
        hass = (
            app.get(KEY_HASS) if app is not None and KEY_HASS is not None else None
        )
        if not isinstance(hass, HomeAssistant) and app is not None:
            hass = app.get("hass")

        if isinstance(hass, HomeAssistant):
            content = await hass.async_add_executor_job(
                _PANEL_JS_PATH.read_text, "utf-8"
            )
        else:
            content = _PANEL_JS_PATH.read_text(encoding="utf-8")

        return web.Response(
            status=200,
            text=content,
            content_type="application/javascript",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )


async def async_register_companion_panel(hass: HomeAssistant) -> None:
    """Register the Hina Companion panel HTTP asset view and HA sidebar panel."""
    if not hass.data.get(PANEL_HTTP_VIEW_REGISTERED_KEY):
        http_component = getattr(hass, "http", None)
        if http_component is not None:
            http_component.register_view(HinaCompanionPanelAssetView())
            hass.data[PANEL_HTTP_VIEW_REGISTERED_KEY] = True

    try:
        from homeassistant.components import panel_custom
    except ImportError:
        return

    exec_job = getattr(hass, "async_add_executor_job", None)
    if callable(exec_job):
        asset_hash = await exec_job(_compute_panel_asset_hash)
    else:
        asset_hash = _compute_panel_asset_hash()

    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name=PANEL_WEBCOMPONENT_NAME,
        sidebar_title=PANEL_SIDEBAR_TITLE,
        sidebar_icon=PANEL_SIDEBAR_ICON,
        module_url=f"{PANEL_ASSET_URL}?v={VERSION}-{asset_hash}",
        require_admin=True,
        config={
            "domain": DOMAIN,
            "brand_title": PANEL_SIDEBAR_TITLE,
        },
    )


async def async_unregister_companion_panel(hass: HomeAssistant) -> None:
    """Remove the Hina Companion sidebar panel when unloading."""
    try:
        from homeassistant.components import frontend
    except ImportError:
        return

    remove_fn = getattr(frontend, "async_remove_panel", None)
    if callable(remove_fn):
        remove_fn(hass, PANEL_URL_PATH)
