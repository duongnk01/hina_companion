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
APPLE_PLATFORMS = frozenset({"ios", "apple", "ipados", "tvos", "macos"})

_APNS_TITLES_VI: dict[str, str] = {
    "siren": "Còi báo động đang kích hoạt",
    "smoke": "Phát hiện khói",
    "gas": "Phát hiện rò rỉ gas",
    "co": "Phát hiện khí CO",
    "water_leak": "Phát hiện rò rỉ nước",
    "overload": "Cảnh báo quá tải điện",
    "water_heater_fault": "Lỗi bình nóng lạnh",
    "valve_fault": "Lỗi van nước",
    "water_level_overflow": "Cảnh báo tràn bồn nước",
    "door": "Cửa mở bất thường",
    "tamper": "Cảnh báo cạy mở thiết bị",
    "vibration": "Phát hiện rung chấn",
    "human_detected": "Phát hiện có người",
    "tracker_zone": "Cập nhật vị trí thiết bị",
    "doorbell_ring": "Có khách bấm chuông cửa",
    "temp": "Nhiệt độ vượt ngưỡng",
    "humidity": "Độ ẩm vượt ngưỡng",
    "air_quality": "Chất lượng không khí kém",
    "air_filter": "Cần kiểm tra màng lọc",
    "water_full": "Khay nước đã đầy",
    "water_empty": "Hết nước trong khay",
    "water_level_low": "Mực nước xuống thấp",
    "soil_moisture_low": "Độ ẩm đất xuống thấp",
    "soil_moisture_high": "Độ ẩm đất quá cao",
    "firmware_update": "Có bản cập nhật Firmware",
    "control_failed": "Điều khiển thiết bị thất bại",
    "device_offline": "Thiết bị mất kết nối",
    "battery_low": "Pin thiết bị yếu",
    "vacuum_error": "Robot hút bụi gặp lỗi",
    "vacuum_consumable": "Cần vệ sinh / thay phụ kiện robot",
    "vacuum_dock_maintenance": "Trạm robot hút bụi cần bảo trì",
    "printer_3d_finished": "Máy in 3D đã hoàn tất",
    "printer_3d_error": "Máy in 3D gặp lỗi",
    "printer_3d_ams_humidity": "Độ ẩm hộp AMS tăng cao",
    "test": "Thông báo thử nghiệm",
    "custom": "Thông báo từ nhà thông minh",
}

_APNS_TITLES_EN: dict[str, str] = {
    "siren": "Siren Triggered",
    "smoke": "Smoke Detected",
    "gas": "Gas Leak Detected",
    "co": "Carbon Monoxide Detected",
    "water_leak": "Water Leak Detected",
    "overload": "Power Overload Alert",
    "water_heater_fault": "Water Heater Fault",
    "valve_fault": "Water Valve Fault",
    "water_level_overflow": "Water Tank Overflow",
    "door": "Door Open Alert",
    "tamper": "Tamper Alert",
    "vibration": "Vibration Detected",
    "human_detected": "Person Detected",
    "tracker_zone": "Tracker Zone Update",
    "doorbell_ring": "Doorbell Ringing",
    "temp": "Temperature Threshold Alert",
    "humidity": "Humidity Threshold Alert",
    "air_quality": "Poor Air Quality",
    "air_filter": "Air Filter Maintenance",
    "water_full": "Water Tank Full",
    "water_empty": "Water Tank Empty",
    "water_level_low": "Water Level Low",
    "soil_moisture_low": "Soil Moisture Low",
    "soil_moisture_high": "Soil Moisture High",
    "firmware_update": "Firmware Update Available",
    "control_failed": "Device Control Failed",
    "device_offline": "Device Offline",
    "battery_low": "Low Battery Alert",
    "vacuum_error": "Robot Vacuum Error",
    "vacuum_consumable": "Robot Vacuum Consumable Maintenance",
    "vacuum_dock_maintenance": "Robot Vacuum Dock Maintenance",
    "printer_3d_finished": "3D Print Finished",
    "printer_3d_error": "3D Printer Error",
    "printer_3d_ams_humidity": "AMS Humidity High",
    "test": "Test Notification",
    "custom": "SmartHome Notification",
}


