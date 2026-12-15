"""Authenticated HTTP endpoint for background mobile tracker location updates."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

try:
    from homeassistant.components.http import KEY_HASS
except ImportError:  # pragma: no cover
    KEY_HASS = None  # type: ignore[assignment]

from ..auth.store import AccountDisabledError, FamilyAuthStoreManager, InvalidFamilyTokenError
from ..const import DOMAIN, MOBILE_TRACKER_HTTP_UPDATE_URL
from .models import MobileTrackerValidationError
from .store import MobileTrackerStoreManager


def _resolve_hass(request: web.Request) -> HomeAssistant | None:
    app = getattr(request, "app", None)
    hass = app.get(KEY_HASS) if app is not None and KEY_HASS is not None else None
    if not isinstance(hass, HomeAssistant) and app is not None:
        hass = app.get("hass")
    return hass if isinstance(hass, HomeAssistant) else None


class HinaMobileTrackerUpdateView(HomeAssistantView):
    """Authenticated HTTP POST endpoint `/api/{domain}/tracker/update` for background updates."""

    url = MOBILE_TRACKER_HTTP_UPDATE_URL
    name = f"api:{DOMAIN}:tracker:update"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass = _resolve_hass(request)
        if hass is None:
            return web.json_response(
                {"error": "server_unavailable", "message": "Home Assistant unavailable"},
                status=503,
            )

        domain_data = hass.data.get(DOMAIN)
        mgr = (
            domain_data.get("mobile_tracker_manager")
            if isinstance(domain_data, dict)
            else None
        )
        if not isinstance(mgr, MobileTrackerStoreManager):
            return web.json_response(
                {"error": "not_loaded", "message": "Mobile tracker module is not loaded."},
                status=503,
            )

        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"error": "invalid_payload", "message": "Invalid JSON body"},
                status=400,
            )

        if not isinstance(body, dict) or not isinstance(body.get("device_id"), str):
            return web.json_response(
                {"error": "invalid_payload", "message": "device_id is required"},
                status=400,
            )

        raw_token = body.get("family_token") or body.get("sora_token")
        caller_account_id: str | None = None
        caller_is_admin = True
        if isinstance(raw_token, str) and raw_token.strip():
            auth_mgr = (
                domain_data.get("auth_manager") if isinstance(domain_data, dict) else None
            )
            if not isinstance(auth_mgr, FamilyAuthStoreManager):
                return web.json_response(
                    {"error": "not_loaded", "message": "Family auth module is not loaded."},
                    status=503,
                )
            try:
                me = await auth_mgr.async_get_me(raw_token.strip())
            except (InvalidFamilyTokenError, AccountDisabledError) as err:
                return web.json_response(
                    {"error": "invalid_sora_token", "message": str(err)},
                    status=401,
                )
            caller_account_id = (me.get("account") or {}).get("account_id")
            caller_is_admin = False
        else:
            ha_user = request.get("hass_user")
            if ha_user is not None and not getattr(ha_user, "is_admin", True):
                caller_is_admin = False

        existing = mgr.get_device(body["device_id"])
        if existing is not None and not caller_is_admin:
            if caller_account_id and existing.sora_account_id != caller_account_id:
                return web.json_response(
                    {"error": "forbidden", "message": "Cannot update another user's tracker."},
                    status=403,
                )

        try:
            summary = await mgr.async_update_location(
                device_id=body["device_id"],
                latitude=body.get("latitude"),
                longitude=body.get("longitude"),
                gps_accuracy=body.get("gps_accuracy"),
                battery_level=body.get("battery_level"),
                is_charging=body.get("is_charging"),
                wifi_ssid=body.get("wifi_ssid"),
                location_name=body.get("location_name"),
                speed=body.get("speed"),
                course=body.get("course"),
                altitude=body.get("altitude"),
                device_name=body.get("device_name"),
                app_version=body.get("app_version"),
            )
        except MobileTrackerValidationError as err:
            return web.json_response(
                {"error": "invalid_payload", "message": str(err)},
                status=400,
            )

        return web.json_response(
            {
                "updated": True,
                "device_id": summary["device_id"],
                "ha_device_id": summary.get("ha_device_id"),
                "entity_id": summary.get("entity_id"),
                "updated_at": summary.get("updated_at", 0),
            },
            status=200,
        )
