"""HTTP view for exchanging a 6-digit Family pairing OTP for an HA token."""

from __future__ import annotations

from datetime import timedelta
import logging
import secrets
from typing import Any

from aiohttp import web

_LOGGER = logging.getLogger(__name__)

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

try:
    from homeassistant.components.http import KEY_HASS
except ImportError:  # pragma: no cover - legacy HA compatibility
    KEY_HASS = None  # type: ignore[assignment]

try:
    from homeassistant.auth.models import TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
except ImportError:  # pragma: no cover - minimal test mocks
    TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN = "long_lived_access_token"

from ..const import AUTH_OTP_HTTP_URL, DOMAIN
from ..core.storage import async_get_home_signature, get_home_name
from .store import (
    FamilyAuthStoreManager,
    InvalidOtpError,
    OtpExpiredError,
    RateLimitedError,
)


def _resolve_hass(request: web.Request) -> HomeAssistant | None:
    app = getattr(request, "app", None)
    hass = app.get(KEY_HASS) if app is not None and KEY_HASS is not None else None
    if not isinstance(hass, HomeAssistant) and app is not None:
        hass = app.get("hass")
    return hass if isinstance(hass, HomeAssistant) else None


def _select_admin_user(users: list[Any]) -> Any | None:
    active_admins = [
        u
        for u in users
        if getattr(u, "is_active", True) and getattr(u, "is_admin", False)
    ]
    if not active_admins:
        return None
    for user in active_admins:
        if getattr(user, "is_owner", False):
            return user
    return active_admins[0]


async def _async_create_ha_tokens(
    hass: HomeAssistant,
    admin_user: Any,
    device_name: str,
) -> tuple[str, str | None]:
    auth_mgr = getattr(hass, "auth", None)
    if auth_mgr is None:
        raise RuntimeError("Home Assistant auth manager unavailable")

    suffix = secrets.token_hex(3)
    client_name = f"Hina Family ({device_name or 'Device'}) [{suffix}]"
    create_rt = auth_mgr.async_create_refresh_token
    try:
        refresh_token = await create_rt(
            admin_user,
            client_name=client_name,
            token_type=TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
            access_token_expiration=timedelta(days=3650),
        )
    except TypeError:
        try:
            refresh_token = await create_rt(
                admin_user,
                client_name=client_name,
                token_type=TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
            )
        except TypeError:
            refresh_token = await create_rt(admin_user, client_name=client_name)

    access_token = auth_mgr.async_create_access_token(refresh_token)
    if hasattr(access_token, "__await__"):
        access_token = await access_token
    refresh_id = getattr(refresh_token, "id", None)
    return str(access_token), str(refresh_id) if refresh_id is not None else None


class HinaAuthExchangeOtpView(HomeAssistantView):
    """Unauthenticated HTTP endpoint to exchange a 6-digit OTP for an HA transport token."""

    url = AUTH_OTP_HTTP_URL
    name = f"api:{DOMAIN}:auth:exchange_otp"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        hass = _resolve_hass(request)
        if hass is None:
            return web.json_response(
                {"error": "server_unavailable", "message": "Home Assistant unavailable"},
                status=503,
            )

        domain_data = hass.data.get(DOMAIN)
        auth_store = (
            domain_data.get("auth_manager") if isinstance(domain_data, dict) else None
        )
        if not isinstance(auth_store, FamilyAuthStoreManager):
            return web.json_response(
                {"error": "auth_unavailable", "message": "Family auth module not initialized"},
                status=503,
            )

        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"error": "invalid_otp", "message": "Invalid JSON body"},
                status=400,
            )

        if not isinstance(body, dict):
            return web.json_response(
                {"error": "invalid_otp", "message": "JSON object expected"},
                status=400,
            )

        otp_code = str(body.get("otp", "")).strip()
        device_name = str(body.get("device_name", "SmartHome Device")).strip() or "SmartHome Device"
        remote_ip = getattr(request, "remote", None) or "unknown"

        try:
            await auth_store.async_verify_otp(otp_code, remote_ip=remote_ip, consume=False)
        except RateLimitedError as err:
            return web.json_response(
                {"error": "rate_limited", "message": str(err)},
                status=429,
            )
        except OtpExpiredError as err:
            return web.json_response(
                {"error": "otp_expired", "message": str(err)},
                status=401,
            )
        except InvalidOtpError as err:
            return web.json_response(
                {"error": "invalid_otp", "message": str(err)},
                status=400,
            )

        auth_mgr = getattr(hass, "auth", None)
        if auth_mgr is None or not hasattr(auth_mgr, "async_get_users"):
            return web.json_response(
                {"error": "admin_unavailable", "message": "No HA auth provider"},
                status=409,
            )

        try:
            users = await auth_mgr.async_get_users()
            admin_user = _select_admin_user(users)
            if admin_user is None:
                return web.json_response(
                    {"error": "admin_unavailable", "message": "No active HA admin user"},
                    status=409,
                )

            access_token, refresh_id = await _async_create_ha_tokens(
                hass, admin_user, device_name
            )
            home_signature = await async_get_home_signature(hass)
            ha_version = str(getattr(hass.config, "version", "") or "")
        except Exception:
            _LOGGER.exception("Failed to exchange verification code for HA token")
            return web.json_response(
                {"error": "internal_error", "message": "Internal authentication error"},
                status=500,
            )

        return web.json_response(
            {
                "access_token": access_token,
                "ha_refresh_token_id": refresh_id,
                "home_signature": home_signature,
                "home_name": get_home_name(hass),
                "ha_version": ha_version,
            },
            status=200,
        )