def build_apns_fallback_alert(
    data: dict[str, str],
    *,
    locale: str = "vi",
) -> tuple[str, str]:
    """Build localized fallback APNs `(title, body)` from Schema v2 data payload."""
    is_en = (locale or "vi").strip().lower().startswith("en")
    titles = _APNS_TITLES_EN if is_en else _APNS_TITLES_VI
    err_code = str(data.get("error_code") or data.get("alert_type") or "custom").strip().lower()
    default_title = titles.get(err_code) or err_code.replace("_", " ").title() or (
        "SmartHome Alert" if is_en else "Cảnh báo nhà thông minh"
    )

    device_name = str(data.get("device_name") or "").strip()
    room_name = str(data.get("room_name") or "").strip()
    metric_val = str(data.get("metric_value") or "").strip()
    metric_unit = str(data.get("metric_unit") or "").strip()

    parts = [p for p in (device_name, room_name) if p]
    if metric_val:
        parts.append(f"{metric_val}{(' ' + metric_unit) if metric_unit else ''}".strip())
    default_body = " • ".join(parts) if parts else (
        "SmartHome Alert" if is_en else "Cảnh báo thiết bị"
    )

    custom_title = str(data.get("custom_title") or "").strip()
    custom_body = str(data.get("custom_body") or "").strip()
    if custom_title or custom_body:
        return (custom_title or default_title, custom_body or default_body)

    if data.get("is_test") == "true" or err_code == "test":
        test_title = device_name or "Hina Companion"
        test_body = (
            "Test push notification succeeded."
            if is_en
            else "Thông báo đẩy thử nghiệm thành công."
        )
        return test_title, test_body

    if err_code == "tracker_zone":
        err_detail = str(data.get("error_detail") or data.get("safety_kind") or "").strip().lower()
        label = device_name or ("Member" if is_en else "Thành viên")
        if err_detail == "member_arrive_home":
            return (
                (f"{label} arrived home", f"{label} just arrived home.")
                if is_en
                else (f"{label} đã về nhà", f"{label} vừa về đến nhà.")
            )
        if err_detail == "member_leave_home":
            return (
                (f"{label} left home", f"{label} just left home.")
                if is_en
                else (f"{label} đã rời khỏi nhà", f"{label} vừa rời khỏi nhà.")
            )
        if err_detail == "member_other_zone":
            zone = metric_val or ("away" if is_en else "ngoài nhà")
            return (
                (f"{label} arrived at {zone}", f"{label} entered {zone}.")
                if is_en
                else (f"{label} đã đến {zone}", f"{label} vừa đi vào khu vực {zone}.")
            )

    return default_title, default_body


def build_fcm_v1_payload(
    *,
    fcm_token: str,
    data: dict[str, Any],
    high_priority: bool = True,
    ttl_seconds: int = 300,
    platform: str = "android",
    locale: str = "vi",
    apns_title: str | None = None,
    apns_body: str | None = None,
    now_seconds: int | None = None,
) -> dict[str, Any]:
    """Assemble FCM HTTP v1 payload with Android config and optional Apple APNs block."""
    clean_token = (fcm_token or "").strip()
    effective_ttl = max(30, int(ttl_seconds))
    str_data = {
        str(k): ("" if v is None else str(v))
        for k, v in data.items()
    }
    message: dict[str, Any] = {
        "token": clean_token,
        "android": {
            "priority": "HIGH" if high_priority else "NORMAL",
            "ttl": f"{effective_ttl}s",
        },
        "data": str_data,
    }
    if (platform or "android").strip().lower() in APPLE_PLATFORMS:
        now_sec = int(now_seconds if now_seconds is not None else time.time())
        fb_title, fb_body = build_apns_fallback_alert(str_data, locale=locale)
        resolved_title = (apns_title or "").strip() or fb_title
        resolved_body = (apns_body or "").strip() or fb_body
        severity = str_data.get("severity", "").strip().lower()
        alert_group = str_data.get("alert_group", "").strip().lower()
        action_kind = str_data.get("action_kind", "").strip()
        is_urgent = (
            bool(high_priority)
            or severity in {"critical", "security"}
            or alert_group == "safety"
        )
        aps: dict[str, Any] = {
            "alert": {
                "title": resolved_title,
                "body": resolved_body,
            },
            "sound": "default",
            "mutable-content": 1,
            "content-available": 1,
            "interruption-level": "time-sensitive" if is_urgent else "active",
        }
        if alert_group:
            aps["thread-id"] = alert_group
        if action_kind:
            aps["category"] = action_kind
        message["apns"] = {
            "headers": {
                "apns-push-type": "alert",
                "apns-priority": "10" if is_urgent else "5",
                "apns-expiration": str(now_sec + effective_ttl),
            },
            "payload": {"aps": aps},
        }
    return {"message": message}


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
        platform: str = "android",
        locale: str = "vi",
        apns_title: str | None = None,
        apns_body: str | None = None,
    ) -> FcmSendResult:
        """Send a Schema v2 FCM HTTP v1 message to Android or Apple registration token."""
        clean_token = (fcm_token or "").strip()
        if not clean_token:
            return FcmSendResult(
                success=False,
                error_code="MISSING_TOKEN",
                error_message="Device has no FCM token.",
            )

        payload = build_fcm_v1_payload(
            fcm_token=clean_token,
            data=data,
            high_priority=high_priority,
            ttl_seconds=ttl_seconds,
            platform=platform,
            locale=locale,
            apns_title=apns_title,
            apns_body=apns_body,
        )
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
