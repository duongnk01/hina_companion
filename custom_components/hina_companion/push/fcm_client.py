"""Async Firebase Cloud Messaging (FCM) HTTP v1 client using core HA dependencies."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import json
import logging
import time
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from homeassistant.core import HomeAssistant

from .models import FcmServiceAccountConfig

_LOGGER = logging.getLogger(__name__)

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
FCM_SEND_URL_TEMPLATE = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
TOKEN_REFRESH_MARGIN_SECONDS = 300


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def build_google_jwt_assertion(
    config: FcmServiceAccountConfig,
    *,
    now_seconds: int | None = None,
) -> str:
    """Build an RS256-signed JWT assertion for Google OAuth2 token exchange."""
    iat = int(now_seconds if now_seconds is not None else time.time())
    exp = iat + 3600
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": config.client_email,
        "scope": FCM_SCOPE,
        "aud": config.token_uri,
        "iat": iat,
        "exp": exp,
    }
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url(json.dumps(claims, separators=(',', ':')).encode('utf-8'))}"
    )

    private_key = serialization.load_pem_private_key(
        config.private_key.encode("utf-8"),
        password=None,
    )
    signature = private_key.sign(  # type: ignore[union-attr]
        signing_input.encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    return f"{signing_input}.{_b64url(signature)}"


@dataclass(slots=True)
class FcmSendResult:
    """Result of a single FCM HTTP v1 delivery attempt."""

    success: bool
    message_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    should_remove_token: bool = False


class FcmHttpV1Client:
    """Lightweight OAuth2 + FCM HTTP v1 sender using aiohttp & cryptography."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._token_lock = asyncio.Lock()
        self._cached_access_token: str | None = None
        self._cached_project_id: str | None = None
        self._cached_expires_at: float = 0.0

    def invalidate_token_cache(self) -> None:
        self._cached_access_token = None
        self._cached_project_id = None
        self._cached_expires_at = 0.0

    def _get_session(self) -> Any:
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        return async_get_clientsession(self._hass)

    async def async_verify_credentials(
        self,
        config: FcmServiceAccountConfig,
    ) -> None:
        """Verify service account credentials by requesting an OAuth2 token."""
        self.invalidate_token_cache()
        await self._async_get_access_token(config, force_refresh=True)

    async def _async_get_access_token(
        self,
        config: FcmServiceAccountConfig,
        *,
        force_refresh: bool = False,
    ) -> str:
        now = time.time()
        if (
            not force_refresh
            and self._cached_access_token
            and self._cached_project_id == config.project_id
            and now < (self._cached_expires_at - TOKEN_REFRESH_MARGIN_SECONDS)
        ):
            return self._cached_access_token

        async with self._token_lock:
            now = time.time()
            if (
                not force_refresh
                and self._cached_access_token
                and self._cached_project_id == config.project_id
                and now < (self._cached_expires_at - TOKEN_REFRESH_MARGIN_SECONDS)
            ):
                return self._cached_access_token

            assertion = build_google_jwt_assertion(config, now_seconds=int(now))
            session = self._get_session()
            async with session.post(
                config.token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
                timeout=15,
            ) as resp:
                body_text = await resp.text()
                if resp.status >= 400:
                    raise RuntimeError(
                        f"Google OAuth2 token error (HTTP {resp.status}): {body_text[:280]}"
                    )
                payload = json.loads(body_text)
                access_token = str(payload.get("access_token") or "").strip()
                expires_in = int(payload.get("expires_in") or 3600)
                if not access_token:
                    raise RuntimeError("Google OAuth2 response missing access_token.")

                self._cached_access_token = access_token
                self._cached_project_id = config.project_id
                self._cached_expires_at = now + expires_in
                return access_token

    async def async_send_data_message(
        self,
        config: FcmServiceAccountConfig,
        *,
        fcm_token: str,
        data: dict[str, Any],
        high_priority: bool = True,
        ttl_seconds: int = 300,
    ) -> FcmSendResult:
        """Send a data-only FCM HTTP v1 message to one Android registration token."""
        clean_token = (fcm_token or "").strip()
        if not clean_token:
            return FcmSendResult(
                success=False,
                error_code="MISSING_TOKEN",
                error_message="Device has no FCM token.",
            )

        str_data = {
            str(k): ("" if v is None else str(v))
            for k, v in data.items()
        }
        payload = {
            "message": {
                "token": clean_token,
                "android": {
                    "priority": "HIGH" if high_priority else "NORMAL",
                    "ttl": f"{max(30, int(ttl_seconds))}s",
                },
                "data": str_data,
            }
        }
        url = FCM_SEND_URL_TEMPLATE.format(project_id=config.project_id)

        for attempt in range(2):
            try:
                access_token = await self._async_get_access_token(
                    config, force_refresh=(attempt == 1)
                )
            except Exception as err:
                _LOGGER.warning("Failed to acquire FCM OAuth2 token: %s", err)
                return FcmSendResult(
                    success=False,
                    error_code="OAUTH_ERROR",
                    error_message=str(err),
                )

            try:
                session = self._get_session()
                async with session.post(
                    url,
                    json=payload,
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=15,
                ) as resp:
                    text = await resp.text()
                    if resp.status == 401 and attempt == 0:
                        self.invalidate_token_cache()
                        continue

                    if 200 <= resp.status < 300:
                        resp_json = json.loads(text) if text else {}
                        return FcmSendResult(
                            success=True,
                            message_id=resp_json.get("name"),
                        )

                    err_code, err_msg, remove_token = _parse_fcm_error(resp.status, text)
                    return FcmSendResult(
                        success=False,
                        error_code=err_code,
                        error_message=err_msg,
                        should_remove_token=remove_token,
                    )
            except Exception as err:
                _LOGGER.warning("FCM HTTP request failed: %s", err)
                return FcmSendResult(
                    success=False,
                    error_code="NETWORK_ERROR",
                    error_message=str(err),
                )

        return FcmSendResult(
            success=False,
            error_code="OAUTH_RETRY_EXHAUSTED",
            error_message="Failed to authenticate with FCM.",
        )


def _parse_fcm_error(status: int, raw_text: str) -> tuple[str, str, bool]:
    """Extract FCM HTTP v1 error code and whether the token is permanently invalid."""
    try:
        parsed = json.loads(raw_text) if raw_text else {}
    except json.JSONDecodeError:
        return f"HTTP_{status}", raw_text[:280], False

    err_obj = parsed.get("error") if isinstance(parsed, dict) else None
    if not isinstance(err_obj, dict):
        return f"HTTP_{status}", raw_text[:280], False

    message = str(err_obj.get("message") or f"HTTP {status}")
    err_code = str(err_obj.get("status") or f"HTTP_{status}")
    details = err_obj.get("details")
    if isinstance(details, list):
        for item in details:
            if isinstance(item, dict) and item.get("errorCode"):
                err_code = str(item["errorCode"])
                break

    should_remove = err_code in {"UNREGISTERED", "SENDER_ID_MISMATCH"} or (
        err_code == "INVALID_ARGUMENT" and "registration token" in message.lower()
    )
    return err_code, message, should_remove
