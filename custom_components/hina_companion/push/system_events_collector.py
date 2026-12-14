"""System-level event collector feeding Home Assistant auth & cloud sync events into notification history."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable
import uuid

from homeassistant.core import Event, HomeAssistant, callback

from ..const import (
    DOMAIN,
    EVENT_AUTH_UPDATED,
    EVENT_HOME_CONFIG_UPDATED,
    EVENT_USER_PROFILE_UPDATED,
)
from .history_store import NotificationHistoryEntry, PushHistoryStoreManager

_LOGGER = logging.getLogger(__name__)


class SystemEventsCollector:
    """Listens to Hina Companion auth and cloud sync events for notification history."""

    def __init__(
        self,
        hass: HomeAssistant,
        history_store: PushHistoryStoreManager,
    ) -> None:
        self._hass = hass
        self._history_store = history_store
        self._unsubs: list[Callable[[], None]] = []

    def start(self) -> None:
        if self._unsubs:
            return
        bus = getattr(self._hass, "bus", None)
        if bus is None or not hasattr(bus, "async_listen"):
            return
        self._unsubs.append(bus.async_listen(EVENT_AUTH_UPDATED, self._handle_auth_updated))
        self._unsubs.append(
            bus.async_listen(EVENT_HOME_CONFIG_UPDATED, self._handle_home_config_updated)
        )
        self._unsubs.append(
            bus.async_listen(EVENT_USER_PROFILE_UPDATED, self._handle_user_profile_updated)
        )

    def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    def _schedule_task(self, coro: Any) -> None:
        create_task = getattr(self._hass, "async_create_task", None)
        if callable(create_task):
            create_task(coro)

    def _resolve_account_label(self, account_id: str | None) -> str:
        if not account_id:
            return "Thành viên"
        try:
            domain_data = (
                self._hass.data.get(DOMAIN)
                if isinstance(getattr(self._hass, "data", None), dict)
                else None
            )
            auth_mgr = domain_data.get("auth_manager") if isinstance(domain_data, dict) else None
            accounts = getattr(auth_mgr, "_accounts", None)
            if isinstance(accounts, dict):
                acc = accounts.get(account_id)
                if acc is not None:
                    name = getattr(acc, "display_name", None) or getattr(acc, "username", None)
                    if isinstance(name, str) and name.strip():
                        return name.strip()
        except Exception:
            pass
        return account_id

    @callback
    def _handle_auth_updated(self, event: Event) -> None:
        data = event.data or {}
        if not isinstance(data, dict):
            return
        action = str(data.get("action") or "").strip().lower()
        account_id = str(data.get("account_id") or "").strip()
        if not action or not account_id:
            return

        account_label = self._resolve_account_label(account_id)
        now_ms = int(time.time() * 1000)
        visibility = "admin_only" if action == "account_deleted" else "user_or_admin"
        target_user_key = f"sora:{account_id}"

        if action == "session_created":
            dev_name = str(data.get("device_name") or "Thiết bị mới").strip()
            used_otp = bool(data.get("used_otp", False))
            title = "Đăng nhập thiết bị mới"
            body = (
                f"{account_label} vừa đăng nhập trên {dev_name} bằng mã ghép nối."
                if used_otp
                else f"{account_label} vừa đăng nhập trên {dev_name}."
            )
        elif action == "permissions_updated":
            title = "Quyền truy cập phòng đã thay đổi"
            body = f"Quyền điều khiển thiết bị và phòng của {account_label} vừa được cập nhật."
        elif action == "account_disabled":
            title = "Tài khoản thành viên đã bị khóa"
            body = f"Tài khoản {account_label} đã bị tạm khóa quyền truy cập."
        elif action == "account_enabled":
            title = "Tài khoản thành viên đã được mở khóa"
            body = f"Tài khoản {account_label} đã được kích hoạt lại quyền truy cập."
        elif action == "session_revoked":
            title = "Phiên đăng nhập đã bị thu hồi"
            body = f"Một phiên đăng nhập của {account_label} đã bị thu hồi quyền truy cập."
        elif action == "account_deleted":
            title = "Tài khoản thành viên đã bị xóa"
            body = "Một tài khoản thành viên đã bị xóa khỏi hệ thống."
        else:
            return

        entry = NotificationHistoryEntry(
            event_id=f"sys_auth_{action}_{now_ms}_{uuid.uuid4().hex[:6]}",
            alert_type="auth_security",
            alert_group="security",
            error_code="auth_security",
            severity="security",
            source="ha_system",
            title=title,
            body=body,
            triggered_at_epoch_ms=now_ms,
            visibility=visibility,
            target_user_key=target_user_key,
        )
        self._schedule_task(self._history_store.async_record(entry))

    @callback
    def _handle_home_config_updated(self, event: Event) -> None:
        data = event.data or {}
        if not isinstance(data, dict):
            return
        source_dev = str(data.get("source_device_id") or "").strip().lower()
        revision = data.get("revision")
        conflict = bool(data.get("conflict", False))
        error = str(data.get("error") or "").strip()
        is_notable = source_dev == "admin_panel" or revision == 0 or conflict or bool(error)
        if not is_notable:
            return

        now_ms = int(time.time() * 1000)
        if error:
            title = "Đồng bộ cấu hình nhà gặp lỗi"
            body = f"Không thể hoàn tất đồng bộ cấu hình chung: {error}"
        elif conflict:
            title = "Xung đột phiên bản cấu hình nhà"
            body = "Cấu hình chung vừa được cập nhật đồng thời từ nhiều thiết bị."
        else:
            title = "Cấu hình nhà đã được đặt lại"
            body = "Cấu hình chung của ngôi nhà vừa được đặt lại từ bảng quản trị."

        entry = NotificationHistoryEntry(
            event_id=f"sys_sync_home_{now_ms}_{uuid.uuid4().hex[:6]}",
            alert_type="cloud_sync",
            alert_group="system",
            error_code="cloud_sync",
            severity="system",
            source="ha_system",
            title=title,
            body=body,
            triggered_at_epoch_ms=now_ms,
            visibility="admin_only",
        )
        self._schedule_task(self._history_store.async_record(entry))

    @callback
    def _handle_user_profile_updated(self, event: Event) -> None:
        data = event.data or {}
        if not isinstance(data, dict):
            return
        conflict = bool(data.get("conflict", False))
        error = str(data.get("error") or "").strip()
        revision = data.get("revision")
        source_dev = str(data.get("source_device_id") or "").strip().lower()
        if not (conflict or bool(error) or revision == 0 or source_dev == "admin_panel"):
            return

        user_key = str(data.get("user_key") or "").strip()
        now_ms = int(time.time() * 1000)
        if error:
            title = "Đồng bộ hồ sơ cá nhân gặp lỗi"
            body = f"Không thể đồng bộ thiết lập cá nhân: {error}"
        elif conflict:
            title = "Xung đột đồng bộ hồ sơ cá nhân"
            body = "Thiết lập cá nhân của bạn có thay đổi đồng thời từ thiết bị khác."
        else:
            title = "Hồ sơ đồng bộ cá nhân đã cập nhật"
            body = "Thiết lập đồng bộ cá nhân vừa được cập nhật từ hệ thống."

        entry = NotificationHistoryEntry(
            event_id=f"sys_sync_user_{now_ms}_{uuid.uuid4().hex[:6]}",
            alert_type="cloud_sync",
            alert_group="system",
            error_code="cloud_sync",
            severity="system",
            source="ha_system",
            title=title,
            body=body,
            triggered_at_epoch_ms=now_ms,
            visibility="user_or_admin",
            target_user_key=user_key,
        )
        self._schedule_task(self._history_store.async_record(entry))
