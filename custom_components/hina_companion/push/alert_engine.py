"""Realtime Home Assistant state alert evaluator & FCM dispatcher."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import math
import re
import time
import uuid
from typing import Any, Callable

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.event import async_call_later, async_track_time_change
try:
    from homeassistant.util import dt as dt_util
except ImportError:  # pragma: no cover - fallback when minimal HA stubs lack util.dt
    dt_util = None  # type: ignore[assignment]

from ..const import (
    DOMAIN,
    EVENT_AUTH_UPDATED,
    PANEL_SIDEBAR_TITLE,
    PUSH_BATTERY_LOW_THRESHOLD,
    PUSH_BATTERY_RECOVERY_HYSTERESIS,
    PUSH_CONTROL_FAILURE_MANUAL_DEDUP_SECONDS,
    PUSH_CONTROL_FAILURE_SCENARIO_DEDUP_SECONDS,
    PUSH_CONTROL_FAILURE_VALID_KINDS,
    PUSH_CONTROL_FAILURE_VALID_REASONS,
    PUSH_ERROR_WEATHER_ADVISORY,
    PUSH_GROUP_ASSISTANT,
    PUSH_GROUP_ENVIRONMENT,
    PUSH_GROUP_MAINTENANCE,
    PUSH_GROUP_SAFETY,
    PUSH_GROUP_SECURITY,
    PUSH_GROUP_SYSTEM,
    PUSH_MANDATORY_GROUPS,
    PUSH_OFFLINE_BATCH_MIN_DEVICES,
    PUSH_OFFLINE_BATCH_WINDOW_SECONDS,
    PUSH_OFFLINE_STARTUP_GRACE_SECONDS,
    PUSH_SCOPE_ALL_USERS,
    PUSH_SCOPE_ROOM_SCOPED,
    PUSH_SOIL_MOISTURE_RECOVERY_HYSTERESIS,
    PUSH_SOIL_OVERWATERED_DELAY_MINUTES,
    PUSH_VACUUM_CONSUMABLE_LOW_THRESHOLD,
    PUSH_VACUUM_CONSUMABLE_RECOVERY_HYSTERESIS,
    PUSH_WATER_LEVEL_RECOVERY_HYSTERESIS,
    PUSH_WEATHER_ADVISORY_COLLAPSE_KEY,
    PUSH_WEATHER_ADVISORY_HOUR,
    PUSH_WEATHER_ADVISORY_MINUTE,
    PUSH_WEATHER_ADVISORY_TTL_SECONDS,
    UNASSIGNED_AREA_ID,
)
from .control_failure_monitor import sanitize_entity_name
from .fcm_client import FcmHttpV1Client, FcmSendResult
from .history_store import NotificationHistoryEntry, PushHistoryStoreManager
from .models import (
    RegisteredPushDevice,
    build_push_user_key,
    canonicalize_error_code,
    error_code_to_group,
)
from .store import PushStoreManager

_LOGGER = logging.getLogger(__name__)


def _has_override_type_label(labels: Any, type_slug: str) -> bool:
    """Return True if any HA label matches `<namespace>_type_<slug>` or `<namespace>:type:<slug>`."""
    if not labels:
        return False
    clean_slug = type_slug.strip().lower()
    if not clean_slug:
        return False
    underscore_suffix = f"_type_{clean_slug}"
    colon_suffix = f":type:{clean_slug}"
    for raw_label in labels:
        if not isinstance(raw_label, str):
            continue
        clean = raw_label.strip().lower()
        if clean.endswith(underscore_suffix) or clean.endswith(colon_suffix):
            return True
    return False

_SAFETY_CLASS_TO_ERROR_CODE: dict[str, str] = {
    "smoke": "smoke",
    "gas": "gas",
    "carbon_monoxide": "co",
    "moisture": "water_leak",
    "water": "water_leak",
}
SAFETY_DEVICE_CLASSES = frozenset(_SAFETY_CLASS_TO_ERROR_CODE.keys())
DOOR_DEVICE_CLASSES = frozenset({"door", "window", "opening", "garage_door"})
METER_DEVICE_CLASSES = frozenset({"current", "power", "voltage", "energy"})
FIRMWARE_EXCLUDED_PLATFORMS = frozenset({"hassio", "hacs", "supervisor", "homeassistant"})
WATER_FULL_TOKENS = ("tank_full", "water_tank", "water_full", "bucket_full")
WATER_EMPTY_TOKENS = ("water_empty", "tank_empty", "water_shortage", "no_water", "lack_water")
TAMPER_TOKENS = ("tamper", "pry")
TAMPER_SWITCH_TOKENS = ("tamper_alarm", "tamper_alert", "anti_tamper")
VIBRATION_TOKENS = ("vibration", "glass_break", "glassbreak", "shock")
WATER_HEATER_FAULT_TOKENS = ("fault", "error", "overheat", "dry_burn", "alarm", "problem")
VALVE_FAULT_TOKENS = ("jam", "stuck", "ket_van", "obstruction", "fault", "error", "problem")
VACUUM_DOCK_TOKENS = ("dock", "base_station")
VACUUM_FAULT_TOKENS = ("problem", "error", "fault")
VACUUM_DOCK_WATER_SHORTAGE_TOKENS = (
    "water_shortage",
    "clean_water_empty",
    "clean_water_tank",
    "water_tank_empty",
)
VACUUM_DOCK_DIRTY_WATER_TOKENS = ("dirty_water_full", "dirty_water", "waste_water")
VACUUM_DOCK_DUST_BAG_TOKENS = ("dust_bag_full", "dust_bag", "dustbin_full")
VACUUM_DOCK_MAINTENANCE_ACTIVE_STATES = frozenset({"on", "problem", "active", "full", "empty"})
VACUUM_CONSUMABLE_LIFE_MARKERS = (
    "left",
    "remaining",
    "life",
    "dirty",
    "time",
    "brush",
    "filter",
    "hepa",
)
VACUUM_CONSUMABLE_MAX_HOURS: dict[str, float] = {
    "main_brush": 300.0,
    "side_brush": 200.0,
    "filter": 150.0,
    "sensor": 30.0,
    "mop": 100.0,
}
VACUUM_CLEAN_STATES = frozenset({"", "none", "no_error", "ok", "normal", "0", "unknown", "unavailable"})
DOORBELL_TOKENS = ("doorbell", "door_bell", "chuong_cua", "chuong cua", "chuông cửa")
CHIME_TOKENS = ("chime", "ding_dong", "dingdong", "loa_chuong", "loa chuông")
DOORBELL_ALARM_EXCLUSION_TOKENS = ("alarm", "strobe", "coi_hu", "còi hú", "bao_dong", "báo động")
PUSH_DOORBELL_MAX_COOLDOWN_SECONDS = 10

EXCLUDED_HEALTH_PLATFORMS: frozenset[str] = frozenset(
    {
        "mobile_app",
        "hassio",
        "systemmonitor",
        "glances",
        "bluetooth_tracker",
        "device_tracker",
        "person",
        "sun",
        "weather",
        "workday",
        "browser_mod",
        "asuswrt",
        "unifi",
        "synology_dsm",
        "nut",
        "apcupsd",
        "octoprint",
        "cups",
        "ipp",
    }
)
HUB_TOKENS = (
    "hub",
    "gateway",
    "bridge",
    "coordinator",
    "dongle",
    "zbdongle",
    "slzb",
    "skyconnect",
    "conbee",
    "ble_proxy",
    "bluetooth_proxy",
    "bt_proxy",
    "ir_blaster",
    "broadlink",
    "zigbee",
)

DEFAULT_TEMP_MIN = 18.0
DEFAULT_TEMP_MAX = 30.0
DEFAULT_HUMIDITY_MIN = 40.0
DEFAULT_HUMIDITY_MAX = 70.0
DEFAULT_OUTLET_MAX_CURRENT = 10.0
DEFAULT_DOOR_TIMEOUT_MINUTES = 5
DEFAULT_PM25_THRESHOLD = 55.0
DEFAULT_FILTER_LIFE_THRESHOLD = 15.0
DEFAULT_WATER_LEVEL_LOW_PERCENT = 20.0
DEFAULT_WATER_LEVEL_CRITICAL_LOW_PERCENT = 10.0
DEFAULT_WATER_LEVEL_OVERFLOW_PERCENT = 96.0
DEFAULT_SUMP_OVERFLOW_PERCENT = 85.0
DEFAULT_SOIL_MIN_MOISTURE = 30.0
DEFAULT_SOIL_MAX_MOISTURE = 65.0

WATER_LEVEL_EXCLUDED_TOKENS = (
    "humidifier",
    "dehumidifier",
    "dehum",
    "may_tao_am",
    "may_hut_am",
    "vacuum",
    "robot",
)
WATER_LEVEL_TOKENS = (
    "liquid_state",
    "liquid_level_percent",
    "liquid_depth",
    "water_level",
    "tank_level",
    "water_tank_level",
    "muc_nuoc",
    "bon_nuoc",
    "be_nuoc",
    "ho_ga",
    "sump_level",
    "me201wz",
    "tlc2206",
)
WATER_LEVEL_OVERFLOW_TOKENS = ("overflow", "tran_bon", "high_level", "water_high", "tank_overflow")
WATER_LEVEL_LOW_TOKENS = ("water_low", "low_level", "tank_low", "empty", "can_nuoc")
SOIL_MOISTURE_TOKENS = (
    "soil_moisture",
    "soil_humidity",
    "do_am_dat",
    "soil_ec",
    "soil_ph",
    "soil_temp",
    "miflora",
    "mi_flora",
    "hhccjcy",
    "qt_07s",
    "qt-07s",
    "sgs01",
    "wh51",
    "flower_care",
    "plant_monitor",
)
PRINTER_3D_PLATFORMS: frozenset[str] = frozenset(
    {
        "bambu_lab",
        "bambulab",
        "octoprint",
        "moonraker",
        "prusalink",
        "flashforge",
        "klipper",
    }
)
PRINTER_3D_ENTITY_TOKENS = (
    "print_status",
    "current_stage",
    "nozzle_temperature",
    "nozzle_temp",
    "bed_temperature",
    "bed_temp",
    "heatbed_temp",
    "hotbed_temp",
    "chamber_temperature",
    "chamber_temp",
    "extruder_temp",
    "hotend_temp",
    "nozzle_",
    "extruder_",
    "hotend_",
    "humidity_index",
    "_tray_1",
    "_tray_2",
    "_tray_3",
    "_tray_4",
    "hms_errors",
    "print_error",
    "external_spool",
    "bambu_",
    "bambulab_",
    "octoprint_",
    "moonraker_",
    "prusalink_",
    "flashforge_",
    "printer_3d",
    "3d_printer",
    "may_in_3d",
    "nhiet_do_dau_phun",
    "nhiet_do_dau_in",
    "nhiet_do_voi_phun",
    "nhiet_do_ban_in",
    "nhiet_do_ban_nhiet",
    "nhiet_do_buong_in",
    "do_am_ams",
    "chi_so_do_am_ams",
)
PRINTER_3D_TRANSLATION_KEYS: frozenset[str] = frozenset(
    {
        "print_status",
        "current_stage",
        "nozzle_temp",
        "nozzle_temperature",
        "target_nozzle_temp",
        "target_nozzle_temperature",
        "bed_temp",
        "bed_temperature",
        "target_bed_temp",
        "target_bed_temperature",
        "chamber_temp",
        "chamber_temperature",
        "ams_temp",
        "ams_temperature",
        "ams_humidity",
        "humidity_index",
        "ams_humidity_index",
        "hms_errors",
        "print_error",
        "external_spool",
        "active_tray",
        "tray_1",
        "tray_2",
        "tray_3",
        "tray_4",
    }
)
PRINTER_3D_AMS_ENTITY_REGEX = re.compile(
    r"(?:^|[._])ams(?:$|(?=[._0-9]))(?:[._0-9a-z]*?)_(?:humidity|humidity_index|temp|temperature|do_am|chi_so_do_am|nhiet_do|dry)(?:_|\b)"
)
PRINTER_3D_AMS_HUMIDITY_ENTITY_REGEX = re.compile(
    r"(?:^|[._])ams(?:$|(?=[._0-9]))(?:[._0-9a-z]*?)_(?:humidity|do_am)(?:_|\b)"
)
PRINTER_3D_MODEL_ENTITY_REGEX = re.compile(
    r"^sensor\.(?:bambu|bambulab|x1c|x1e|p1s|p1p|p2s|a1_mini|h2d|h2s)(?:_|[0-9])[_0-9a-z]*_(?:temp|temperature|humidity|nhiet_do|do_am)(?:_|\b)"
)
PRINTER_3D_TRAY_REGEX = re.compile(r"_tray_\d+\b")
PRINTER_3D_DEVICE_NAME_SUBSTRINGS = (
    "bambu",
    "ams 1",
    "ams 2",
    "ams 3",
    "ams 4",
    "ams pro",
    "ams ht",
    "ams lite",
    "external spool",
    "3d printer",
    "máy in 3d",
    "may in 3d",
    "x1 carbon",
    "a1 mini",
    "nhiệt độ đầu phun",
    "nhiệt độ đầu in",
    "nhiệt độ vòi phun",
    "nhiệt độ bàn in",
    "nhiệt độ bàn nhiệt",
    "nhiệt độ buồng in",
    "độ ẩm ams",
    "chỉ số độ ẩm ams",
    "nozzle temperature",
    "bed temperature",
    "chamber temperature",
)
PRINTER_3D_DEVICE_NAME_WORD_REGEX = re.compile(
    r"(?<![a-z0-9])(?:x1c|x1e|p1s|p1p|p2s|h2d|h2s|ams)(?![a-z0-9])"
)
PRINTER_3D_AMS_WORD_REGEX = re.compile(r"(?<![a-z0-9])ams(?![a-z0-9])")
PRINTER_3D_MANUFACTURER_TOKENS = (
    "bambu",
    "prusa",
    "flashforge",
    "creality",
    "anycubic",
    "elegoo",
    "qidi",
    "voron",
    "sovol",
    "snapmaker",
    "octoprint",
    "moonraker",
)
_AMS_HUMIDITY_INDEX_TO_LEVEL: dict[int, str] = {
    5: "A",
    4: "B",
    3: "C",
    2: "D",
    1: "E",
}
_AMS_HUMIDITY_LEVEL_TO_INDEX: dict[str, int] = {
    "A": 5,
    "B": 4,
    "C": 3,
    "D": 2,
    "E": 1,
}
_AMS_HUMIDITY_LETTER_REGEX = re.compile(r"^(?:(?:level|muc|mức)\s*)?([a-e])$")
_AMS_HUMIDITY_NUMBER_REGEX = re.compile(r"-?\d+(?:\.\d+)?")
PRINTER_3D_RUNNING_STATUSES: frozenset[str] = frozenset({"running", "printing", "prepare", "pause", "paused"})
PRINTER_3D_ERROR_STAGES: dict[str, str] = {
    "paused_nozzle_temperature_malfunction": "thermal_fault",
    "paused_heat_bed_temperature_malfunction": "thermal_fault",
    "paused_filament_runout": "filament_runout",
    "paused_filament_tangle": "filament_runout",
    "paused_ams_lost": "ams_error",
    "paused_front_cover_falling": "hms_error",
}

_TEST_ALERT_SAMPLES_VI: dict[str, dict[str, str]] = {
    "siren": {
        "device_name": "[Test] Còi báo động",
        "room_name": "Phòng khách",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Còi báo động đang kêu",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra thông báo còi báo động tại Phòng khách.",
    },
    "smoke": {
        "device_name": "[Test] Cảm biến khói Bếp",
        "room_name": "Nhà bếp",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Phát hiện khói tại Nhà bếp",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo khói tại Nhà bếp.",
    },
    "gas": {
        "device_name": "[Test] Cảm biến khí Gas",
        "room_name": "Nhà bếp",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Phát hiện rò rỉ gas tại Nhà bếp",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo rò rỉ gas tại Nhà bếp.",
    },
    "co": {
        "device_name": "[Test] Cảm biến khí CO",
        "room_name": "Nhà xe",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Nồng độ khí CO cao",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo khí CO độc hại tại Nhà xe.",
    },
    "water_leak": {
        "device_name": "[Test] Cảm biến rò rỉ nước",
        "room_name": "Nhà tắm",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Phát hiện rò rỉ nước tại Nhà tắm",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo tràn/rò nước tại Nhà tắm.",
    },
    "overload": {
        "device_name": "[Test] Ổ cắm thông minh",
        "room_name": "Phòng khách",
        "metric_value": "12.5",
        "metric_unit": "A",
        "error_detail": "",
        "custom_title": "[TEST] Ổ cắm quá tải điện (12.5A)",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo quá tải điện tại Phòng khách.",
    },
    "water_heater_fault": {
        "device_name": "[Test] Bình nước nóng",
        "room_name": "Nhà tắm",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "overheat",
        "custom_title": "[TEST] Lỗi bình nước nóng lạnh (Quá nhiệt)",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo sự cố bình nước nóng lạnh tại Nhà tắm.",
    },
    "valve_fault": {
        "device_name": "[Test] Van khóa Gas",
        "room_name": "Nhà bếp",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "jammed",
        "custom_title": "[TEST] Lỗi / Kẹt van tổng",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo kẹt cơ khí van khóa Gas tại Nhà bếp.",
    },
    "door": {
        "device_name": "[Test] Cửa chính",
        "room_name": "Lối vào",
        "metric_value": "5",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Cửa đang mở lâu (5 phút)",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo cửa/khóa mở lâu tại Lối vào.",
    },
    "tamper": {
        "device_name": "[Test] Khóa cửa chính",
        "room_name": "Lối vào",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Phát hiện cạy cửa / tháo thiết bị",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo chống cạy phá (tamper) tại Lối vào.",
    },
    "vibration": {
        "device_name": "[Test] Cảm biến kính ban công",
        "room_name": "Phòng khách",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Phát hiện rung chấn / vỡ kính",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảm biến rung động tại Phòng khách.",
    },
    "human_detected": {
        "device_name": "[Test] Camera Cổng",
        "room_name": "Sân trước",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "camera",
        "custom_title": "[TEST] Phát hiện người – Camera Cổng",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo phát hiện người tại Sân trước.",
    },
    "tracker_zone": {
        "device_name": "[Test] VinFast VF8",
        "room_name": "",
        "metric_value": "Công ty",
        "metric_unit": "",
        "error_detail": "other_zone",
        "custom_title": "[TEST] VinFast VF8 đã đến Công ty",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra thông báo định vị đến/rời khu vực.",
    },
    "doorbell_ring": {
        "device_name": "[Test] Chuông cửa Cổng chính",
        "room_name": "Sân trước",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "press",
        "custom_title": "[TEST] Có khách bấm chuông – Cổng chính",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra thông báo bấm chuông cửa tại Sân trước.",
    },
    "temp": {
        "device_name": "[Test] Cảm biến nhiệt độ",
        "room_name": "Phòng ngủ",
        "metric_value": "35.0",
        "metric_unit": "°C",
        "error_detail": "",
        "custom_title": "[TEST] Nhiệt độ vượt ngưỡng (35.0°C)",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo nhiệt độ tại Phòng ngủ.",
    },
    "humidity": {
        "device_name": "[Test] Cảm biến độ ẩm",
        "room_name": "Phòng ngủ",
        "metric_value": "82",
        "metric_unit": "%",
        "error_detail": "",
        "custom_title": "[TEST] Độ ẩm bất thường (82%)",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo độ ẩm tại Phòng ngủ.",
    },
    "air_quality": {
        "device_name": "[Test] Cảm biến không khí",
        "room_name": "Phòng khách",
        "metric_value": "120",
        "metric_unit": " µg/m³",
        "error_detail": "",
        "custom_title": "[TEST] Chất lượng không khí kém (PM2.5: 120 µg/m³)",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo không khí tại Phòng khách.",
    },
    "air_filter": {
        "device_name": "[Test] Máy lọc không khí",
        "room_name": "Phòng khách",
        "metric_value": "8",
        "metric_unit": "%",
        "error_detail": "",
        "custom_title": "[TEST] Nhắc thay lõi lọc không khí (còn 8%)",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra thông báo thay lõi lọc tại Phòng khách.",
    },
    "water_full": {
        "device_name": "[Test] Máy hút ẩm",
        "room_name": "Phòng ngủ",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Nhắc nhở đầy nước máy hút ẩm",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra thông báo đầy nước tại Phòng ngủ.",
    },
    "water_empty": {
        "device_name": "[Test] Máy tạo ẩm",
        "room_name": "Phòng ngủ",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Cần châm nước máy tạo ẩm",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo hết nước bình chứa tại Phòng ngủ.",
    },
    "firmware_update": {
        "device_name": "[Test] Công tắc Phòng khách",
        "room_name": "Phòng khách",
        "metric_value": "2.4.0",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Công tắc Phòng khách có bản cập nhật mới",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Phiên bản firmware 2.4.0 đã sẵn sàng cài đặt tại Phòng khách.",
    },
    "control_failed": {
        "device_name": "[Test] Đèn phòng khách",
        "room_name": "Phòng khách",
        "metric_value": "1",
        "metric_unit": "Đèn phòng khách",
        "error_detail": "device_control:no_response",
        "custom_title": "[TEST] Điều khiển thất bại",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Đèn phòng khách (Phòng khách): Thiết bị không phản hồi.",
    },
    "device_offline": {
        "device_name": "[Test] Hub Zigbee Trung tâm",
        "room_name": "Phòng khách",
        "metric_value": "15",
        "metric_unit": "min",
        "error_detail": "single",
        "custom_title": "[TEST] Thiết bị mất kết nối – Hub Zigbee",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo ngoại tuyến tại Phòng khách.",
    },
    "battery_low": {
        "device_name": "[Test] Cảm biến cửa",
        "room_name": "Phòng khách",
        "metric_value": "12",
        "metric_unit": "%",
        "error_detail": "",
        "custom_title": "[TEST] Pin yếu thiết bị (12%)",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo pin yếu tại Phòng khách.",
    },
    "vacuum_error": {
        "device_name": "[Test] Robot hút bụi",
        "room_name": "Phòng khách",
        "metric_value": "main_brush_jammed",
        "metric_unit": "",
        "error_detail": "robot_error",
        "custom_title": "[TEST] Lỗi vận hành – Robot hút bụi",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra cảnh báo lỗi robot hút bụi tại Phòng khách.",
    },
    "vacuum_consumable": {
        "device_name": "[Test] Robot hút bụi",
        "room_name": "Phòng khách",
        "metric_value": "10",
        "metric_unit": "%",
        "error_detail": "main_brush",
        "custom_title": "[TEST] Nhắc vệ sinh / thay chổi chính",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Tuổi thọ chổi chính của Robot hút bụi (Phòng khách) còn 10%.",
    },
    "vacuum_dock_maintenance": {
        "device_name": "[Test] Robot hút bụi",
        "room_name": "Phòng khách",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "dirty_water_full",
        "custom_title": "[TEST] Đầy bình nước bẩn",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Bình nước bẩn tại trạm dock Robot hút bụi (Phòng khách) đã đầy, cần đổ.",
    },
    "water_level_overflow": {
        "device_name": "[Test] Bồn nước Sân thượng",
        "room_name": "Sân thượng",
        "metric_value": "98",
        "metric_unit": "%",
        "error_detail": "tank_overflow",
        "custom_title": "[TEST] Cảnh báo tràn bồn / ngập nước — Bồn nước Sân thượng",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Mực nước đạt 98%, kiểm tra van cấp hoặc bơm xả tại Sân thượng.",
    },
    "water_level_low": {
        "device_name": "[Test] Bồn nước Sân thượng",
        "room_name": "Sân thượng",
        "metric_value": "14",
        "metric_unit": "%",
        "error_detail": "low",
        "custom_title": "[TEST] Mực nước thấp / Bồn sắp cạn — Bồn nước Sân thượng",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Mực nước còn 14% tại Sân thượng, cần chú ý bổ sung nước.",
    },
    "soil_moisture_low": {
        "device_name": "[Test] Cảm biến Đất Monstera",
        "room_name": "Ban công",
        "metric_value": "18",
        "metric_unit": "%",
        "error_detail": "critically_dry",
        "custom_title": "[TEST] Đất khô hạn! Cần tưới ngay — Cảm biến Đất Monstera",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Độ ẩm đất giảm còn 18% tại Ban công, cây có nguy cơ héo.",
    },
    "soil_moisture_high": {
        "device_name": "[Test] Cảm biến Đất Monstera",
        "room_name": "Ban công",
        "metric_value": "82",
        "metric_unit": "%",
        "error_detail": "overwatered",
        "custom_title": "[TEST] Đất quá ẩm / Nguy cơ úng rễ — Cảm biến Đất Monstera",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Độ ẩm đất giữ mức 82% trên 30 phút tại Ban công.",
    },
    "printer_3d_finished": {
        "device_name": "[Test] Bambu Lab X1 Carbon",
        "room_name": "Phòng làm việc",
        "metric_value": "Gridfinity_Organizer_v2.3mf",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Bambu Lab X1 Carbon đã in xong",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Bản in Gridfinity_Organizer_v2.3mf đã hoàn tất 100% tại Phòng làm việc.",
    },
    "printer_3d_error": {
        "device_name": "[Test] Bambu Lab X1 Carbon",
        "room_name": "Phòng làm việc",
        "metric_value": "HMS_0700_2000",
        "metric_unit": "",
        "error_detail": "filament_runout",
        "custom_title": "[TEST] Hết hoặc kẹt nhựa in — Bambu Lab X1 Carbon",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Máy in tạm dừng chờ xử lý cuộn nhựa tại Phòng làm việc.",
    },
    "printer_3d_ams_humidity": {
        "device_name": "[Test] AMS 1 (X1 Carbon)",
        "room_name": "Phòng làm việc",
        "metric_value": "D",
        "metric_unit": "level",
        "error_detail": "high_humidity",
        "custom_title": "[TEST] Độ ẩm hộp nhựa AMS cao (Mức D) — AMS 1 (X1 Carbon)",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Kiểm tra gói hút ẩm hoặc bật sấy nhựa tại Phòng làm việc.",
    },
    "weather_advisory": {
        "device_name": "Trợ lý Sora",
        "room_name": "Ngoài trời",
        "metric_value": "7",
        "metric_unit": "UV",
        "error_detail": "high_uv",
        "custom_title": "[TEST] Trợ lý Sora nhắc nắng gắt",
        "custom_body": "[Thông báo thử nghiệm - Không phải cảnh báo thật] Chỉ số UV dự kiến đạt 7, nhớ mang mũ/nón và kem chống nắng khi ra ngoài nhé!",
    },
}

_TEST_ALERT_SAMPLES_EN: dict[str, dict[str, str]] = {
    "siren": {
        "device_name": "[Test] Siren",
        "room_name": "Living Room",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Siren triggered",
        "custom_body": "[Test notification only - Not a real alert] Testing siren alert notification in Living Room.",
    },
    "smoke": {
        "device_name": "[Test] Kitchen Smoke Sensor",
        "room_name": "Kitchen",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Smoke detected in Kitchen",
        "custom_body": "[Test notification only - Not a real alert] Testing smoke alert notification in Kitchen.",
    },
    "gas": {
        "device_name": "[Test] Kitchen Gas Sensor",
        "room_name": "Kitchen",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Gas leak detected in Kitchen",
        "custom_body": "[Test notification only - Not a real alert] Testing gas leak alert notification in Kitchen.",
    },
    "co": {
        "device_name": "[Test] Garage CO Sensor",
        "room_name": "Garage",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Carbon monoxide detected",
        "custom_body": "[Test notification only - Not a real alert] Testing CO hazard alert notification in Garage.",
    },
    "water_leak": {
        "device_name": "[Test] Bathroom Water Leak Sensor",
        "room_name": "Bathroom",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Water leak detected in Bathroom",
        "custom_body": "[Test notification only - Not a real alert] Testing water leak alert notification in Bathroom.",
    },
    "overload": {
        "device_name": "[Test] Smart Outlet",
        "room_name": "Living Room",
        "metric_value": "12.5",
        "metric_unit": "A",
        "error_detail": "",
        "custom_title": "[TEST] Power overload (12.5A)",
        "custom_body": "[Test notification only - Not a real alert] Testing power overload alert in Living Room.",
    },
    "water_heater_fault": {
        "device_name": "[Test] Water Heater",
        "room_name": "Bathroom",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "overheat",
        "custom_title": "[TEST] Water heater fault (Overheat)",
        "custom_body": "[Test notification only - Not a real alert] Testing water heater safety alert in Bathroom.",
    },
    "valve_fault": {
        "device_name": "[Test] Main Gas Valve",
        "room_name": "Kitchen",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "jammed",
        "custom_title": "[TEST] Valve fault / jammed",
        "custom_body": "[Test notification only - Not a real alert] Testing jammed shutoff valve alert in Kitchen.",
    },
    "door": {
        "device_name": "[Test] Front Door",
        "room_name": "Entrance",
        "metric_value": "5",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Door left open (5 min)",
        "custom_body": "[Test notification only - Not a real alert] Testing door left open alert at Entrance.",
    },
    "tamper": {
        "device_name": "[Test] Front Door Lock",
        "room_name": "Entrance",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Tamper detected – Front Door Lock",
        "custom_body": "[Test notification only - Not a real alert] Testing tamper alert at Entrance.",
    },
    "vibration": {
        "device_name": "[Test] Living Room Glass Sensor",
        "room_name": "Living Room",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Vibration / glass break detected",
        "custom_body": "[Test notification only - Not a real alert] Testing vibration sensor alert in Living Room.",
    },
    "human_detected": {
        "device_name": "[Test] Gate Camera",
        "room_name": "Front Yard",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "camera",
        "custom_title": "[TEST] Human detected – Gate Camera",
        "custom_body": "[Test notification only - Not a real alert] Testing human detection alert at Front Yard.",
    },
    "tracker_zone": {
        "device_name": "[Test] Family Car",
        "room_name": "",
        "metric_value": "Office",
        "metric_unit": "",
        "error_detail": "other_zone",
        "custom_title": "[TEST] Family Car arrived at Office",
        "custom_body": "[Test notification only - Not a real alert] Testing location tracker zone alert.",
    },
    "doorbell_ring": {
        "device_name": "[Test] Front Gate Doorbell",
        "room_name": "Front Yard",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "press",
        "custom_title": "[TEST] Visitor at Front Gate Doorbell",
        "custom_body": "[Test notification only - Not a real alert] Testing doorbell ring alert at Front Yard.",
    },
    "temp": {
        "device_name": "[Test] Temp Sensor",
        "room_name": "Bedroom",
        "metric_value": "35.0",
        "metric_unit": "°C",
        "error_detail": "",
        "custom_title": "[TEST] Temperature out of range (35.0°C)",
        "custom_body": "[Test notification only - Not a real alert] Testing temperature alert in Bedroom.",
    },
    "humidity": {
        "device_name": "[Test] Humidity Sensor",
        "room_name": "Bedroom",
        "metric_value": "82",
        "metric_unit": "%",
        "error_detail": "",
        "custom_title": "[TEST] Abnormal humidity (82%)",
        "custom_body": "[Test notification only - Not a real alert] Testing humidity alert in Bedroom.",
    },
    "air_quality": {
        "device_name": "[Test] Air Sensor",
        "room_name": "Living Room",
        "metric_value": "120",
        "metric_unit": " µg/m³",
        "error_detail": "",
        "custom_title": "[TEST] Poor air quality (PM2.5: 120 µg/m³)",
        "custom_body": "[Test notification only - Not a real alert] Testing air quality alert in Living Room.",
    },
    "air_filter": {
        "device_name": "[Test] Air Purifier",
        "room_name": "Living Room",
        "metric_value": "8",
        "metric_unit": "%",
        "error_detail": "",
        "custom_title": "[TEST] Replace air filter (8% left)",
        "custom_body": "[Test notification only - Not a real alert] Testing air filter replacement alert in Living Room.",
    },
    "water_full": {
        "device_name": "[Test] Dehumidifier",
        "room_name": "Bedroom",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Dehumidifier water tank full",
        "custom_body": "[Test notification only - Not a real alert] Testing water tank full alert in Bedroom.",
    },
    "water_empty": {
        "device_name": "[Test] Humidifier",
        "room_name": "Bedroom",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Refill humidifier water tank",
        "custom_body": "[Test notification only - Not a real alert] Testing water tank empty alert in Bedroom.",
    },
    "firmware_update": {
        "device_name": "[Test] Living Room Switch",
        "room_name": "Living Room",
        "metric_value": "2.4.0",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Living Room Switch update available",
        "custom_body": "[Test notification only - Not a real alert] Firmware version 2.4.0 is ready to install in Living Room.",
    },
    "control_failed": {
        "device_name": "[Test] Living Room Light",
        "room_name": "Living Room",
        "metric_value": "1",
        "metric_unit": "Living Room Light",
        "error_detail": "device_control:no_response",
        "custom_title": "[TEST] Control failed",
        "custom_body": "[Test notification only - Not a real alert] Living Room Light (Living Room): Device did not respond.",
    },
    "device_offline": {
        "device_name": "[Test] Zigbee Hub",
        "room_name": "Living Room",
        "metric_value": "15",
        "metric_unit": "min",
        "error_detail": "single",
        "custom_title": "[TEST] Device offline – Zigbee Hub",
        "custom_body": "[Test notification only - Not a real alert] Testing device offline alert in Living Room.",
    },
    "battery_low": {
        "device_name": "[Test] Door Sensor",
        "room_name": "Living Room",
        "metric_value": "12",
        "metric_unit": "%",
        "error_detail": "",
        "custom_title": "[TEST] Low battery (12%)",
        "custom_body": "[Test notification only - Not a real alert] Testing low battery alert in Living Room.",
    },
    "vacuum_error": {
        "device_name": "[Test] Robot Vacuum",
        "room_name": "Living Room",
        "metric_value": "main_brush_jammed",
        "metric_unit": "",
        "error_detail": "robot_error",
        "custom_title": "[TEST] Vacuum error – Robot Vacuum",
        "custom_body": "[Test notification only - Not a real alert] Testing robot vacuum error alert in Living Room.",
    },
    "vacuum_consumable": {
        "device_name": "[Test] Robot Vacuum",
        "room_name": "Living Room",
        "metric_value": "10",
        "metric_unit": "%",
        "error_detail": "main_brush",
        "custom_title": "[TEST] Main brush maintenance",
        "custom_body": "[Test notification only - Not a real alert] Main brush life for Robot Vacuum (Living Room) is down to 10%.",
    },
    "vacuum_dock_maintenance": {
        "device_name": "[Test] Robot Vacuum",
        "room_name": "Living Room",
        "metric_value": "",
        "metric_unit": "",
        "error_detail": "dirty_water_full",
        "custom_title": "[TEST] Dirty water tank full",
        "custom_body": "[Test notification only - Not a real alert] Dirty water tank at Robot Vacuum dock (Living Room) is full and needs emptying.",
    },
    "water_level_overflow": {
        "device_name": "[Test] Rooftop Water Tank",
        "room_name": "Rooftop",
        "metric_value": "98",
        "metric_unit": "%",
        "error_detail": "tank_overflow",
        "custom_title": "[TEST] Water tank overflow alert — Rooftop Water Tank",
        "custom_body": "[Test notification only - Not a real alert] Level reached 98% in Rooftop, check inlet valve or pump.",
    },
    "water_level_low": {
        "device_name": "[Test] Rooftop Water Tank",
        "room_name": "Rooftop",
        "metric_value": "14",
        "metric_unit": "%",
        "error_detail": "low",
        "custom_title": "[TEST] Low water level alert — Rooftop Water Tank",
        "custom_body": "[Test notification only - Not a real alert] Water level dropped to 14% in Rooftop, check water supply.",
    },
    "soil_moisture_low": {
        "device_name": "[Test] Monstera Soil Sensor",
        "room_name": "Balcony",
        "metric_value": "18",
        "metric_unit": "%",
        "error_detail": "critically_dry",
        "custom_title": "[TEST] Soil too dry — Monstera Soil Sensor",
        "custom_body": "[Test notification only - Not a real alert] Soil moisture dropped to 18% in Balcony, watering needed.",
    },
    "soil_moisture_high": {
        "device_name": "[Test] Monstera Soil Sensor",
        "room_name": "Balcony",
        "metric_value": "82",
        "metric_unit": "%",
        "error_detail": "overwatered",
        "custom_title": "[TEST] Overwatered soil alert — Monstera Soil Sensor",
        "custom_body": "[Test notification only - Not a real alert] Soil moisture stayed at 82% for over 30 min in Balcony.",
    },
    "printer_3d_finished": {
        "device_name": "[Test] Bambu Lab X1 Carbon",
        "room_name": "Office",
        "metric_value": "Gridfinity_Organizer_v2.3mf",
        "metric_unit": "",
        "error_detail": "",
        "custom_title": "[TEST] Bambu Lab X1 Carbon print finished",
        "custom_body": "[Test notification only - Not a real alert] Print job Gridfinity_Organizer_v2.3mf reached 100% in Office.",
    },
    "printer_3d_error": {
        "device_name": "[Test] Bambu Lab X1 Carbon",
        "room_name": "Office",
        "metric_value": "HMS_0700_2000",
        "metric_unit": "",
        "error_detail": "filament_runout",
        "custom_title": "[TEST] Filament runout or tangle — Bambu Lab X1 Carbon",
        "custom_body": "[Test notification only - Not a real alert] Printer paused waiting for filament check in Office.",
    },
    "printer_3d_ams_humidity": {
        "device_name": "[Test] AMS 1 (X1 Carbon)",
        "room_name": "Office",
        "metric_value": "D",
        "metric_unit": "level",
        "error_detail": "high_humidity",
        "custom_title": "[TEST] AMS filament box humidity high (Level D) — AMS 1 (X1 Carbon)",
        "custom_body": "[Test notification only - Not a real alert] Check desiccant packs or enable filament drying in Office.",
    },
    "weather_advisory": {
        "device_name": "Sora Assistant",
        "room_name": "Outside",
        "metric_value": "7",
        "metric_unit": "UV",
        "error_detail": "high_uv",
        "custom_title": "[TEST] Sora Assistant UV Note",
        "custom_body": "[Test notification only - Not a real alert] UV index could reach 7 today — pack a hat and sunscreen before stepping out!",
    },
}


@dataclass(slots=True)
class _EntityMetadata:
    entity_id: str
    domain: str
    device_id: str
    device_name: str
    area_id: str
    room_name: str
    device_class: str | None
    platform: str | None = None
    has_real_device: bool = False
    friendly_name: str = ""
    translation_key: str | None = None


_GROUP_SEVERITY_MAP = {
    PUSH_GROUP_SAFETY: "critical",
    PUSH_GROUP_SECURITY: "security",
    PUSH_GROUP_ENVIRONMENT: "environment",
    PUSH_GROUP_MAINTENANCE: "maintenance",
    PUSH_GROUP_SYSTEM: "system",
    PUSH_GROUP_ASSISTANT: "assistant",
}


def _classify_vacuum_consumable_kind(eid_lower: str) -> str | None:
    if "reset" in eid_lower:
        return None
    if not any(marker in eid_lower for marker in VACUUM_CONSUMABLE_LIFE_MARKERS):
        return None
    if "main_brush" in eid_lower:
        return "main_brush"
    if "side_brush" in eid_lower:
        return "side_brush"
    if "filter" in eid_lower or "hepa" in eid_lower:
        return "filter"
    if any(tok in eid_lower for tok in ("sensor_dirty", "sensor_left", "sensor_time")):
        return "sensor"
    if any(tok in eid_lower for tok in ("mop_left", "mop_pad_left", "mop_time_left")):
        return "mop"
    return None


def _normalize_vacuum_consumable_percent(raw_val: float, unit: str, kind: str) -> float:
    clean_unit = (unit or "").strip().lower()
    max_hours = VACUUM_CONSUMABLE_MAX_HOURS.get(kind, 100.0)
    if clean_unit == "%" or (not clean_unit and 0.0 <= raw_val <= 100.0):
        pct = raw_val
    elif clean_unit in {"h", "hr", "hrs", "hour", "hours"}:
        pct = (raw_val / max_hours) * 100.0
    elif clean_unit in {"s", "sec", "seconds"}:
        pct = ((raw_val / 3600.0) / max_hours) * 100.0
    elif clean_unit in {"min", "m", "minutes"}:
        pct = ((raw_val / 60.0) / max_hours) * 100.0
    else:
        pct = raw_val
    return max(0.0, min(100.0, pct))


def _classify_vacuum_dock_maintenance_detail(eid_lower: str) -> str | None:
    if any(tok in eid_lower for tok in VACUUM_DOCK_WATER_SHORTAGE_TOKENS):
        return "water_shortage"
    if any(tok in eid_lower for tok in VACUUM_DOCK_DIRTY_WATER_TOKENS):
        return "dirty_water_full"
    if any(tok in eid_lower for tok in VACUUM_DOCK_DUST_BAG_TOKENS):
        return "dust_bag_full"
    return None


def _severity_for(group_or_code: str) -> str:
    grp = error_code_to_group(group_or_code)
    if grp is not None:
        return _GROUP_SEVERITY_MAP.get(grp, "environment")
    return "environment"


PRIORITY_SEVERITY_MAP = {
    "critical": "critical",
    "high": "security",
    "normal": "environment",
}


def _severity_for_custom_push(group_or_code: str, priority: str | None) -> str:
    if priority:
        mapped = PRIORITY_SEVERITY_MAP.get(priority.strip().lower())
        if mapped is not None:
            return mapped
    return _severity_for(group_or_code)


def _clean_attr_str(mapping: Any, key: str) -> str:
    if not isinstance(mapping, dict):
        return ""
    raw = mapping.get(key)
    if raw is None or isinstance(raw, bool):
        return ""
    val = str(raw).strip()
    if not val or val.lower() == "null":
        return ""
    return val


def _parse_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


_WEATHER_PRIORITY_TOKENS = ("home", "local", "hanoi", "weather", "forecast")
_WEATHER_INVALID_STATES = frozenset({"", "unknown", "unavailable", "none", "null"})
_WEATHER_STORM_CONDITIONS = frozenset({"lightning", "lightning-rainy", "hail", "exceptional"})
_WEATHER_COLD_CONDITIONS = frozenset({"snowy", "snowy-rainy"})
_WEATHER_NICE_SUNNY_CONDITIONS = frozenset({"sunny", "clear-night"})
_WEATHER_CLOUDY_MILD_CONDITIONS = frozenset({"partlycloudy", "cloudy", "windy", "windy-variant"})


def _pick_primary_weather_entity(hass: HomeAssistant) -> State | None:
    """Select the primary Home Assistant `weather.*` entity matching client priority."""
    candidates: list[State] = []
    for st in hass.states.async_all("weather"):
        state_val = str(getattr(st, "state", "") or "").strip().lower()
        if state_val in _WEATHER_INVALID_STATES:
            continue
        candidates.append(st)
    if not candidates:
        return None

    def _sort_key(st: State) -> tuple[int, str]:
        eid_lower = st.entity_id.lower()
        prio = 0 if any(tok in eid_lower for tok in _WEATHER_PRIORITY_TOKENS) else 1
        return (prio, eid_lower)

    candidates.sort(key=_sort_key)
    return candidates[0]


def _normalize_temp_c(value: float | None, unit: str | None) -> float | None:
    if value is None:
        return None
    clean_unit = (unit or "").strip().lower()
    if "f" in clean_unit:
        return (value - 32.0) * 5.0 / 9.0
    return value


def _normalize_wind_kmh(value: float | None, unit: str | None) -> float | None:
    if value is None:
        return None
    clean_unit = (unit or "").strip().lower()
    if clean_unit == "m/s":
        return value * 3.6
    if clean_unit == "mph":
        return value * 1.60934
    if clean_unit in {"kn", "kt", "kts"}:
        return value * 1.852
    return value


def _format_metric_number(value: float | None) -> str:
    if value is None:
        return ""
    rounded = round(value)
    if abs(value - rounded) < 0.05:
        return str(int(rounded))
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _classify_daily_weather(
    *,
    condition: str,
    temp_max_c: float | None,
    temp_min_c: float | None,
    uv_max: float | None,
    wind_kmh: float | None,
    precip_mm: float | None,
    precip_prob: float | None,
) -> tuple[str, str, str]:
    """Return `(error_detail, metric_value, metric_unit)` for the daily weather state."""
    cond = (condition or "").strip().lower()
    if cond in _WEATHER_STORM_CONDITIONS or (wind_kmh is not None and wind_kmh >= 50.0):
        if wind_kmh is not None and wind_kmh >= 50.0:
            return ("storm", _format_metric_number(wind_kmh), "km/h")
        if temp_max_c is not None:
            return ("storm", _format_metric_number(temp_max_c), "°C")
        return ("storm", "", "")

    if cond == "pouring" or (precip_mm is not None and precip_mm >= 20.0):
        if precip_mm is not None and precip_mm > 0:
            return ("heavy_rain", _format_metric_number(precip_mm), "mm")
        if precip_prob is not None and precip_prob > 0:
            return ("heavy_rain", _format_metric_number(precip_prob), "%")
        if temp_max_c is not None:
            return ("heavy_rain", _format_metric_number(temp_max_c), "°C")
        return ("heavy_rain", "", "")

    if cond == "rainy" or (precip_prob is not None and precip_prob >= 60.0) or (precip_mm is not None and precip_mm >= 2.0):
        if precip_prob is not None and precip_prob >= 60.0:
            return ("rain", _format_metric_number(precip_prob), "%")
        if precip_mm is not None and precip_mm > 0:
            return ("rain", _format_metric_number(precip_mm), "mm")
        if temp_max_c is not None:
            return ("rain", _format_metric_number(temp_max_c), "°C")
        return ("rain", "", "")

    if temp_max_c is not None and (temp_max_c >= 35.0 or (cond == "sunny" and temp_max_c >= 33.0)):
        return ("extreme_heat", _format_metric_number(temp_max_c), "°C")

    if uv_max is not None and (uv_max >= 8.0 or (cond == "sunny" and uv_max >= 6.0)):
        return ("high_uv", _format_metric_number(uv_max), "UV")

    if cond in _WEATHER_COLD_CONDITIONS or (temp_min_c is not None and temp_min_c <= 15.0):
        if temp_min_c is not None:
            return ("cold", _format_metric_number(temp_min_c), "°C")
        return ("cold", "", "")

    temp_display = temp_max_c if temp_max_c is not None else temp_min_c
    val = _format_metric_number(temp_display)
    unit = "°C" if val else ""
    if cond in _WEATHER_NICE_SUNNY_CONDITIONS:
        return ("nice_sunny", val, unit)
    if cond in _WEATHER_CLOUDY_MILD_CONDITIONS:
        return ("cloudy_mild", val, unit)
    if cond == "fog":
        return ("fog_mild", val, unit)
    return ("mild", val, unit)


def _parse_ams_humidity_grade(raw: Any) -> tuple[int | None, str | None]:
    """Parse Bambu AMS humidity grade (`5=A` driest down to `1=E` wettest)."""
    cleaned = str(raw or "").strip()
    if not cleaned or cleaned.lower() in {"unknown", "unavailable", "none", "null"}:
        return None, None
    letter_match = _AMS_HUMIDITY_LETTER_REGEX.match(cleaned.lower())
    if letter_match is not None:
        letter = letter_match.group(1).upper()
        return _AMS_HUMIDITY_LEVEL_TO_INDEX[letter], letter
    num = _parse_float(cleaned)
    if num is None:
        num_match = _AMS_HUMIDITY_NUMBER_REGEX.search(cleaned)
        if num_match is not None:
            num = _parse_float(num_match.group(0))
    if num is None:
        return None, None
    idx = int(round(num))
    if 1 <= idx <= 5:
        return idx, _AMS_HUMIDITY_INDEX_TO_LEVEL[idx]
    return None, None


def _matches_printer_3d_entity_id(entity_id: str) -> bool:
    eid = (entity_id or "").strip().lower()
    if not eid:
        return False
    return (
        any(tok in eid for tok in PRINTER_3D_ENTITY_TOKENS)
        or PRINTER_3D_AMS_ENTITY_REGEX.search(eid) is not None
        or PRINTER_3D_MODEL_ENTITY_REGEX.search(eid) is not None
        or PRINTER_3D_TRAY_REGEX.search(eid) is not None
    )


def _matches_printer_3d_text(text: str) -> bool:
    clean = (text or "").strip().lower()
    if not clean:
        return False
    return (
        any(sub in clean for sub in PRINTER_3D_DEVICE_NAME_SUBSTRINGS)
        or PRINTER_3D_DEVICE_NAME_WORD_REGEX.search(clean) is not None
    )


def _is_ams_humidity_index_entity(
    entity_id: str,
    entry: Any | None = None,
    translation_key: str | None = None,
) -> bool:
    eid = (entity_id or "").strip().lower()
    tk = (
        translation_key
        or (getattr(entry, "translation_key", None) if entry is not None else None)
        or ""
    ).strip().lower()
    return (
        "humidity_index" in eid
        or eid.endswith("_chi_so_do_am")
        or "chi_so_do_am_ams" in eid
        or tk in {"humidity_index", "ams_humidity_index"}
    )


def _is_ams_humidity_percent_entity(
    entity_id: str,
    device_class: str | None,
    entry: Any | None = None,
    translation_key: str | None = None,
    *,
    is_ams_device: bool = False,
) -> bool:
    eid = (entity_id or "").strip().lower()
    dc = (device_class or "").strip().lower()
    tk = (
        translation_key
        or (getattr(entry, "translation_key", None) if entry is not None else None)
        or ""
    ).strip().lower()
    return (
        eid.endswith("_ams_humidity")
        or "do_am_ams" in eid
        or PRINTER_3D_AMS_HUMIDITY_ENTITY_REGEX.search(eid) is not None
        or (
            dc == "humidity"
            and (
                PRINTER_3D_AMS_WORD_REGEX.search(eid) is not None
                or "filament" in eid
                or is_ams_device
            )
        )
        or (is_ams_device and tk == "humidity")
    )


class PushAlertEngine:
    """Evaluates Home Assistant state changes against 4-group policy & 24-error-code rules."""

    def __init__(
        self,
        hass: HomeAssistant,
        store: PushStoreManager,
        fcm_client: FcmHttpV1Client,
        history_store: PushHistoryStoreManager | None = None,
        *,
        startup_grace_seconds: float = PUSH_OFFLINE_STARTUP_GRACE_SECONDS,
        offline_batch_window_seconds: float = PUSH_OFFLINE_BATCH_WINDOW_SECONDS,
    ) -> None:
        self._hass = hass
        self._store = store
        self._fcm_client = fcm_client
        self._history_store = history_store
        self._startup_grace_seconds = float(startup_grace_seconds)
        self._offline_batch_window_seconds = float(offline_batch_window_seconds)
        self._started_at_monotonic: float = time.monotonic()
        self._unsub_state: Callable[[], None] | None = None
        self._unsub_auth: Callable[[], None] | None = None
        self._unsub_weather_daily: Callable[[], None] | None = None
        self._last_weather_advisory_date: str | None = None
        # (registered_device_id, ha_device_id, entity_id, error_code) -> epoch_seconds
        self._last_sent_at: dict[tuple[str, str, str, str], float] = {}
        # (registered_device_id, entity_id) -> cancel callback
        self._door_timers: dict[tuple[str, str], Callable[[], None]] = {}
        # (registered_device_id, entity_id) -> area_id when timer was scheduled
        self._door_timer_areas: dict[tuple[str, str], str] = {}
        # (registered_device_id, entity_id) -> cancel callback for sustained overwatered soil
        self._soil_overwater_timers: dict[tuple[str, str], Callable[[], None]] = {}
        # (registered_device_id, entity_id) -> area_id when soil overwater timer was scheduled
        self._soil_overwater_timer_areas: dict[tuple[str, str], str] = {}
        # Water level & soil moisture hysteresis state keyed by (reg_dev_id, ha_device_id, entity_id)
        self._water_level_overflow_alerted: set[tuple[str, str, str]] = set()
        self._water_level_low_alerted: dict[tuple[str, str, str], str] = {}
        self._soil_low_alerted: dict[tuple[str, str, str], str] = {}
        self._soil_high_alerted: set[tuple[str, str, str]] = set()
        # Vacuum consumable low-life hysteresis keyed by (reg_dev_id, ha_device_id, entity_id)
        self._vacuum_consumable_low_alerted: set[tuple[str, str, str]] = set()
        # (registered_device_id, ha_device_id, entity_id) -> last notified firmware version token
        self._last_firmware_version_sent: dict[tuple[str, str, str], str] = {}
        # (user_key_or_bg, target_key, failure_kind) -> epoch_seconds
        self._control_failure_dedup: dict[tuple[str, str, str], float] = {}
        # Battery low hysteresis flags by entity_id
        self._battery_alerted: set[str] = set()
        # Device offline tracking by ha_device_id
        self._offline_timers: dict[str, Callable[[], None]] = {}
        self._offline_alerted_devices: set[str] = set()
        self._pending_offline_batch: list[dict[str, str]] = []
        self._offline_batch_timer: Callable[[], None] | None = None

    def start(self) -> None:
        """Subscribe to HA state_changed and Family auth update events."""
        self._started_at_monotonic = time.monotonic()
        if self._unsub_state is None:
            self._unsub_state = self._hass.bus.async_listen(
                EVENT_STATE_CHANGED,
                self._handle_state_changed,
            )
        if self._unsub_auth is None:
            self._unsub_auth = self._hass.bus.async_listen(
                EVENT_AUTH_UPDATED,
                self._handle_auth_updated,
            )
        if self._unsub_weather_daily is None:
            self._unsub_weather_daily = async_track_time_change(
                self._hass,
                self._handle_daily_weather_tick,
                hour=PUSH_WEATHER_ADVISORY_HOUR,
                minute=PUSH_WEATHER_ADVISORY_MINUTE,
                second=0,
            )

    def stop(self) -> None:
        """Unsubscribe from HA events and cancel all pending timers."""
        if self._unsub_state is not None:
            self._unsub_state()
            self._unsub_state = None
        if self._unsub_auth is not None:
            self._unsub_auth()
            self._unsub_auth = None
        if self._unsub_weather_daily is not None:
            self._unsub_weather_daily()
            self._unsub_weather_daily = None
        for cancel in list(self._door_timers.values()):
            cancel()
        self._door_timers.clear()
        self._door_timer_areas.clear()
        for cancel in list(self._soil_overwater_timers.values()):
            cancel()
        self._soil_overwater_timers.clear()
        self._soil_overwater_timer_areas.clear()
        self._water_level_overflow_alerted.clear()
        self._water_level_low_alerted.clear()
        self._soil_low_alerted.clear()
        self._soil_high_alerted.clear()
        self._vacuum_consumable_low_alerted.clear()
        for cancel in list(self._offline_timers.values()):
            cancel()
        self._offline_timers.clear()
        if self._offline_batch_timer is not None:
            self._offline_batch_timer()
            self._offline_batch_timer = None
        self._pending_offline_batch.clear()
        self._offline_alerted_devices.clear()
        self._battery_alerted.clear()
        self._last_sent_at.clear()
        self._last_firmware_version_sent.clear()
        self._control_failure_dedup.clear()

    @callback
    def _handle_auth_updated(self, event: Event) -> None:
        data = event.data or {}
        action = str(data.get("action") or "").strip().lower()
        account_id = data.get("account_id")
        session_id = data.get("session_id")
        perms = data.get("permissions")
        if not action:
            return
        self._hass.async_create_task(
            self._async_handle_auth_updated(
                action=action,
                account_id=str(account_id) if account_id else None,
                session_id=str(session_id) if session_id else None,
                permissions=perms if isinstance(perms, dict) else None,
            )
        )

    async def _async_handle_auth_updated(
        self,
        *,
        action: str,
        account_id: str | None,
        session_id: str | None,
        permissions: dict[str, Any] | None,
    ) -> None:
        if action == "account_deleted" and account_id:
            removed = await self._store.async_unregister_by_account(account_id)
            self._clear_runtime_state_for_devices(removed)
            await self._store.async_delete_user_prefs(
                build_push_user_key(None, account_id)
            )
            await self._store.async_delete_user_prefs(f"family:{account_id.strip()}")
        elif action == "session_revoked" and session_id:
            removed = await self._store.async_unregister_by_session(session_id)
            self._clear_runtime_state_for_devices(removed)
        elif action == "account_disabled" and account_id:
            disabled_devs = [
                dev.device_id
                for dev in self._store.list_devices()
                if dev.sora_account_id == account_id
            ]
            self._clear_runtime_state_for_devices(disabled_devs, keep_cooldowns=True)
        elif action == "permissions_updated" and account_id and permissions is not None:
            all_rooms = bool(permissions.get("all_rooms", False))
            allowed_area_ids = [
                str(a) for a in (permissions.get("allowed_area_ids") or ()) if isinstance(a, str)
            ]
            updated_ids = await self._store.async_sync_account_permissions(
                account_id,
                all_rooms=all_rooms,
                allowed_area_ids=allowed_area_ids,
            )
            if (
                self._store.get_policy().scope_for("door") != PUSH_SCOPE_ALL_USERS
                and not all_rooms
            ):
                allowed_set = set(allowed_area_ids)
                for timer_key in list(self._door_timers.keys()):
                    reg_dev_id, _ = timer_key
                    if reg_dev_id in updated_ids:
                        area_id = self._door_timer_areas.get(timer_key, UNASSIGNED_AREA_ID)
                        if (area_id or UNASSIGNED_AREA_ID) not in allowed_set:
                            self._cancel_door_timer(timer_key)
            if (
                self._store.get_policy().scope_for("soil_moisture_high") != PUSH_SCOPE_ALL_USERS
                and not all_rooms
            ):
                allowed_set = set(allowed_area_ids)
                for timer_key in list(self._soil_overwater_timers.keys()):
                    reg_dev_id, _ = timer_key
                    if reg_dev_id in updated_ids:
                        area_id = self._soil_overwater_timer_areas.get(timer_key, UNASSIGNED_AREA_ID)
                        if (area_id or UNASSIGNED_AREA_ID) not in allowed_set:
                            self._cancel_soil_overwater_timer(timer_key)

    def _clear_runtime_state_for_devices(
        self,
        device_ids: list[str],
        *,
        keep_cooldowns: bool = False,
    ) -> None:
        if not device_ids:
            return
        dev_set = set(device_ids)
        for timer_key in list(self._door_timers.keys()):
            if timer_key[0] in dev_set:
                self._cancel_door_timer(timer_key)
        for timer_key in list(self._soil_overwater_timers.keys()):
            if timer_key[0] in dev_set:
                self._cancel_soil_overwater_timer(timer_key)
        if not keep_cooldowns:
            for key in [k for k in self._water_level_overflow_alerted if k[0] in dev_set]:
                self._water_level_overflow_alerted.discard(key)
            for key in [k for k in self._water_level_low_alerted if k[0] in dev_set]:
                self._water_level_low_alerted.pop(key, None)
            for key in [k for k in self._soil_low_alerted if k[0] in dev_set]:
                self._soil_low_alerted.pop(key, None)
            for key in [k for k in self._soil_high_alerted if k[0] in dev_set]:
                self._soil_high_alerted.discard(key)
            for key in [k for k in self._vacuum_consumable_low_alerted if k[0] in dev_set]:
                self._vacuum_consumable_low_alerted.discard(key)
            for cd_key in list(self._last_sent_at.keys()):
                if cd_key[0] in dev_set:
                    self._last_sent_at.pop(cd_key, None)
            for fw_key in list(self._last_firmware_version_sent.keys()):
                if fw_key[0] in dev_set:
                    self._last_firmware_version_sent.pop(fw_key, None)

    @callback
    def _handle_state_changed(self, event: Event) -> None:
        data = event.data or {}
        entity_id = data.get("entity_id")
        new_state = data.get("new_state")
        old_state = data.get("old_state")
        if not isinstance(entity_id, str) or new_state is None:
            return
        self._hass.async_create_task(
            self.async_evaluate_state_change(entity_id, old_state, new_state)
        )

    async def async_evaluate_state_change(
        self,
        entity_id: str,
        old_state: State | None,
        new_state: State,
    ) -> None:
        """Evaluate one entity state change across device_offline, battery_low, and device alerts."""
        meta = self._resolve_entity_metadata(entity_id, new_state)
        state_str = str(getattr(new_state, "state", "") or "").strip().lower()
        old_str = str(getattr(old_state, "state", "") or "").strip().lower() if old_state else ""

        # 1. Always evaluate `device_offline` & `battery_low` first so history is recorded
        # even when FCM is not configured or no Android push device is registered yet.
        self._evaluate_device_offline_transition(
            meta=meta,
            old_str=old_str,
            new_str=state_str,
        )
        if state_str not in {"", "unknown", "unavailable"}:
            await self._evaluate_battery_low_transition(
                meta=meta,
                new_str=state_str,
            )

        if state_str in {"", "unknown", "unavailable"}:
            return

        config = self._store.get_config()
        if config is None:
            return
        devices = self._store.list_devices()
        if not devices:
            return

        transition_event_ids: dict[str, str] = {}
        for reg_dev in devices:
            if not reg_dev.enabled or not reg_dev.fcm_token:
                continue
            is_active, all_rooms, allowed_areas = await self._async_resolve_live_auth(reg_dev)
            if not is_active:
                continue
            area_allowed = self._check_area_allowed(meta.area_id, all_rooms, allowed_areas)
            await self._evaluate_for_device(
                reg_dev=reg_dev,
                meta=meta,
                old_str=old_str,
                new_str=state_str,
                old_state=old_state,
                new_state=new_state,
                area_allowed=area_allowed,
                transition_event_ids=transition_event_ids,
            )

    async def _async_resolve_live_auth(
        self, reg_dev: RegisteredPushDevice
    ) -> tuple[bool, bool, tuple[str, ...]]:
        """Resolve live access context `(is_active, all_rooms, allowed_area_ids)`."""
        if reg_dev.sora_account_id:
            domain_data = self._hass.data.get(DOMAIN) if isinstance(getattr(self._hass, "data", None), dict) else None
            auth_mgr = domain_data.get("auth_manager") if isinstance(domain_data, dict) else None
            if auth_mgr is not None and hasattr(auth_mgr, "get_live_access_context"):
                is_active, all_rooms, allowed_areas, _ = auth_mgr.get_live_access_context(
                    reg_dev.sora_account_id,
                    reg_dev.sora_session_id,
                )
                return is_active, all_rooms, allowed_areas
            return True, reg_dev.all_rooms, tuple(reg_dev.allowed_area_ids)

        if reg_dev.ha_user_id:
            auth_api = getattr(self._hass, "auth", None)
            get_user = getattr(auth_api, "async_get_user", None) if auth_api is not None else None
            if callable(get_user):
                try:
                    ha_user = await get_user(reg_dev.ha_user_id)
                    if ha_user is None or not getattr(ha_user, "is_active", True):
                        return False, False, ()
                except Exception:
                    pass
            return True, True, ()
        return True, reg_dev.all_rooms, tuple(reg_dev.allowed_area_ids)

    def _check_area_allowed(
        self,
        area_id: str,
        all_rooms: bool,
        allowed_areas: tuple[str, ...] | list[str],
    ) -> bool:
        if all_rooms:
            return True
        norm_area = area_id or UNASSIGNED_AREA_ID
        return norm_area in allowed_areas

    def _resolve_effective_user_prefs(
        self,
        reg_dev: RegisteredPushDevice,
    ) -> tuple[list[str], int, dict[str, list[str]], dict[str, list[str]], dict[str, int]]:
        """Resolve `(alert_groups, cooldown_seconds, muted_error_codes, enabled_error_codes, group_muted_until)`."""
        user_key = build_push_user_key(reg_dev.ha_user_id, reg_dev.sora_account_id)
        prefs = self._store.get_user_prefs(user_key)
        if prefs is not None and prefs.updated_at > 0 and prefs.updated_at >= reg_dev.updated_at:
            return (
                prefs.alert_groups,
                prefs.cooldown_seconds,
                prefs.device_muted_error_codes,
                prefs.device_enabled_error_codes,
                prefs.group_muted_until,
            )
        return (
            reg_dev.alert_groups,
            reg_dev.cooldown_seconds,
            reg_dev.thresholds.device_muted_error_codes,
            reg_dev.thresholds.device_enabled_error_codes,
            reg_dev.group_muted_until,
        )

    def _can_deliver_alert(
        self,
        reg_dev: RegisteredPushDevice,
        error_code: str,
        meta: _EntityMetadata,
        area_allowed: bool,
        *,
        opt_in_required: bool = False,
    ) -> bool:
        group = error_code_to_group(error_code)
        if group is None:
            return False
        policy = self._store.get_policy()
        if policy.scope_for(group) == PUSH_SCOPE_ROOM_SCOPED and not area_allowed:
            return False
        now_ms = int(time.time() * 1000)
        if group in PUSH_MANDATORY_GROUPS:
            return policy.is_mandatory_effectively_enabled(group, now_ms)
        effective_groups, _, _, _, effective_group_muted_until = self._resolve_effective_user_prefs(reg_dev)
        if group not in effective_groups:
            return False
        if int(effective_group_muted_until.get(group) or 0) > now_ms:
            return False
        if opt_in_required:
            return self._is_error_code_opt_in_enabled_for_device(
                reg_dev, error_code, meta.device_id, meta.entity_id
            )
        return not self._is_error_code_muted_for_device(
            reg_dev, error_code, meta.device_id, meta.entity_id
        )

    def _resolve_device_threshold(
        self,
        reg_dev: RegisteredPushDevice,
        category: str,
        *device_keys: str,
    ) -> dict[str, Any]:
        """Resolve per-device threshold: HomeDeviceThresholds -> reg_dev fallback -> empty."""
        shared = self._store.get_shared_thresholds()
        shared_map = getattr(shared, category, {})
        if isinstance(shared_map, dict):
            for key in device_keys:
                if key and key in shared_map:
                    return dict(shared_map[key])
        dev_map = getattr(reg_dev.thresholds, category, {})
        if isinstance(dev_map, dict):
            for key in device_keys:
                if key and key in dev_map:
                    return dict(dev_map[key])
        return {}

    def _is_error_code_muted_for_device(
        self,
        reg_dev: RegisteredPushDevice,
        error_code: str,
        *device_keys: str,
    ) -> bool:
        _, _, muted_map, _, _ = self._resolve_effective_user_prefs(reg_dev)
        if not muted_map:
            return False
        for key in device_keys:
            if key and error_code in muted_map.get(key, ()):
                return True
        return False

    def _is_error_code_opt_in_enabled_for_device(
        self,
        reg_dev: RegisteredPushDevice,
        error_code: str,
        *device_keys: str,
    ) -> bool:
        _, _, _, enabled_map, _ = self._resolve_effective_user_prefs(reg_dev)
        if not enabled_map:
            return False
        for key in device_keys:
            if key and error_code in enabled_map.get(key, ()):
                return True
        return False

    def _resolve_entity_metadata(self, entity_id: str, state: State | None) -> _EntityMetadata:
        domain = entity_id.split(".", 1)[0].lower() if "." in entity_id else ""
        attrs = getattr(state, "attributes", {}) or {} if state is not None else {}
        device_class = attrs.get("device_class")
        if isinstance(device_class, str):
            device_class = device_class.strip().lower()
        else:
            device_class = None

        raw_friendly_name = str(attrs.get("friendly_name") or "").strip()
        friendly_name = raw_friendly_name or entity_id
        device_id = entity_id
        device_name = friendly_name
        area_id = UNASSIGNED_AREA_ID
        room_name = ""
        platform: str | None = None
        has_real_device = False
        translation_key: str | None = None

        try:
            ent_reg = er.async_get(self._hass)
            dev_reg = dr.async_get(self._hass)
            area_reg = ar.async_get(self._hass)
            ent_entry = ent_reg.async_get(entity_id) if ent_reg else None
            if ent_entry is not None:
                raw_platform = getattr(ent_entry, "platform", None)
                if isinstance(raw_platform, str) and raw_platform.strip():
                    platform = raw_platform.strip().lower()
                raw_tk = getattr(ent_entry, "translation_key", None)
                if isinstance(raw_tk, str) and raw_tk.strip():
                    translation_key = raw_tk.strip().lower()
                if ent_entry.area_id:
                    area_id = ent_entry.area_id
                if ent_entry.device_id:
                    device_id = ent_entry.device_id
                    dev_entry = dev_reg.async_get(ent_entry.device_id) if dev_reg else None
                    if dev_entry is not None:
                        has_real_device = True
                        device_name = (
                            dev_entry.name_by_user
                            or dev_entry.name
                            or friendly_name
                        )
                        if area_id == UNASSIGNED_AREA_ID and dev_entry.area_id:
                            area_id = dev_entry.area_id
                        elif area_id == UNASSIGNED_AREA_ID and getattr(dev_entry, "via_device_id", None) and dev_reg is not None:
                            parent_dev = dev_reg.async_get(dev_entry.via_device_id)
                            if parent_dev is not None and getattr(parent_dev, "area_id", None):
                                area_id = parent_dev.area_id
                if device_class is None and getattr(ent_entry, "device_class", None):
                    device_class = str(ent_entry.device_class).strip().lower()
                if device_class is None and getattr(ent_entry, "original_device_class", None):
                    device_class = str(ent_entry.original_device_class).strip().lower()

            if area_id != UNASSIGNED_AREA_ID and area_reg is not None:
                area_entry = area_reg.async_get_area(area_id)
                if area_entry is not None and area_entry.name:
                    room_name = area_entry.name
        except Exception:  # pragma: no cover - defensive when registries aren't mounted
            pass

        return _EntityMetadata(
            entity_id=entity_id,
            domain=domain,
            device_id=device_id,
            device_name=device_name,
            area_id=area_id,
            room_name=room_name,
            device_class=device_class,
            platform=platform,
            has_real_device=has_real_device,
            friendly_name=raw_friendly_name,
            translation_key=translation_key,
        )

    def _collect_device_entities(self, ha_device_id: str) -> list[Any]:
        try:
            ent_reg = er.async_get(self._hass)
            if ent_reg is None:
                return []
            if callable(getattr(er, "async_entries_for_device", None)):
                entries = list(er.async_entries_for_device(ent_reg, ha_device_id))
            else:
                entries = [
                    e for e in ent_reg.entities.values() if e.device_id == ha_device_id
                ]
            return [e for e in entries if getattr(e, "disabled_by", None) is None]
        except Exception:
            return []

    def _entity_device_class(self, entry: Any) -> str:
        st = self._hass.states.get(entry.entity_id)
        attrs = getattr(st, "attributes", {}) or {} if st is not None else {}
        dc = (
            attrs.get("device_class")
            or getattr(entry, "device_class", None)
            or getattr(entry, "original_device_class", None)
        )
        return str(dc).strip().lower() if dc else ""

    def _is_excluded_health_device(self, entity_id: str, ha_device_id: str) -> bool:
        try:
            ent_reg = er.async_get(self._hass)
            if ent_reg is not None:
                ent_entry = ent_reg.async_get(entity_id)
                if ent_entry is not None:
                    platform = str(getattr(ent_entry, "platform", "") or "").strip().lower()
                    if platform in EXCLUDED_HEALTH_PLATFORMS:
                        return True
                for sibling in self._collect_device_entities(ha_device_id):
                    sib_platform = str(getattr(sibling, "platform", "") or "").strip().lower()
                    if sib_platform in EXCLUDED_HEALTH_PLATFORMS:
                        return True
            if ha_device_id:
                dev_reg = dr.async_get(self._hass)
                dev_entry = dev_reg.async_get(ha_device_id) if dev_reg is not None else None
                if dev_entry is not None:
                    if getattr(dev_entry, "disabled_by", None) is not None:
                        return True
                    for ident in getattr(dev_entry, "identifiers", ()) or ():
                        if isinstance(ident, (tuple, list)) and len(ident) >= 1:
                            if str(ident[0] or "").strip().lower() in EXCLUDED_HEALTH_PLATFORMS:
                                return True
        except Exception:
            return False
        return False

    def _device_has_domain(self, ha_device_id: str, domain: str, fallback_domain: str = "") -> bool:
        if fallback_domain == domain:
            return True
        if not ha_device_id:
            return False
        return any(e.domain == domain for e in self._collect_device_entities(ha_device_id))

    def _device_has_valve(self, ha_device_id: str, meta: _EntityMetadata) -> bool:
        if meta.domain == "valve":
            return True
        if not ha_device_id:
            return False
        for e in self._collect_device_entities(ha_device_id):
            if e.domain == "valve":
                return True
            if e.domain == "switch" and _has_override_type_label(getattr(e, "labels", ()), "valve"):
                return True
        return False

    def _collect_device_context_texts(
        self,
        ha_device_id: str,
        meta: _EntityMetadata | None = None,
        entries: list[Any] | None = None,
        dev_entry: Any | None = None,
    ) -> tuple[list[Any], str]:
        dev_entries = entries if entries is not None else (
            self._collect_device_entities(ha_device_id) if ha_device_id else []
        )
        parts: list[str] = []
        if meta is not None:
            parts.extend((meta.entity_id, meta.device_name))
        for entry in dev_entries:
            eid = str(getattr(entry, "entity_id", "") or "")
            if eid:
                parts.append(eid)
        if dev_entry is None and ha_device_id:
            try:
                dev_reg = dr.async_get(self._hass)
                if dev_reg is not None:
                    dev_entry = dev_reg.async_get(ha_device_id)
            except Exception:
                dev_entry = None
        if dev_entry is not None:
            parts.extend(
                str(x or "")
                for x in (
                    getattr(dev_entry, "name_by_user", None),
                    getattr(dev_entry, "name", None),
                    getattr(dev_entry, "model", None),
                    getattr(dev_entry, "manufacturer", None),
                )
            )
        return dev_entries, " ".join(parts).lower()

    def _is_water_level_device(
        self,
        ha_device_id: str,
        meta: _EntityMetadata | None = None,
        entries: list[Any] | None = None,
        dev_entry: Any | None = None,
    ) -> bool:
        dev_entries, dev_text = self._collect_device_context_texts(
            ha_device_id, meta=meta, entries=entries, dev_entry=dev_entry
        )
        if meta is not None and meta.domain in {"humidifier", "vacuum"}:
            return False
        if any(getattr(e, "domain", None) in {"humidifier", "vacuum"} for e in dev_entries):
            return False
        excluded_prefixes = ("sensor.hum_", "binary_sensor.hum_", "binary_sensor.dehum_")
        if meta is not None and meta.entity_id.lower().startswith(excluded_prefixes):
            return False
        if any(str(getattr(e, "entity_id", "") or "").lower().startswith(excluded_prefixes) for e in dev_entries):
            return False
        if any(tok in dev_text for tok in WATER_LEVEL_EXCLUDED_TOKENS):
            return False

        for entry in dev_entries:
            if _has_override_type_label(getattr(entry, "labels", ()), "water_level_sensor"):
                return True
            if getattr(entry, "domain", None) == "sensor" and self._entity_device_class(entry) == "volume_storage":
                return True
        if meta is not None and meta.domain == "sensor" and meta.device_class == "volume_storage":
            return True
        if any(tok in dev_text for tok in WATER_LEVEL_TOKENS):
            return True
        has_distance = (
            (meta is not None and meta.domain == "sensor" and meta.device_class == "distance")
            or any(
                getattr(e, "domain", None) == "sensor" and self._entity_device_class(e) == "distance"
                for e in dev_entries
            )
        )
        if has_distance and any(
            tok in dev_text for tok in ("tank", "water", "bon", "be_nuoc", "sump", "cistern")
        ):
            return True
        return False

    def _is_soil_moisture_device(
        self,
        ha_device_id: str,
        meta: _EntityMetadata | None = None,
        entries: list[Any] | None = None,
        dev_entry: Any | None = None,
    ) -> bool:
        dev_entries, dev_text = self._collect_device_context_texts(
            ha_device_id, meta=meta, entries=entries, dev_entry=dev_entry
        )
        if self._is_water_level_device(ha_device_id, meta=meta, entries=dev_entries, dev_entry=dev_entry):
            return False
        for entry in dev_entries:
            if _has_override_type_label(getattr(entry, "labels", ()), "soil_moisture_sensor"):
                return True
            if getattr(entry, "domain", None) == "sensor" and self._entity_device_class(entry) in {
                "moisture",
                "conductivity",
            }:
                return True
        if meta is not None and meta.domain == "sensor" and meta.device_class in {
            "moisture",
            "conductivity",
        }:
            return True
        return any(tok in dev_text for tok in SOIL_MOISTURE_TOKENS)

    def _is_printer_3d_device(
        self,
        ha_device_id: str,
        meta: _EntityMetadata | None = None,
        entries: list[Any] | None = None,
        dev_entry: Any | None = None,
    ) -> bool:
        if meta is not None:
            if (meta.platform or "").strip().lower() in PRINTER_3D_PLATFORMS:
                return True
            if (meta.translation_key or "").strip().lower() in PRINTER_3D_TRANSLATION_KEYS:
                return True
            if _matches_printer_3d_entity_id(meta.entity_id):
                return True
            if _matches_printer_3d_text(meta.device_name) or _matches_printer_3d_text(meta.friendly_name):
                return True
            try:
                ent_reg = er.async_get(self._hass)
                ent_entry = ent_reg.async_get(meta.entity_id) if ent_reg is not None else None
            except Exception:
                ent_entry = None
            if ent_entry is not None:
                if str(getattr(ent_entry, "platform", "") or "").strip().lower() in PRINTER_3D_PLATFORMS:
                    return True
                if _has_override_type_label(getattr(ent_entry, "labels", ()), "printer_3d"):
                    return True
                if str(getattr(ent_entry, "translation_key", "") or "").strip().lower() in PRINTER_3D_TRANSLATION_KEYS:
                    return True

        dev_entries, dev_text = self._collect_device_context_texts(
            ha_device_id, meta=meta, entries=entries, dev_entry=dev_entry
        )
        for entry in dev_entries:
            plat = str(getattr(entry, "platform", "") or "").strip().lower()
            if plat in PRINTER_3D_PLATFORMS:
                return True
            if _has_override_type_label(getattr(entry, "labels", ()), "printer_3d"):
                return True
            tk = str(getattr(entry, "translation_key", "") or "").strip().lower()
            if tk in PRINTER_3D_TRANSLATION_KEYS:
                return True
            if _matches_printer_3d_entity_id(str(getattr(entry, "entity_id", "") or "")):
                return True
        if any(tok in dev_text for tok in PRINTER_3D_ENTITY_TOKENS) or _matches_printer_3d_text(dev_text):
            return True

        try:
            dev_reg = dr.async_get(self._hass)
        except Exception:
            dev_reg = None
        if dev_reg is not None:
            visited: set[str] = set()
            cursor_id = ha_device_id
            while cursor_id and cursor_id not in visited:
                visited.add(cursor_id)
                cur_dev = dev_reg.async_get(cursor_id)
                if cur_dev is None:
                    break
                if _has_override_type_label(getattr(cur_dev, "labels", ()), "printer_3d"):
                    return True
                for ident in getattr(cur_dev, "identifiers", ()) or ():
                    if isinstance(ident, (list, tuple)) and ident:
                        ident_dom = str(ident[0] or "").strip().lower()
                        if ident_dom in PRINTER_3D_PLATFORMS or "bambu" in ident_dom:
                            return True
                mfg = str(getattr(cur_dev, "manufacturer", "") or "").lower()
                if any(tok in mfg for tok in PRINTER_3D_MANUFACTURER_TOKENS):
                    return True
                cur_dev_text = " ".join(
                    str(x or "")
                    for x in (
                        getattr(cur_dev, "name_by_user", None),
                        getattr(cur_dev, "name", None),
                        getattr(cur_dev, "model", None),
                    )
                )
                if _matches_printer_3d_text(cur_dev_text):
                    return True
                parent_id = getattr(cur_dev, "via_device_id", None)
                if parent_id and parent_id not in visited:
                    parent_entries = self._collect_device_entities(parent_id)
                    for pe in parent_entries:
                        if str(getattr(pe, "platform", "") or "").strip().lower() in PRINTER_3D_PLATFORMS:
                            return True
                        if _has_override_type_label(getattr(pe, "labels", ()), "printer_3d"):
                            return True
                        if str(getattr(pe, "translation_key", "") or "").strip().lower() in PRINTER_3D_TRANSLATION_KEYS:
                            return True
                        pe_id = str(getattr(pe, "entity_id", "") or "").lower()
                        if _matches_printer_3d_entity_id(pe_id):
                            return True
                cursor_id = parent_id or ""
        return False

    def _is_ams_device(self, ha_device_id: str, meta: _EntityMetadata | None = None) -> bool:
        dev_entries, dev_text = self._collect_device_context_texts(ha_device_id, meta=meta)
        if (
            PRINTER_3D_AMS_WORD_REGEX.search(dev_text) is not None
            or "external spool" in dev_text
            or "filament" in dev_text
        ):
            return True
        for entry in dev_entries:
            eid = str(getattr(entry, "entity_id", "") or "").lower()
            if (
                PRINTER_3D_TRAY_REGEX.search(eid) is not None
                or PRINTER_3D_AMS_ENTITY_REGEX.search(eid) is not None
                or _is_ams_humidity_index_entity(eid, entry)
            ):
                return True
        return False

    def _is_doorbell_device(self, ha_device_id: str, meta: _EntityMetadata) -> bool:
        if meta.device_class == "doorbell":
            return True
        entries = self._collect_device_entities(ha_device_id) if ha_device_id else []
        if any(self._entity_device_class(entry) == "doorbell" for entry in entries):
            return True
        text_parts: list[str] = [meta.entity_id, meta.device_name]
        try:
            dev_reg = dr.async_get(self._hass)
            dev_entry = dev_reg.async_get(ha_device_id) if dev_reg is not None and ha_device_id else None
            if dev_entry is not None:
                text_parts.extend(
                    str(x or "")
                    for x in (
                        getattr(dev_entry, "name_by_user", None),
                        getattr(dev_entry, "name", None),
                        getattr(dev_entry, "model", None),
                        getattr(dev_entry, "manufacturer", None),
                    )
                )
        except Exception:
            pass
        dev_text = " ".join(text_parts).lower()
        has_alarm_excl = any(tok in dev_text for tok in DOORBELL_ALARM_EXCLUSION_TOKENS)
        if any(tok in dev_text for tok in DOORBELL_TOKENS):
            if meta.domain == "siren" and has_alarm_excl and "doorbell" not in meta.entity_id.lower():
                return False
            return True
        has_siren = meta.domain == "siren" or any(entry.domain == "siren" for entry in entries)
        if has_siren and any(tok in dev_text for tok in CHIME_TOKENS) and not has_alarm_excl:
            return True
        return False

    def _device_has_doorbell_trigger(self, ha_device_id: str) -> bool:
        if not ha_device_id:
            return False
        for entry in self._collect_device_entities(ha_device_id):
            if entry.domain in {"event", "binary_sensor"} and self._entity_device_class(entry) == "doorbell":
                return True
            if entry.domain == "sensor" and entry.entity_id.lower().endswith("_action"):
                return True
        return False

    def _is_eligible_offline_device(self, meta: _EntityMetadata) -> bool:
        """Return True ONLY for SAFETY devices, CAMERA devices, or HUB devices."""
        if not meta.has_real_device or not meta.device_id:
            return False
        if self._is_excluded_health_device(meta.entity_id, meta.device_id):
            return False
        dev_reg = dr.async_get(self._hass)
        dev_entry = dev_reg.async_get(meta.device_id) if dev_reg is not None else None
        if dev_entry is None or getattr(dev_entry, "disabled_by", None) is not None:
            return False

        entries = self._collect_device_entities(meta.device_id)
        if self._is_printer_3d_device(meta.device_id, meta=meta, entries=entries, dev_entry=dev_entry):
            return False
        if self._is_water_level_device(meta.device_id, meta=meta, entries=entries, dev_entry=dev_entry):
            return True
        is_doorbell = self._is_doorbell_device(meta.device_id, meta)
        for entry in entries:
            eid_lower = entry.entity_id.lower()
            dc = self._entity_device_class(entry)
            # 1. SAFETY group device
            if entry.domain in {"water_heater", "valve"} or (
                entry.domain == "siren" and not is_doorbell
            ):
                return True
            if entry.domain == "switch" and _has_override_type_label(getattr(entry, "labels", ()), "valve"):
                return True
            if entry.domain == "binary_sensor":
                if not any(tok in eid_lower for tok in (*WATER_FULL_TOKENS, *WATER_EMPTY_TOKENS)):
                    if dc in SAFETY_DEVICE_CLASSES:
                        return True
                if "overload" in eid_lower or "overcurrent" in eid_lower:
                    return True
                if dc == "problem" and self._is_problem_entity_overload_capable(meta.device_id):
                    return True
            if entry.domain == "sensor" and dc == "current":
                return True
            # 2. CAMERA category
            if entry.domain == "camera":
                return True
            # 3. HUB category via remote domain or hub token in entity
            if entry.domain == "remote":
                return True
            if any(tok in eid_lower for tok in HUB_TOKENS):
                return True

        # 3b. HUB category via child via_device_id or device name/model
        if dev_reg is not None and hasattr(dev_reg, "devices"):
            for child in dev_reg.devices.values():
                if getattr(child, "via_device_id", None) == meta.device_id:
                    return True
        dev_text = " ".join(
            str(x or "").lower()
            for x in (
                getattr(dev_entry, "name_by_user", None),
                getattr(dev_entry, "name", None),
                getattr(dev_entry, "model", None),
            )
        )
        return any(tok in dev_text for tok in HUB_TOKENS)

    def _is_device_fully_unavailable(
        self,
        ha_device_id: str,
        current_entity_id: str,
        current_state_str: str | None = None,
    ) -> bool:
        entries = self._collect_device_entities(ha_device_id)
        if not entries:
            return current_state_str == "unavailable"
        functional = [
            e
            for e in entries
            if e.domain != "update" and getattr(e, "entity_category", None) not in {"diagnostic", "config"}
        ]
        targets = functional if functional else [e for e in entries if e.domain != "update"]
        if not targets:
            return current_state_str == "unavailable"
        for e in targets:
            if e.entity_id == current_entity_id and current_state_str is not None:
                st_str = current_state_str
            else:
                st = self._hass.states.get(e.entity_id)
                st_str = str(getattr(st, "state", "") or "").strip().lower() if st else "unavailable"
            if st_str != "unavailable":
                return False
        return True

    def _evaluate_device_offline_transition(
        self,
        *,
        meta: _EntityMetadata,
        old_str: str,
        new_str: str,
    ) -> None:
        if not meta.has_real_device or not meta.device_id:
            return
        dev_id = meta.device_id
        if new_str != "unavailable":
            cancel = self._offline_timers.pop(dev_id, None)
            if cancel is not None:
                cancel()
            self._pending_offline_batch = [
                item for item in self._pending_offline_batch if item["ha_device_id"] != dev_id
            ]
            self._offline_alerted_devices.discard(dev_id)
            for cd_key in list(self._last_sent_at.keys()):
                if cd_key[1] == dev_id and cd_key[3] == "device_offline":
                    self._last_sent_at.pop(cd_key, None)
            return

        if not self._is_eligible_offline_device(meta):
            return
        if old_str == "unavailable":
            return
        if self._startup_grace_seconds > 0 and (
            time.monotonic() - self._started_at_monotonic
        ) < self._startup_grace_seconds:
            return
        if dev_id in self._offline_timers or dev_id in self._offline_alerted_devices:
            return
        if not self._is_device_fully_unavailable(dev_id, meta.entity_id, new_str):
            return

        delay_minutes = self._store.get_policy().offline_delay_minutes

        @callback
        def _on_offline_expired(_now: Any) -> None:
            self._offline_timers.pop(dev_id, None)
            if not self._is_device_fully_unavailable(dev_id, meta.entity_id):
                return
            self._offline_alerted_devices.add(dev_id)
            self._queue_offline_notification(
                ha_device_id=dev_id,
                device_name=meta.device_name,
                room_name=meta.room_name,
                area_id=meta.area_id,
                entity_id=meta.entity_id,
                delay_minutes=delay_minutes,
            )

        self._offline_timers[dev_id] = async_call_later(
            self._hass,
            timedelta(minutes=delay_minutes),
            _on_offline_expired,
        )

    def _queue_offline_notification(
        self,
        *,
        ha_device_id: str,
        device_name: str,
        room_name: str,
        area_id: str,
        entity_id: str,
        delay_minutes: int,
    ) -> None:
        self._pending_offline_batch = [
            item for item in self._pending_offline_batch if item["ha_device_id"] != ha_device_id
        ]
        self._pending_offline_batch.append(
            {
                "ha_device_id": ha_device_id,
                "device_name": device_name,
                "room_name": room_name,
                "area_id": area_id,
                "entity_id": entity_id,
                "delay_minutes": str(delay_minutes),
            }
        )
        if self._offline_batch_timer is None:
            @callback
            def _on_batch_window(_now: Any) -> None:
                self._offline_batch_timer = None
                self._hass.async_create_task(self._async_flush_offline_batch())

            self._offline_batch_timer = async_call_later(
                self._hass,
                timedelta(seconds=self._offline_batch_window_seconds),
                _on_batch_window,
            )

    async def _async_flush_offline_batch(self) -> None:
        items = list(self._pending_offline_batch)
        self._pending_offline_batch.clear()
        if not items:
            return

        now_ms = int(time.time() * 1000)
        # Always record individual device_offline history entries per device
        event_ids: dict[str, str] = {}
        for item in items:
            eid = f"evt_off_{uuid.uuid4().hex[:10]}"
            event_ids[item["ha_device_id"]] = eid
            if self._history_store is not None:
                await self._history_store.async_record(
                    NotificationHistoryEntry(
                        event_id=eid,
                        alert_group=PUSH_GROUP_SYSTEM,
                        error_code="device_offline",
                        error_detail="single",
                        alert_type="device_offline",
                        severity="system",
                        source="push_device",
                        ha_device_id=item["ha_device_id"],
                        device_name=item["device_name"],
                        room_name=item["room_name"],
                        area_id=item["area_id"],
                        entity_id=item["entity_id"],
                        metric_value=item["delay_minutes"],
                        metric_unit="min",
                        safety_kind="single",
                        triggered_at_epoch_ms=now_ms,
                        is_test=False,
                        visibility="policy",
                    )
                )

        config = self._store.get_config()
        if config is None:
            return
        devices = self._store.list_devices()
        if not devices:
            return

        for reg_dev in devices:
            if not reg_dev.enabled or not reg_dev.fcm_token:
                continue
            is_active, all_rooms, allowed_areas = await self._async_resolve_live_auth(reg_dev)
            if not is_active:
                continue
            policy = self._store.get_policy()
            scope = policy.scope_for(PUSH_GROUP_SYSTEM)
            visible_items: list[dict[str, str]] = []
            for item in items:
                area_allowed = self._check_area_allowed(item["area_id"], all_rooms, allowed_areas)
                if scope == PUSH_SCOPE_ROOM_SCOPED and not area_allowed:
                    continue
                pseudo_meta = _EntityMetadata(
                    entity_id=item["entity_id"],
                    domain="",
                    device_id=item["ha_device_id"],
                    device_name=item["device_name"],
                    area_id=item["area_id"],
                    room_name=item["room_name"],
                    device_class=None,
                )
                if self._can_deliver_alert(reg_dev, "device_offline", pseudo_meta, area_allowed):
                    visible_items.append({**item, "_area_allowed": "true" if area_allowed else "false"})

            if not visible_items:
                continue

            if len(visible_items) >= PUSH_OFFLINE_BATCH_MIN_DEVICES:
                names = ", ".join(it["device_name"] for it in visible_items[:2])
                batch_event_id = f"evt_off_batch_{uuid.uuid4().hex[:8]}"
                payload = {
                    "schema_version": "2",
                    "alert_group": PUSH_GROUP_SYSTEM,
                    "error_code": "device_offline",
                    "error_detail": "batch",
                    "alert_type": "device_offline",
                    "safety_kind": "batch",
                    "severity": "system",
                    "event_id": batch_event_id,
                    "ha_device_id": "",
                    "device_name": names,
                    "room_name": "",
                    "entity_id": "",
                    "action_kind": "",
                    "action_entity_id": "",
                    "metric_value": str(len(visible_items)),
                    "metric_unit": "min",
                    "area_access": "true",
                    "triggered_at_epoch_ms": str(now_ms),
                    "is_test": "false",
                }
                res = await self._fcm_client.async_send_data_message(
                    config,
                    fcm_token=reg_dev.fcm_token,
                    data=payload,
                    high_priority=False,
                    platform=reg_dev.platform,
                    locale=reg_dev.locale,
                )
                await self._store.async_mark_push_result(
                    reg_dev.device_id,
                    success=res.success,
                    error=res.error_message,
                    remove_if_unregistered=res.should_remove_token,
                )
            else:
                for it in visible_items:
                    payload = {
                        "schema_version": "2",
                        "alert_group": PUSH_GROUP_SYSTEM,
                        "error_code": "device_offline",
                        "error_detail": "single",
                        "alert_type": "device_offline",
                        "safety_kind": "single",
                        "severity": "system",
                        "event_id": event_ids[it["ha_device_id"]],
                        "ha_device_id": it["ha_device_id"],
                        "device_name": it["device_name"],
                        "room_name": it["room_name"],
                        "entity_id": it["entity_id"],
                        "action_kind": "",
                        "action_entity_id": "",
                        "metric_value": it["delay_minutes"],
                        "metric_unit": "min",
                        "area_access": it["_area_allowed"],
                        "triggered_at_epoch_ms": str(now_ms),
                        "is_test": "false",
                    }
                    res = await self._fcm_client.async_send_data_message(
                        config,
                        fcm_token=reg_dev.fcm_token,
                        data=payload,
                        high_priority=False,
                        platform=reg_dev.platform,
                        locale=reg_dev.locale,
                    )
                    await self._store.async_mark_push_result(
                        reg_dev.device_id,
                        success=res.success,
                        error=res.error_message,
                        remove_if_unregistered=res.should_remove_token,
                    )

    async def _evaluate_battery_low_transition(
        self,
        *,
        meta: _EntityMetadata,
        new_str: str,
    ) -> None:
        if not meta.has_real_device or not meta.device_id:
            return
        if meta.domain != "sensor" or meta.device_class != "battery":
            return
        if self._is_excluded_health_device(meta.entity_id, meta.device_id):
            return
        num_val = _parse_float(new_str)
        if num_val is None:
            return
        if num_val >= PUSH_BATTERY_RECOVERY_HYSTERESIS:
            self._battery_alerted.discard(meta.entity_id)
            for cd_key in list(self._last_sent_at.keys()):
                if cd_key[2] == meta.entity_id and cd_key[3] == "battery_low":
                    self._last_sent_at.pop(cd_key, None)
            return
        if num_val > PUSH_BATTERY_LOW_THRESHOLD:
            return
        if meta.entity_id in self._battery_alerted:
            return

        self._battery_alerted.add(meta.entity_id)
        now_ms = int(time.time() * 1000)
        event_id = f"evt_bat_{uuid.uuid4().hex[:10]}"
        pct_text = f"{num_val:.0f}"
        if self._history_store is not None:
            await self._history_store.async_record(
                NotificationHistoryEntry(
                    event_id=event_id,
                    alert_group=PUSH_GROUP_SYSTEM,
                    error_code="battery_low",
                    error_detail="",
                    alert_type="battery_low",
                    severity="system",
                    source="push_device",
                    ha_device_id=meta.device_id,
                    device_name=meta.device_name,
                    room_name=meta.room_name,
                    area_id=meta.area_id,
                    entity_id=meta.entity_id,
                    metric_value=pct_text,
                    metric_unit="%",
                    triggered_at_epoch_ms=now_ms,
                    is_test=False,
                    visibility="policy",
                )
            )

        config = self._store.get_config()
        if config is None:
            return
        for reg_dev in self._store.list_devices():
            if not reg_dev.enabled or not reg_dev.fcm_token:
                continue
            is_active, all_rooms, allowed_areas = await self._async_resolve_live_auth(reg_dev)
            if not is_active:
                continue
            area_allowed = self._check_area_allowed(meta.area_id, all_rooms, allowed_areas)
            if not self._can_deliver_alert(reg_dev, "battery_low", meta, area_allowed):
                continue
            await self._dispatch_if_ready(
                reg_dev=reg_dev,
                error_code="battery_low",
                meta=meta,
                metric_value=pct_text,
                metric_unit="%",
                area_allowed=area_allowed,
                shared_event_id=event_id,
                skip_history_record=True,
            )

    async def _evaluate_for_device(
        self,
        *,
        reg_dev: RegisteredPushDevice,
        meta: _EntityMetadata,
        old_str: str,
        new_str: str,
        old_state: State | None = None,
        new_state: State,
        area_allowed: bool = True,
        transition_event_ids: dict[str, str] | None = None,
    ) -> None:
        attrs = getattr(new_state, "attributes", {}) or {}
        event_id_map = transition_event_ids if transition_event_ids is not None else {}
        eid_lower = meta.entity_id.lower()

        def _shared_event_id(alert_key: str) -> str:
            existing = event_id_map.get(alert_key)
            if existing is None:
                existing = f"evt_{uuid.uuid4().hex[:12]}"
                event_id_map[alert_key] = existing
            return existing

        # 1. Siren triggered (skip security alarm push when entity belongs to a standalone doorbell)
        if meta.domain == "siren":
            if self._is_doorbell_device(meta.device_id, meta):
                if self._device_has_doorbell_trigger(meta.device_id):
                    return
                if not self._can_deliver_alert(reg_dev, "doorbell_ring", meta, area_allowed):
                    return
                if new_str == "on" and old_str != "on":
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="doorbell_ring",
                        error_detail="chime",
                        meta=meta,
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("doorbell_ring"),
                    )
                elif new_str == "off":
                    self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "doorbell_ring")
                return
            if not self._can_deliver_alert(reg_dev, "siren", meta, area_allowed):
                return
            if new_str == "on" and old_str != "on":
                await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="siren",
                    meta=meta,
                    action_kind="turn_off_siren",
                    action_entity_id=meta.entity_id,
                    area_allowed=area_allowed,
                    shared_event_id=_shared_event_id("siren"),
                )
            elif new_str == "off":
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "siren")
            return

        # 1b. Standalone doorbell button / visitor sensor / Z2M action transition
        is_doorbell_event = meta.domain == "event" and meta.device_class == "doorbell"
        is_doorbell_binary = meta.domain == "binary_sensor" and meta.device_class == "doorbell"
        is_doorbell_action_sensor = (
            meta.domain == "sensor"
            and eid_lower.endswith("_action")
            and self._is_doorbell_device(meta.device_id, meta)
        )
        if is_doorbell_event:
            if old_state is None or new_str == old_str:
                return
            if not self._can_deliver_alert(reg_dev, "doorbell_ring", meta, area_allowed):
                return
            event_type = _clean_attr_str(attrs, "event_type") or "press"
            await self._dispatch_if_ready(
                reg_dev=reg_dev,
                error_code="doorbell_ring",
                error_detail=event_type,
                meta=meta,
                area_allowed=area_allowed,
                shared_event_id=_shared_event_id("doorbell_ring"),
            )
            return
        if is_doorbell_binary:
            if not self._can_deliver_alert(reg_dev, "doorbell_ring", meta, area_allowed):
                return
            if new_str == "on" and old_str != "on" and old_state is not None:
                await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="doorbell_ring",
                    error_detail="press",
                    meta=meta,
                    area_allowed=area_allowed,
                    shared_event_id=_shared_event_id("doorbell_ring"),
                )
            elif new_str == "off":
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "doorbell_ring")
            return
        if is_doorbell_action_sensor:
            if new_str in {"", "none"}:
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "doorbell_ring")
                return
            if old_state is None or new_str == old_str:
                return
            if not self._can_deliver_alert(reg_dev, "doorbell_ring", meta, area_allowed):
                return
            await self._dispatch_if_ready(
                reg_dev=reg_dev,
                error_code="doorbell_ring",
                error_detail=new_str,
                meta=meta,
                area_allowed=area_allowed,
                shared_event_id=_shared_event_id("doorbell_ring"),
            )
            return

        # 2. Device firmware update available (`update.*`)
        if meta.domain == "update":
            if (meta.platform or "") in FIRMWARE_EXCLUDED_PLATFORMS or eid_lower.startswith(
                "update.home_assistant_"
            ):
                return
            if not self._can_deliver_alert(reg_dev, "firmware_update", meta, area_allowed):
                return
            fw_key = (reg_dev.device_id, meta.device_id, meta.entity_id)
            if new_str == "off":
                self._last_firmware_version_sent.pop(fw_key, None)
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "firmware_update")
                return
            if new_str != "on" or old_state is None:
                return
            in_progress = attrs.get("in_progress")
            if (isinstance(in_progress, bool) and in_progress) or (
                isinstance(in_progress, (int, float))
                and not isinstance(in_progress, bool)
                and in_progress > 0
            ):
                return
            latest_version = _clean_attr_str(attrs, "latest_version")
            installed_version = _clean_attr_str(attrs, "installed_version")
            skipped_version = _clean_attr_str(attrs, "skipped_version")
            if latest_version and skipped_version and latest_version == skipped_version:
                return
            if latest_version and installed_version and latest_version == installed_version:
                return
            old_attrs = getattr(old_state, "attributes", {}) or {}
            old_latest = _clean_attr_str(old_attrs, "latest_version")
            became_available = old_str == "off"
            version_bumped = old_str == "on" and bool(latest_version) and latest_version != old_latest
            recovered_new = (
                old_str in {"unknown", "unavailable"}
                and bool(latest_version)
                and self._last_firmware_version_sent.get(fw_key) != latest_version
            )
            if not (became_available or version_bumped or recovered_new):
                return
            version_token = latest_version or "__available__"
            if self._last_firmware_version_sent.get(fw_key) == version_token:
                return
            if version_bumped:
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "firmware_update")
            send_result = await self._dispatch_if_ready(
                reg_dev=reg_dev,
                error_code="firmware_update",
                meta=meta,
                metric_value=latest_version,
                metric_unit="",
                area_allowed=area_allowed,
                shared_event_id=_shared_event_id("firmware_update"),
            )
            if send_result is not None and send_result.success:
                self._last_firmware_version_sent[fw_key] = version_token
            return

        # 3. Vacuum dock maintenance, consumable life & real error (MUST check BEFORE humidifier `water_empty`/`water_full`/`overload` & Step 15 `air_filter`)
        has_vacuum = self._device_has_domain(meta.device_id, "vacuum", meta.domain)
        if has_vacuum:
            if meta.domain == "binary_sensor":
                dock_maint_detail = _classify_vacuum_dock_maintenance_detail(eid_lower)
                if dock_maint_detail is not None:
                    if not self._can_deliver_alert(reg_dev, "vacuum_dock_maintenance", meta, area_allowed):
                        return
                    if (
                        new_str in VACUUM_DOCK_MAINTENANCE_ACTIVE_STATES
                        and old_str not in VACUUM_DOCK_MAINTENANCE_ACTIVE_STATES
                    ):
                        await self._dispatch_if_ready(
                            reg_dev=reg_dev,
                            error_code="vacuum_dock_maintenance",
                            error_detail=dock_maint_detail,
                            meta=meta,
                            area_allowed=area_allowed,
                            shared_event_id=_shared_event_id("vacuum_dock_maintenance"),
                        )
                    elif new_str in {"off", "ok", "normal"}:
                        self._clear_cooldown(
                            reg_dev.device_id,
                            meta.device_id,
                            meta.entity_id,
                            "vacuum_dock_maintenance",
                        )
                    return

            if meta.domain == "sensor":
                consumable_kind = _classify_vacuum_consumable_kind(eid_lower)
                if consumable_kind is not None:
                    num_val = _parse_float(new_str)
                    if num_val is not None:
                        pct = _normalize_vacuum_consumable_percent(
                            num_val,
                            str(attrs.get("unit_of_measurement") or ""),
                            consumable_kind,
                        )
                        cons_key = (reg_dev.device_id, meta.device_id, meta.entity_id)
                        if pct >= PUSH_VACUUM_CONSUMABLE_RECOVERY_HYSTERESIS:
                            self._vacuum_consumable_low_alerted.discard(cons_key)
                            self._clear_cooldown(
                                reg_dev.device_id,
                                meta.device_id,
                                meta.entity_id,
                                "vacuum_consumable",
                            )
                        elif pct <= PUSH_VACUUM_CONSUMABLE_LOW_THRESHOLD:
                            if cons_key not in self._vacuum_consumable_low_alerted:
                                if self._can_deliver_alert(reg_dev, "vacuum_consumable", meta, area_allowed):
                                    self._vacuum_consumable_low_alerted.add(cons_key)
                                    await self._dispatch_if_ready(
                                        reg_dev=reg_dev,
                                        error_code="vacuum_consumable",
                                        error_detail=consumable_kind,
                                        meta=meta,
                                        metric_value=str(int(round(pct))),
                                        metric_unit="%",
                                        area_allowed=area_allowed,
                                        shared_event_id=_shared_event_id("vacuum_consumable"),
                                    )
                    return

            is_vac_main = meta.domain == "vacuum"
            is_vac_err_sensor = (
                meta.domain == "sensor"
                and ("vacuum_error" in eid_lower or "dock_error" in eid_lower or "base_station_error" in eid_lower)
            )
            is_vac_fault_binary = (
                meta.domain == "binary_sensor"
                and (meta.device_class == "problem" or any(tok in eid_lower for tok in VACUUM_FAULT_TOKENS))
            )
            if is_vac_main or is_vac_err_sensor or is_vac_fault_binary:
                if not self._can_deliver_alert(reg_dev, "vacuum_error", meta, area_allowed):
                    return
                err_detail = "dock_error" if any(tok in eid_lower for tok in VACUUM_DOCK_TOKENS) else "robot_error"
                if is_vac_main:
                    if new_str == "error" and old_str != "error":
                        raw_err = _clean_attr_str(attrs, "error")
                        await self._dispatch_if_ready(
                            reg_dev=reg_dev,
                            error_code="vacuum_error",
                            error_detail=err_detail,
                            meta=meta,
                            metric_value=raw_err,
                            area_allowed=area_allowed,
                            shared_event_id=_shared_event_id("vacuum_error"),
                        )
                    elif new_str != "error":
                        self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "vacuum_error")
                elif is_vac_err_sensor:
                    if new_str not in VACUUM_CLEAN_STATES and old_str in VACUUM_CLEAN_STATES:
                        raw_state = str(getattr(new_state, "state", "") or "").strip()
                        await self._dispatch_if_ready(
                            reg_dev=reg_dev,
                            error_code="vacuum_error",
                            error_detail=err_detail,
                            meta=meta,
                            metric_value=raw_state,
                            area_allowed=area_allowed,
                            shared_event_id=_shared_event_id("vacuum_error"),
                        )
                    elif new_str in VACUUM_CLEAN_STATES:
                        self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "vacuum_error")
                else:
                    if new_str in {"on", "problem", "active"} and old_str not in {"on", "problem", "active"}:
                        await self._dispatch_if_ready(
                            reg_dev=reg_dev,
                            error_code="vacuum_error",
                            error_detail=err_detail,
                            meta=meta,
                            area_allowed=area_allowed,
                            shared_event_id=_shared_event_id("vacuum_error"),
                        )
                    elif new_str in {"off", "ok", "normal"}:
                        self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "vacuum_error")
                return

        # 3.5. 3D Printer & child AMS (`via_device_id`) evaluation + strict short-circuit
        if self._is_printer_3d_device(meta.device_id, meta=meta):
            await self._evaluate_printer_3d_entity(
                reg_dev=reg_dev,
                meta=meta,
                old_str=old_str,
                new_str=new_str,
                area_allowed=area_allowed,
                shared_event_id_fn=_shared_event_id,
            )
            return

        # 4. Water heater fault (`water_heater.*` companion fault binary_sensor)
        if meta.domain == "binary_sensor" and self._device_has_domain(meta.device_id, "water_heater"):
            # Pure water leak stays under `water_leak`
            is_pure_water_leak = (
                meta.device_class in {"moisture", "water"}
                and not any(tok in eid_lower for tok in ("overheat", "dry_burn", "fault", "error", "problem"))
            )
            is_wh_fault = not is_pure_water_leak and (
                meta.device_class in {"problem", "safety"}
                or any(tok in eid_lower for tok in WATER_HEATER_FAULT_TOKENS)
            )
            if is_wh_fault:
                if not self._can_deliver_alert(reg_dev, "water_heater_fault", meta, area_allowed):
                    return
                if new_str in {"on", "problem", "active"} and old_str not in {"on", "problem", "active"}:
                    if "dry_burn" in eid_lower:
                        wh_detail = "dry_burn"
                    elif "overheat" in eid_lower:
                        wh_detail = "overheat"
                    else:
                        wh_detail = "fault"
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="water_heater_fault",
                        error_detail=wh_detail,
                        meta=meta,
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("water_heater_fault"),
                    )
                elif new_str in {"off", "ok", "normal"}:
                    self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "water_heater_fault")
                return

        # 5. Valve fault / jam (`valve.*` or switch `sora_type_valve`)
        if meta.domain == "binary_sensor" and self._device_has_valve(meta.device_id, meta):
            is_valve_fault = (
                meta.device_class == "problem"
                or any(tok in eid_lower for tok in VALVE_FAULT_TOKENS)
            )
            if is_valve_fault:
                if not self._can_deliver_alert(reg_dev, "valve_fault", meta, area_allowed):
                    return
                if new_str == "on" and old_str != "on":
                    vf_detail = (
                        "jammed"
                        if any(tok in eid_lower for tok in ("jam", "stuck", "ket_van", "obstruction"))
                        else "fault"
                    )
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="valve_fault",
                        error_detail=vf_detail,
                        meta=meta,
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("valve_fault"),
                    )
                elif new_str == "off":
                    self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "valve_fault")
                return

        # 5b. Water Level / Drainage Sump sensors (run BEFORE dehumidifier/humidifier & water_leak)
        if self._is_water_level_device(meta.device_id, meta=meta):
            await self._evaluate_water_level_entity(
                reg_dev=reg_dev,
                meta=meta,
                old_str=old_str,
                new_str=new_str,
                attrs=attrs,
                area_allowed=area_allowed,
                shared_event_id_fn=_shared_event_id,
            )
            return

        # 5c. Soil Moisture sensors (run BEFORE humidifier/temp/humidity/water_leak)
        if self._is_soil_moisture_device(meta.device_id, meta=meta):
            await self._evaluate_soil_moisture_entity(
                reg_dev=reg_dev,
                meta=meta,
                old_str=old_str,
                new_str=new_str,
                attrs=attrs,
                area_allowed=area_allowed,
                shared_event_id_fn=_shared_event_id,
            )
            return

        # 6. Dehumidifier water tank full (check before generic `water_leak`)
        if meta.domain == "binary_sensor" and any(tok in eid_lower for tok in WATER_FULL_TOKENS):
            if not self._can_deliver_alert(reg_dev, "water_full", meta, area_allowed):
                return
            if new_str == "on" and old_str != "on":
                await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="water_full",
                    meta=meta,
                    area_allowed=area_allowed,
                    shared_event_id=_shared_event_id("water_full"),
                )
            elif new_str == "off":
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "water_full")
            return

        # 7. Humidifier water tank empty (binary_sensor ONLY - never read % sensor)
        if meta.domain == "binary_sensor" and any(tok in eid_lower for tok in WATER_EMPTY_TOKENS):
            if not self._can_deliver_alert(reg_dev, "water_empty", meta, area_allowed):
                return
            if new_str == "on" and old_str != "on":
                await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="water_empty",
                    meta=meta,
                    area_allowed=area_allowed,
                    shared_event_id=_shared_event_id("water_empty"),
                )
            elif new_str == "off":
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "water_empty")
            return

        # 8. Separated Safety hazards (smoke, gas, co, water_leak)
        if meta.domain == "binary_sensor" and meta.device_class in SAFETY_DEVICE_CLASSES:
            safety_error_code = _SAFETY_CLASS_TO_ERROR_CODE[meta.device_class]
            if not self._can_deliver_alert(reg_dev, safety_error_code, meta, area_allowed):
                return
            if new_str == "on":
                if not self._is_safety_muted(meta.device_id):
                    mute_entity = self._find_safety_mute_switch(meta.device_id)
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code=safety_error_code,
                        meta=meta,
                        action_kind="mute_safety" if mute_entity else "",
                        action_entity_id=mute_entity or "",
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id(safety_error_code),
                    )
            elif new_str == "off":
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, safety_error_code)
            return

        # 9. Outlet overload / overcurrent
        if self._can_deliver_alert(reg_dev, "overload", meta, area_allowed):
            is_explicit_overload_binary = (
                meta.domain == "binary_sensor"
                and ("overload" in eid_lower or "overcurrent" in eid_lower)
            )
            is_generic_problem_binary = (
                meta.domain == "binary_sensor"
                and meta.device_class == "problem"
                and not is_explicit_overload_binary
            )
            if is_explicit_overload_binary or (
                is_generic_problem_binary
                and self._is_problem_entity_overload_capable(meta.device_id)
            ):
                if new_str == "on" and old_str == "off":
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="overload",
                        meta=meta,
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("overload"),
                    )
                elif new_str == "off":
                    self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "overload")
                return

            if meta.domain == "sensor" and meta.device_class == "current":
                amps = _parse_float(new_str)
                cfg = self._resolve_device_threshold(
                    reg_dev, "outlet_current", meta.device_id, meta.entity_id
                )
                if bool(cfg.get("is_enabled", True)) and amps is not None:
                    max_amps = float(cfg.get("max_current_amps", DEFAULT_OUTLET_MAX_CURRENT))
                    if amps >= max_amps:
                        await self._dispatch_if_ready(
                            reg_dev=reg_dev,
                            error_code="overload",
                            meta=meta,
                            metric_value=f"{amps:g}",
                            metric_unit=str(attrs.get("unit_of_measurement") or "A"),
                            area_allowed=area_allowed,
                            shared_event_id=_shared_event_id("overload"),
                        )
                    else:
                        self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "overload")
                return

        # 10. Tamper / anti-pry (`binary_sensor` `tamper`/`pry`, respects `tamper_alarm` switch)
        if meta.domain == "binary_sensor" and (
            meta.device_class == "tamper" or any(tok in eid_lower for tok in TAMPER_TOKENS)
        ):
            if not self._can_deliver_alert(reg_dev, "tamper", meta, area_allowed):
                return
            if not self._is_tamper_alarm_enabled(meta.device_id):
                return
            if new_str == "on" and old_str != "on":
                await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="tamper",
                    meta=meta,
                    area_allowed=area_allowed,
                    shared_event_id=_shared_event_id("tamper"),
                )
            elif new_str == "off":
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "tamper")
            return

        # 11. Vibration / glass break (`vibration`/`glass_break`/`shock`, NEVER camera `sound`)
        if meta.domain == "binary_sensor" and (
            meta.device_class == "vibration" or any(tok in eid_lower for tok in VIBRATION_TOKENS)
        ):
            if not self._can_deliver_alert(reg_dev, "vibration", meta, area_allowed):
                return
            if new_str == "on" and old_str != "on":
                await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="vibration",
                    meta=meta,
                    area_allowed=area_allowed,
                    shared_event_id=_shared_event_id("vibration"),
                )
            elif new_str == "off":
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "vibration")
            return

        # 12. Human detected (Camera AI default ON vs standalone mmWave/PIR opt-in)
        if meta.domain == "binary_sensor":
            has_camera = self._device_has_domain(meta.device_id, "camera")
            is_camera_human = has_camera and (
                "person" in eid_lower
                or "human" in eid_lower
                or (meta.device_class == "occupancy" and ("person" in eid_lower or "human" in eid_lower))
            )
            is_standalone_mmwave_pir = not has_camera and meta.device_class in {
                "presence",
                "occupancy",
                "motion",
            }
            if is_camera_human or is_standalone_mmwave_pir:
                opt_in_required = is_standalone_mmwave_pir
                if not self._can_deliver_alert(
                    reg_dev,
                    "human_detected",
                    meta,
                    area_allowed,
                    opt_in_required=opt_in_required,
                ):
                    return
                if is_camera_human and not self._is_camera_person_detection_enabled(meta.device_id):
                    return
                detail = "camera" if is_camera_human else (meta.device_class or "presence")
                if new_str in {"on", "detected", "occupied"} and old_str not in {"on", "detected", "occupied"}:
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="human_detected",
                        error_detail=detail,
                        meta=meta,
                        area_allowed=area_allowed,
                        opt_in_required=opt_in_required,
                        shared_event_id=_shared_event_id("human_detected"),
                    )
                elif new_str in {"off", "clear", "none"}:
                    self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "human_detected")
                return

        # 13. Door / Lock left open beyond configured delay
        is_door_contact = (
            meta.domain == "binary_sensor" and meta.device_class in DOOR_DEVICE_CLASSES
        )
        is_lock = meta.domain == "lock"
        if is_door_contact or is_lock:
            is_open_state = new_str == "on" if is_door_contact else new_str in {"unlocked", "open"}
            timer_key = (reg_dev.device_id, meta.entity_id)
            if not self._can_deliver_alert(reg_dev, "door", meta, area_allowed):
                self._cancel_door_timer(timer_key)
                return
            if is_open_state:
                if timer_key not in self._door_timers:
                    cfg = self._resolve_device_threshold(
                        reg_dev, "lock_open", meta.device_id, meta.entity_id
                    )
                    if cfg and not bool(cfg.get("is_enabled", True)):
                        return
                    timeout_min = int(cfg.get("timeout_minutes", DEFAULT_DOOR_TIMEOUT_MINUTES))
                    timeout_min = max(1, min(60, timeout_min))
                    self._schedule_door_timer(
                        reg_dev=reg_dev,
                        meta=meta,
                        timeout_minutes=timeout_min,
                    )
            else:
                self._cancel_door_timer(timer_key)
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "door")
            return

        # 14. Location tracker / Geofence zone transitions (group: SECURITY)
        is_ble_tracker_sensor = (
            meta.domain == "sensor"
            and eid_lower.endswith(("_area", "_room"))
            and bool(self._resolve_device_threshold(reg_dev, "tracker_zone", meta.device_id, meta.entity_id))
        )
        if meta.domain == "device_tracker" or is_ble_tracker_sensor:
            if old_state is None or not old_str or new_str == old_str:
                return
            if not self._can_deliver_alert(reg_dev, "tracker_zone", meta, area_allowed):
                return
            cfg = self._resolve_device_threshold(
                reg_dev, "tracker_zone", meta.device_id, meta.entity_id
            )
            arrive_home = bool(cfg.get("arrive_home", False))
            leave_home = bool(cfg.get("leave_home", False))
            other_zone = bool(cfg.get("other_zone", False))
            theft_guard = bool(cfg.get("theft_guard", False))
            if not (arrive_home or leave_home or other_zone or theft_guard):
                return

            raw_new_state = str(getattr(new_state, "state", "") or "").strip()
            was_home = (
                old_str == "home"
                or (is_ble_tracker_sensor and old_str not in {"not_home", "away", "unknown", "unavailable"})
            )
            is_home = (
                new_str == "home"
                or (is_ble_tracker_sensor and new_str not in {"not_home", "away", "unknown", "unavailable"})
            )

            if is_home and not was_home:
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "tracker_zone")
                if arrive_home:
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="tracker_zone",
                        error_detail="arrive_home",
                        meta=meta,
                        metric_value=raw_new_state,
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("tracker_zone"),
                    )
                return

            if was_home and not is_home:
                if theft_guard:
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="tracker_zone",
                        error_detail="theft_guard",
                        meta=meta,
                        metric_value=raw_new_state,
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("tracker_zone"),
                    )
                    return
                if leave_home:
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="tracker_zone",
                        error_detail="leave_home",
                        meta=meta,
                        metric_value=raw_new_state,
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("tracker_zone"),
                    )
                    return

            if not is_home and new_str not in {"not_home", "away"} and other_zone:
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "tracker_zone")
                await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="tracker_zone",
                    error_detail="other_zone",
                    meta=meta,
                    metric_value=raw_new_state,
                    area_allowed=area_allowed,
                    shared_event_id=_shared_event_id("tracker_zone"),
                )
            return

        # 15. Numeric sensor alerts (temp, humidity, air_quality PM2.5, air_filter)
        if meta.domain == "sensor":
            num_val = _parse_float(new_str)
            if num_val is None:
                return

            if meta.device_class in {"temperature", "humidity"} and (
                _matches_printer_3d_entity_id(meta.entity_id)
                or _matches_printer_3d_text(meta.device_name)
                or _matches_printer_3d_text(meta.friendly_name)
            ):
                return

            if meta.device_class == "temperature" and self._can_deliver_alert(
                reg_dev, "temp", meta, area_allowed
            ):
                cfg = self._resolve_device_threshold(
                    reg_dev, "temp_humidity", meta.device_id, meta.entity_id
                )
                if not bool(cfg.get("temp_alert_enabled", True)):
                    return
                t_min = float(cfg.get("temp_min", DEFAULT_TEMP_MIN))
                t_max = float(cfg.get("temp_max", DEFAULT_TEMP_MAX))
                if num_val < t_min or num_val > t_max:
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="temp",
                        meta=meta,
                        metric_value=f"{num_val:.1f}".rstrip("0").rstrip("."),
                        metric_unit=str(attrs.get("unit_of_measurement") or "°C"),
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("temp"),
                    )
                else:
                    self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "temp")
                return

            if meta.device_class == "humidity" and self._can_deliver_alert(
                reg_dev, "humidity", meta, area_allowed
            ):
                cfg = self._resolve_device_threshold(
                    reg_dev, "temp_humidity", meta.device_id, meta.entity_id
                )
                if not bool(cfg.get("humidity_alert_enabled", True)):
                    return
                h_min = float(cfg.get("humidity_min", DEFAULT_HUMIDITY_MIN))
                h_max = float(cfg.get("humidity_max", DEFAULT_HUMIDITY_MAX))
                if num_val < h_min or num_val > h_max:
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="humidity",
                        meta=meta,
                        metric_value=f"{num_val:.0f}",
                        metric_unit="%",
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("humidity"),
                    )
                else:
                    self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "humidity")
                return

            if meta.device_class == "pm25" and self._can_deliver_alert(
                reg_dev, "air_quality", meta, area_allowed
            ):
                cfg = self._resolve_device_threshold(
                    reg_dev, "air_quality", meta.device_id, meta.entity_id
                )
                if not bool(cfg.get("enabled", True)):
                    return
                threshold = float(cfg.get("pm25_threshold", DEFAULT_PM25_THRESHOLD))
                if num_val >= threshold:
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="air_quality",
                        meta=meta,
                        metric_value=f"{num_val:.0f}",
                        metric_unit=str(attrs.get("unit_of_measurement") or "µg/m³"),
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("air_quality"),
                    )
                else:
                    self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "air_quality")
                return

            if (
                "filter_life" in eid_lower or "filter_remaining" in eid_lower
            ) and self._can_deliver_alert(reg_dev, "air_filter", meta, area_allowed):
                if num_val <= DEFAULT_FILTER_LIFE_THRESHOLD:
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="air_filter",
                        meta=meta,
                        metric_value=f"{num_val:.0f}",
                        metric_unit="%",
                        area_allowed=area_allowed,
                        shared_event_id=_shared_event_id("air_filter"),
                    )
                else:
                    self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "air_filter")

    def _schedule_soil_overwater_timer(
        self,
        *,
        reg_dev: RegisteredPushDevice,
        meta: _EntityMetadata,
        delay_minutes: int,
    ) -> None:
        timer_key = (reg_dev.device_id, meta.entity_id)
        self._cancel_soil_overwater_timer(timer_key)

        @callback
        def _on_expired(_now: Any) -> None:
            self._soil_overwater_timers.pop(timer_key, None)
            self._soil_overwater_timer_areas.pop(timer_key, None)
            self._hass.async_create_task(
                self._handle_soil_overwater_expired(
                    registered_device_id=reg_dev.device_id,
                    meta=meta,
                    delay_minutes=delay_minutes,
                )
            )

        self._soil_overwater_timer_areas[timer_key] = meta.area_id
        self._soil_overwater_timers[timer_key] = async_call_later(
            self._hass,
            timedelta(minutes=delay_minutes),
            _on_expired,
        )

    def _cancel_soil_overwater_timer(self, timer_key: tuple[str, str]) -> None:
        self._soil_overwater_timer_areas.pop(timer_key, None)
        cancel = self._soil_overwater_timers.pop(timer_key, None)
        if cancel is not None:
            cancel()

    async def _handle_soil_overwater_expired(
        self,
        *,
        registered_device_id: str,
        meta: _EntityMetadata,
        delay_minutes: int,
    ) -> None:
        reg_dev = self._store.get_device(registered_device_id)
        if reg_dev is None or not reg_dev.enabled or not reg_dev.fcm_token:
            return
        is_active, all_rooms, allowed_areas = await self._async_resolve_live_auth(reg_dev)
        if not is_active:
            return
        area_allowed = self._check_area_allowed(meta.area_id, all_rooms, allowed_areas)
        if not self._can_deliver_alert(reg_dev, "soil_moisture_high", meta, area_allowed):
            return
        cfg = self._resolve_device_threshold(reg_dev, "soil_moisture", meta.device_id, meta.entity_id)
        if not bool(cfg.get("alert_enabled", True)):
            return
        max_m = float(cfg.get("max_moisture", DEFAULT_SOIL_MAX_MOISTURE))
        cur_state = self._hass.states.get(meta.entity_id)
        if cur_state is None:
            return
        cur_val = _parse_float(str(getattr(cur_state, "state", "") or ""))
        if cur_val is None or cur_val <= max_m:
            return
        alert_key = (reg_dev.device_id, meta.device_id, meta.entity_id)
        if alert_key in self._soil_high_alerted:
            return
        send_res = await self._dispatch_if_ready(
            reg_dev=reg_dev,
            error_code="soil_moisture_high",
            error_detail="overwatered",
            meta=meta,
            metric_value=f"{cur_val:.0f}",
            metric_unit="%",
            area_allowed=area_allowed,
        )
        if send_res is not None and send_res.success:
            self._soil_high_alerted.add(alert_key)

    async def _evaluate_printer_3d_entity(
        self,
        *,
        reg_dev: RegisteredPushDevice,
        meta: _EntityMetadata,
        old_str: str,
        new_str: str,
        area_allowed: bool,
        shared_event_id_fn: Callable[[str], str],
    ) -> None:
        eid_lower = meta.entity_id.lower()
        try:
            ent_reg = er.async_get(self._hass)
            ent_entry = ent_reg.async_get(meta.entity_id) if ent_reg is not None else None
        except Exception:
            ent_entry = None
        tk = (
            meta.translation_key
            or (getattr(ent_entry, "translation_key", None) if ent_entry is not None else None)
            or ""
        ).strip().lower()

        if meta.domain == "sensor" and (eid_lower.endswith("_print_status") or tk == "print_status"):
            if new_str == "finish" and old_str in PRINTER_3D_RUNNING_STATUSES:
                if self._can_deliver_alert(reg_dev, "printer_3d_finished", meta, area_allowed):
                    task_name = ""
                    for sib in self._collect_device_entities(meta.device_id):
                        sib_eid = str(getattr(sib, "entity_id", "") or "")
                        if sib_eid.lower().endswith("_task_name") or sib_eid.lower().endswith("_gcode_file"):
                            st = self._hass.states.get(sib_eid)
                            if st is not None and str(getattr(st, "state", "") or "").lower() not in {"", "unknown", "unavailable"}:
                                task_name = str(st.state).strip()
                                break
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="printer_3d_finished",
                        error_detail="",
                        meta=meta,
                        metric_value=task_name,
                        area_allowed=area_allowed,
                        shared_event_id=shared_event_id_fn("printer_3d_finished"),
                    )
                return

            if new_str == "failed" and old_str != "failed":
                if self._can_deliver_alert(reg_dev, "printer_3d_error", meta, area_allowed):
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="printer_3d_error",
                        error_detail="print_failed",
                        meta=meta,
                        area_allowed=area_allowed,
                        shared_event_id=shared_event_id_fn("printer_3d_error"),
                    )
                return

            if new_str not in {"failed", "error"}:
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "printer_3d_error")
            if new_str != "finish":
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "printer_3d_finished")
            return

        if meta.domain == "binary_sensor" and (
            eid_lower.endswith("_hms_errors")
            or eid_lower.endswith("_print_error")
            or tk in {"hms_errors", "print_error"}
        ):
            detail = "hms_error" if (eid_lower.endswith("_hms_errors") or tk == "hms_errors") else "print_failed"
            if new_str == "on" and old_str != "on":
                if self._can_deliver_alert(reg_dev, "printer_3d_error", meta, area_allowed):
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="printer_3d_error",
                        error_detail=detail,
                        meta=meta,
                        area_allowed=area_allowed,
                        shared_event_id=shared_event_id_fn("printer_3d_error"),
                    )
            elif new_str == "off":
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "printer_3d_error")
            return

        if meta.domain == "sensor" and (eid_lower.endswith("_current_stage") or tk == "current_stage"):
            stage_detail = PRINTER_3D_ERROR_STAGES.get(new_str)
            if stage_detail is not None and old_str != new_str:
                if self._can_deliver_alert(reg_dev, "printer_3d_error", meta, area_allowed):
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="printer_3d_error",
                        error_detail=stage_detail,
                        meta=meta,
                        metric_value=new_str,
                        area_allowed=area_allowed,
                        shared_event_id=shared_event_id_fn("printer_3d_error"),
                    )
            elif stage_detail is None:
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "printer_3d_error")
            return

        if meta.domain == "sensor" and _is_ams_humidity_index_entity(meta.entity_id, ent_entry, tk):
            idx_val, level = _parse_ams_humidity_grade(new_str)
            if idx_val is None or level is None:
                return
            if level in {"D", "E"}:
                if self._can_deliver_alert(reg_dev, "printer_3d_ams_humidity", meta, area_allowed):
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="printer_3d_ams_humidity",
                        error_detail="high_humidity",
                        meta=meta,
                        metric_value=level,
                        metric_unit="level",
                        area_allowed=area_allowed,
                        shared_event_id=shared_event_id_fn("printer_3d_ams_humidity"),
                    )
            elif level in {"A", "B", "C"}:
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "printer_3d_ams_humidity")
            return

        if meta.domain == "sensor" and _is_ams_humidity_percent_entity(
            meta.entity_id,
            meta.device_class,
            ent_entry,
            tk,
            is_ams_device=self._is_ams_device(meta.device_id, meta=meta),
        ):
            has_idx_sibling = any(
                _is_ams_humidity_index_entity(str(getattr(e, "entity_id", "") or ""), e)
                for e in self._collect_device_entities(meta.device_id)
            )
            if has_idx_sibling:
                return
            hum_val = _parse_float(new_str)
            if hum_val is None:
                return
            if hum_val >= 50.0:
                if self._can_deliver_alert(reg_dev, "printer_3d_ams_humidity", meta, area_allowed):
                    await self._dispatch_if_ready(
                        reg_dev=reg_dev,
                        error_code="printer_3d_ams_humidity",
                        error_detail="high_humidity",
                        meta=meta,
                        metric_value=f"{hum_val:.0f}",
                        metric_unit="%",
                        area_allowed=area_allowed,
                        shared_event_id=shared_event_id_fn("printer_3d_ams_humidity"),
                    )
            elif hum_val <= 45.0:
                self._clear_cooldown(reg_dev.device_id, meta.device_id, meta.entity_id, "printer_3d_ams_humidity")

    async def _evaluate_water_level_entity(
        self,
        *,
        reg_dev: RegisteredPushDevice,
        meta: _EntityMetadata,
        old_str: str,
        new_str: str,
        attrs: dict[str, Any],
        area_allowed: bool,
        shared_event_id_fn: Callable[[str], str],
    ) -> None:
        eid_lower = meta.entity_id.lower()
        cfg = self._resolve_device_threshold(reg_dev, "water_level", meta.device_id, meta.entity_id)
        mode = str(cfg.get("mode") or "storage_tank").strip().lower()
        is_sump = mode == "drainage_sump"
        low_pct = float(cfg.get("low_percent", DEFAULT_WATER_LEVEL_LOW_PERCENT))
        crit_low_pct = float(cfg.get("critical_low_percent", DEFAULT_WATER_LEVEL_CRITICAL_LOW_PERCENT))
        default_overflow = DEFAULT_SUMP_OVERFLOW_PERCENT if is_sump else DEFAULT_WATER_LEVEL_OVERFLOW_PERCENT
        overflow_pct = float(cfg.get("overflow_percent", default_overflow))
        low_alert_enabled = bool(cfg.get("alert_enabled", True))
        alert_key = (reg_dev.device_id, meta.device_id, meta.entity_id)

        if meta.domain == "binary_sensor":
            if any(tok in eid_lower for tok in WATER_LEVEL_OVERFLOW_TOKENS):
                if new_str == "on" and old_str != "on":
                    if self._can_deliver_alert(reg_dev, "water_level_overflow", meta, area_allowed):
                        detail = "sump_flood" if is_sump else "float_overflow"
                        await self._dispatch_if_ready(
                            reg_dev=reg_dev,
                            error_code="water_level_overflow",
                            error_detail=detail,
                            meta=meta,
                            metric_value="100" if detail == "float_overflow" else "",
                            metric_unit="%" if detail == "float_overflow" else "",
                            area_allowed=area_allowed,
                            shared_event_id=shared_event_id_fn("water_level_overflow"),
                        )
                elif new_str == "off":
                    self._water_level_overflow_alerted.discard(alert_key)
                    self._clear_cooldown(
                        reg_dev.device_id, meta.device_id, meta.entity_id, "water_level_overflow"
                    )
                return

            if any(tok in eid_lower for tok in WATER_LEVEL_LOW_TOKENS):
                if is_sump or not low_alert_enabled:
                    return
                if new_str == "on" and old_str != "on":
                    if self._can_deliver_alert(reg_dev, "water_level_low", meta, area_allowed):
                        await self._dispatch_if_ready(
                            reg_dev=reg_dev,
                            error_code="water_level_low",
                            error_detail="float_empty",
                            meta=meta,
                            area_allowed=area_allowed,
                            shared_event_id=shared_event_id_fn("water_level_low"),
                        )
                elif new_str == "off":
                    self._water_level_low_alerted.pop(alert_key, None)
                    self._clear_cooldown(
                        reg_dev.device_id, meta.device_id, meta.entity_id, "water_level_low"
                    )
                return
            return

        if meta.domain != "sensor":
            return
        unit = str(attrs.get("unit_of_measurement") or "").strip().lower()
        is_percent_sensor = (
            unit == "%"
            or "liquid_level_percent" in eid_lower
            or "water_level" in eid_lower
            or "tank_level" in eid_lower
            or "muc_nuoc" in eid_lower
        )
        is_distance_sensor = meta.device_class == "distance"
        num_val = _parse_float(new_str)
        if num_val is None:
            return

        level_pct: float | None = None
        if is_percent_sensor and not is_distance_sensor and "depth" not in eid_lower:
            level_pct = max(0.0, min(100.0, num_val))
        elif is_distance_sensor:
            install_height_cm = float(cfg.get("install_height_cm") or 0.0)
            dead_zone_cm = float(cfg.get("dead_zone_cm") or 0.0)
            if install_height_cm > 0.0:
                dist_cm = num_val * 100.0 if unit == "m" else num_val
                usable_cm = max(1.0, install_height_cm - dead_zone_cm)
                depth_cm = max(0.0, install_height_cm - dist_cm)
                level_pct = max(0.0, min(100.0, (depth_cm / usable_cm) * 100.0))

        if level_pct is None:
            return

        pct_str = f"{level_pct:.0f}"

        # Overflow alert (`SAFETY`, always evaluated regardless of `low_alert_enabled`)
        if level_pct >= overflow_pct:
            if (
                alert_key not in self._water_level_overflow_alerted
                and self._can_deliver_alert(reg_dev, "water_level_overflow", meta, area_allowed)
            ):
                detail = "sump_flood" if is_sump else "tank_overflow"
                send_res = await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="water_level_overflow",
                    error_detail=detail,
                    meta=meta,
                    metric_value=pct_str,
                    metric_unit="%",
                    area_allowed=area_allowed,
                    shared_event_id=shared_event_id_fn("water_level_overflow"),
                )
                if send_res is not None and send_res.success:
                    self._water_level_overflow_alerted.add(alert_key)
        elif level_pct <= overflow_pct - PUSH_WATER_LEVEL_RECOVERY_HYSTERESIS:
            self._water_level_overflow_alerted.discard(alert_key)
            self._clear_cooldown(
                reg_dev.device_id, meta.device_id, meta.entity_id, "water_level_overflow"
            )

        # Low water alert (`ENVIRONMENT`, skipped for DRAINAGE_SUMP)
        if is_sump or not low_alert_enabled:
            self._water_level_low_alerted.pop(alert_key, None)
            return

        if level_pct < low_pct:
            target_detail = "critical_low" if level_pct <= crit_low_pct else "low"
            prev_detail = self._water_level_low_alerted.get(alert_key)
            should_notify = prev_detail is None or (prev_detail == "low" and target_detail == "critical_low")
            if should_notify and self._can_deliver_alert(reg_dev, "water_level_low", meta, area_allowed):
                if prev_detail == "low" and target_detail == "critical_low":
                    self._clear_cooldown(
                        reg_dev.device_id, meta.device_id, meta.entity_id, "water_level_low"
                    )
                send_res = await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="water_level_low",
                    error_detail=target_detail,
                    meta=meta,
                    metric_value=pct_str,
                    metric_unit="%",
                    area_allowed=area_allowed,
                    shared_event_id=shared_event_id_fn("water_level_low"),
                )
                if send_res is not None and send_res.success:
                    self._water_level_low_alerted[alert_key] = target_detail
        elif level_pct >= low_pct + PUSH_WATER_LEVEL_RECOVERY_HYSTERESIS:
            self._water_level_low_alerted.pop(alert_key, None)
            self._clear_cooldown(
                reg_dev.device_id, meta.device_id, meta.entity_id, "water_level_low"
            )

    async def _evaluate_soil_moisture_entity(
        self,
        *,
        reg_dev: RegisteredPushDevice,
        meta: _EntityMetadata,
        old_str: str,
        new_str: str,
        attrs: dict[str, Any],
        area_allowed: bool,
        shared_event_id_fn: Callable[[str], str],
    ) -> None:
        if meta.domain != "sensor":
            return
        if meta.device_class in {"temperature", "conductivity", "illuminance", "ph", "signal_strength"}:
            return
        unit = str(attrs.get("unit_of_measurement") or "").strip().lower()
        eid_lower = meta.entity_id.lower()
        is_moisture_entity = (
            meta.device_class == "moisture"
            or (
                (meta.device_class == "humidity" or unit == "%")
                and ("moisture" in eid_lower or "soil" in eid_lower or "do_am" in eid_lower or "humidity" in eid_lower)
            )
        )
        if not is_moisture_entity:
            return

        num_val = _parse_float(new_str)
        if num_val is None:
            return

        cfg = self._resolve_device_threshold(reg_dev, "soil_moisture", meta.device_id, meta.entity_id)
        timer_key = (reg_dev.device_id, meta.entity_id)
        alert_key = (reg_dev.device_id, meta.device_id, meta.entity_id)
        if not bool(cfg.get("alert_enabled", True)):
            self._cancel_soil_overwater_timer(timer_key)
            self._soil_low_alerted.pop(alert_key, None)
            self._soil_high_alerted.discard(alert_key)
            return

        min_m = float(cfg.get("min_moisture", DEFAULT_SOIL_MIN_MOISTURE))
        crit_m = float(cfg.get("critical_dry_moisture", max(5.0, min_m - 12.0)))
        max_m = float(cfg.get("max_moisture", DEFAULT_SOIL_MAX_MOISTURE))
        overwater_min = max(
            1, min(180, int(cfg.get("overwatered_delay_minutes", PUSH_SOIL_OVERWATERED_DELAY_MINUTES)))
        )
        pct_str = f"{num_val:.0f}"

        # Soil dry / critically dry alert
        if num_val < min_m:
            self._cancel_soil_overwater_timer(timer_key)
            target_detail = "critically_dry" if num_val <= crit_m else "dry"
            prev_detail = self._soil_low_alerted.get(alert_key)
            should_notify = prev_detail is None or (prev_detail == "dry" and target_detail == "critically_dry")
            if should_notify and self._can_deliver_alert(reg_dev, "soil_moisture_low", meta, area_allowed):
                if prev_detail == "dry" and target_detail == "critically_dry":
                    self._clear_cooldown(
                        reg_dev.device_id, meta.device_id, meta.entity_id, "soil_moisture_low"
                    )
                send_res = await self._dispatch_if_ready(
                    reg_dev=reg_dev,
                    error_code="soil_moisture_low",
                    error_detail=target_detail,
                    meta=meta,
                    metric_value=pct_str,
                    metric_unit="%",
                    area_allowed=area_allowed,
                    shared_event_id=shared_event_id_fn("soil_moisture_low"),
                )
                if send_res is not None and send_res.success:
                    self._soil_low_alerted[alert_key] = target_detail
        elif num_val >= min_m + PUSH_SOIL_MOISTURE_RECOVERY_HYSTERESIS:
            self._soil_low_alerted.pop(alert_key, None)
            self._clear_cooldown(
                reg_dev.device_id, meta.device_id, meta.entity_id, "soil_moisture_low"
            )

        # Soil overwatered alert (30-min sustained timer to avoid false alert right after watering)
        if num_val > max_m:
            if (
                alert_key not in self._soil_high_alerted
                and timer_key not in self._soil_overwater_timers
                and self._can_deliver_alert(reg_dev, "soil_moisture_high", meta, area_allowed)
            ):
                self._schedule_soil_overwater_timer(
                    reg_dev=reg_dev,
                    meta=meta,
                    delay_minutes=overwater_min,
                )
        else:
            self._cancel_soil_overwater_timer(timer_key)
            if num_val <= max_m - PUSH_SOIL_MOISTURE_RECOVERY_HYSTERESIS:
                self._soil_high_alerted.discard(alert_key)
                self._clear_cooldown(
                    reg_dev.device_id, meta.device_id, meta.entity_id, "soil_moisture_high"
                )

    def _schedule_door_timer(
        self,
        *,
        reg_dev: RegisteredPushDevice,
        meta: _EntityMetadata,
        timeout_minutes: int,
    ) -> None:
        timer_key = (reg_dev.device_id, meta.entity_id)
        self._cancel_door_timer(timer_key)

        @callback
        def _on_expired(_now: Any) -> None:
            self._door_timers.pop(timer_key, None)
            self._door_timer_areas.pop(timer_key, None)
            self._hass.async_create_task(
                self._handle_door_timeout_expired(
                    registered_device_id=reg_dev.device_id,
                    meta=meta,
                    timeout_minutes=timeout_minutes,
                )
            )

        self._door_timer_areas[timer_key] = meta.area_id
        self._door_timers[timer_key] = async_call_later(
            self._hass,
            timedelta(minutes=timeout_minutes),
            _on_expired,
        )

    def _cancel_door_timer(self, timer_key: tuple[str, str]) -> None:
        self._door_timer_areas.pop(timer_key, None)
        cancel = self._door_timers.pop(timer_key, None)
        if cancel is not None:
            cancel()

    async def _handle_door_timeout_expired(
        self,
        *,
        registered_device_id: str,
        meta: _EntityMetadata,
        timeout_minutes: int,
    ) -> None:
        reg_dev = self._store.get_device(registered_device_id)
        if reg_dev is None or not reg_dev.enabled or not reg_dev.fcm_token:
            return
        is_active, all_rooms, allowed_areas = await self._async_resolve_live_auth(reg_dev)
        if not is_active:
            return
        area_allowed = self._check_area_allowed(meta.area_id, all_rooms, allowed_areas)
        if not self._can_deliver_alert(reg_dev, "door", meta, area_allowed):
            return
        cur_state = self._hass.states.get(meta.entity_id)
        if cur_state is None:
            return
        cur_str = str(getattr(cur_state, "state", "") or "").strip().lower()
        still_open = (
            cur_str == "on"
            if meta.domain == "binary_sensor"
            else cur_str in {"unlocked", "open"}
        )
        if not still_open:
            return

        await self._dispatch_if_ready(
            reg_dev=reg_dev,
            error_code="door",
            meta=meta,
            metric_value=str(timeout_minutes),
            metric_unit="min",
            area_allowed=area_allowed,
        )

    def _is_problem_entity_overload_capable(self, ha_device_id: str) -> bool:
        try:
            ent_reg = er.async_get(self._hass)
            if ent_reg is None:
                return False
            has_outlet_switch = False
            has_any_meter_sensor = False
            has_valid_meter_reading = False
            for entry in ent_reg.entities.values():
                if entry.device_id != ha_device_id:
                    continue
                if getattr(entry, "disabled_by", None) is not None:
                    continue
                st = self._hass.states.get(entry.entity_id)
                attrs = getattr(st, "attributes", {}) or {} if st is not None else {}
                dc = (
                    attrs.get("device_class")
                    or getattr(entry, "device_class", None)
                    or getattr(entry, "original_device_class", None)
                )
                dc_norm = str(dc).strip().lower() if dc else ""
                if entry.domain == "switch" and dc_norm == "outlet":
                    has_outlet_switch = True
                elif entry.domain == "sensor" and dc_norm in METER_DEVICE_CLASSES:
                    has_any_meter_sensor = True
                    if st is not None:
                        num = _parse_float(getattr(st, "state", None))
                        if num is not None and math.isfinite(num):
                            has_valid_meter_reading = True
            if has_any_meter_sensor:
                return has_valid_meter_reading
            return has_outlet_switch
        except Exception:
            return False

    def _is_safety_muted(self, ha_device_id: str) -> bool:
        mute_eid = self._find_safety_mute_switch(ha_device_id)
        if not mute_eid:
            return False
        st = self._hass.states.get(mute_eid)
        return st is not None and str(getattr(st, "state", "")).strip().lower() == "on"

    def _find_safety_mute_switch(self, ha_device_id: str) -> str | None:
        try:
            for entry in self._collect_device_entities(ha_device_id):
                if entry.domain == "switch" and "mute" in entry.entity_id.lower():
                    return entry.entity_id
        except Exception:
            return None
        return None

    def _is_tamper_alarm_enabled(self, ha_device_id: str) -> bool:
        if not ha_device_id:
            return True
        for entry in self._collect_device_entities(ha_device_id):
            if entry.domain == "switch" and any(
                tok in entry.entity_id.lower() for tok in TAMPER_SWITCH_TOKENS
            ):
                st = self._hass.states.get(entry.entity_id)
                if st is not None and str(getattr(st, "state", "")).strip().lower() == "off":
                    return False
        return True

    def _is_camera_person_detection_enabled(self, ha_device_id: str) -> bool:
        if not ha_device_id:
            return True
        for entry in self._collect_device_entities(ha_device_id):
            if entry.domain == "switch" and "person_detection" in entry.entity_id.lower():
                st = self._hass.states.get(entry.entity_id)
                if st is not None and str(getattr(st, "state", "")).strip().lower() == "off":
                    return False
        return True

    def _clear_cooldown(
        self,
        registered_device_id: str,
        ha_device_id: str,
        entity_id: str,
        error_code: str,
    ) -> None:
        self._last_sent_at.pop(
            (registered_device_id, ha_device_id, entity_id, error_code),
            None,
        )

    async def _dispatch_if_ready(
        self,
        *,
        reg_dev: RegisteredPushDevice,
        error_code: str,
        meta: _EntityMetadata,
        error_detail: str = "",
        action_kind: str = "",
        action_entity_id: str = "",
        metric_value: str = "",
        metric_unit: str = "",
        area_allowed: bool = True,
        opt_in_required: bool = False,
        shared_event_id: str | None = None,
        skip_history_record: bool = False,
        ttl_seconds: int = 300,
        collapse_key: str | None = None,
        high_priority: bool | None = None,
    ) -> FcmSendResult | None:
        group = error_code_to_group(error_code) or PUSH_GROUP_ENVIRONMENT
        if group not in PUSH_MANDATORY_GROUPS:
            if opt_in_required:
                if not self._is_error_code_opt_in_enabled_for_device(
                    reg_dev, error_code, meta.device_id, meta.entity_id
                ):
                    return None
            elif self._is_error_code_muted_for_device(
                reg_dev, error_code, meta.device_id, meta.entity_id
            ):
                return None

        config = self._store.get_config()
        if config is None:
            return None

        cd_key = (reg_dev.device_id, meta.device_id, meta.entity_id, error_code)
        now = time.time()
        last_at = self._last_sent_at.get(cd_key)
        _, effective_cooldown_seconds, _, _, _ = self._resolve_effective_user_prefs(reg_dev)
        applied_cooldown = (
            min(effective_cooldown_seconds, PUSH_DOORBELL_MAX_COOLDOWN_SECONDS)
            if error_code == "doorbell_ring"
            else effective_cooldown_seconds
        )
        if last_at is not None and applied_cooldown > 0:
            if (now - last_at) < applied_cooldown:
                return None

        self._last_sent_at[cd_key] = now
        severity = _severity_for(group)
        event_id = shared_event_id or f"evt_{uuid.uuid4().hex[:12]}"
        triggered_ms = int(now * 1000)
        safe_action_kind = action_kind if area_allowed else ""
        safe_action_entity_id = action_entity_id if area_allowed else ""
        # Schema v2: client-only text formatting (no fallback title/body strings sent)
        payload = {
            "schema_version": "2",
            "alert_group": group,
            "error_code": error_code,
            "error_detail": error_detail,
            "alert_type": error_code,
            "safety_kind": error_detail,
            "severity": severity,
            "event_id": event_id,
            "ha_device_id": meta.device_id,
            "device_name": meta.device_name,
            "room_name": meta.room_name,
            "entity_id": meta.entity_id,
            "action_kind": safe_action_kind,
            "action_entity_id": safe_action_entity_id,
            "metric_value": metric_value,
            "metric_unit": metric_unit,
            "area_access": "true" if area_allowed else "false",
            "triggered_at_epoch_ms": str(triggered_ms),
            "is_test": "false",
        }
        if self._history_store is not None and not skip_history_record:
            await self._history_store.async_record(
                NotificationHistoryEntry(
                    event_id=event_id,
                    alert_group=group,
                    error_code=error_code,
                    error_detail=error_detail,
                    alert_type=error_code,
                    severity=severity,
                    source="push_device",
                    ha_device_id=meta.device_id,
                    device_name=meta.device_name,
                    room_name=meta.room_name,
                    area_id=meta.area_id,
                    entity_id=meta.entity_id,
                    action_kind=action_kind,
                    action_entity_id=action_entity_id,
                    metric_value=metric_value,
                    metric_unit=metric_unit,
                    safety_kind=error_detail,
                    triggered_at_epoch_ms=triggered_ms,
                    is_test=False,
                    visibility="policy",
                )
            )
        effective_high_priority = (
            (severity in {"critical", "security"})
            if high_priority is None
            else bool(high_priority)
        )
        result = await self._fcm_client.async_send_data_message(
            config,
            fcm_token=reg_dev.fcm_token,
            data=payload,
            high_priority=effective_high_priority,
            ttl_seconds=ttl_seconds,
            platform=reg_dev.platform,
            locale=reg_dev.locale,
            collapse_key=collapse_key,
        )
        await self._store.async_mark_push_result(
            reg_dev.device_id,
            success=result.success,
            error=result.error_message,
            remove_if_unregistered=result.should_remove_token,
        )
        return result

    @callback
    def _handle_daily_weather_tick(self, _now: Any = None) -> None:
        """Trigger the daily 07:00 Sora Assistant weather advisory evaluation."""
        self._hass.async_create_task(self.async_evaluate_daily_weather_advisory())

    async def async_evaluate_daily_weather_advisory(self) -> bool:
        """Evaluate today's weather once per local day and push silently to eligible devices."""
        now_local = dt_util.now() if dt_util is not None else datetime.now().astimezone()
        today_str = now_local.date().isoformat()
        if self._last_weather_advisory_date == today_str:
            return False

        weather_state = _pick_primary_weather_entity(self._hass)
        if weather_state is None:
            return False

        config = self._store.get_config()
        if config is None:
            return False

        attrs = getattr(weather_state, "attributes", {}) or {}
        temp_unit = str(attrs.get("temperature_unit") or "°C")
        wind_unit = str(attrs.get("wind_speed_unit") or "km/h")
        condition = str(getattr(weather_state, "state", "") or "").strip().lower()
        cur_temp = _normalize_temp_c(_parse_float(attrs.get("temperature")), temp_unit)
        cur_wind = _normalize_wind_kmh(_parse_float(attrs.get("wind_speed")), wind_unit)
        cur_uv = _parse_float(attrs.get("uv_index"))

        temp_max_c = cur_temp
        temp_min_c = cur_temp
        uv_max = cur_uv
        wind_kmh = cur_wind
        precip_mm: float | None = None
        precip_prob: float | None = None

        try:
            response = await self._hass.services.async_call(
                "weather",
                "get_forecasts",
                {"entity_id": weather_state.entity_id, "type": "daily"},
                blocking=True,
                return_response=True,
            )
            if isinstance(response, dict):
                entity_data = response.get(weather_state.entity_id)
                forecasts = entity_data.get("forecast") if isinstance(entity_data, dict) else None
                if isinstance(forecasts, list) and forecasts and isinstance(forecasts[0], dict):
                    fc = forecasts[0]
                    fc_cond = str(fc.get("condition") or "").strip().lower()
                    if fc_cond and fc_cond not in _WEATHER_INVALID_STATES:
                        condition = fc_cond
                    fc_max = _normalize_temp_c(_parse_float(fc.get("temperature")), temp_unit)
                    if fc_max is not None:
                        temp_max_c = fc_max
                    fc_min = _normalize_temp_c(_parse_float(fc.get("templow")), temp_unit)
                    if fc_min is not None:
                        temp_min_c = fc_min
                    elif fc_max is not None:
                        temp_min_c = fc_max
                    fc_uv = _parse_float(fc.get("uv_index"))
                    if fc_uv is not None:
                        uv_max = fc_uv
                    fc_wind = _normalize_wind_kmh(_parse_float(fc.get("wind_speed")), wind_unit)
                    if fc_wind is not None:
                        wind_kmh = fc_wind
                    precip_mm = _parse_float(fc.get("precipitation"))
                    precip_prob = _parse_float(fc.get("precipitation_probability"))
        except Exception as err:
            _LOGGER.debug(
                "weather.get_forecasts fallback to current state for %s: %s",
                weather_state.entity_id,
                err,
            )

        detail, metric_val, metric_unit = _classify_daily_weather(
            condition=condition,
            temp_max_c=temp_max_c,
            temp_min_c=temp_min_c,
            uv_max=uv_max,
            wind_kmh=wind_kmh,
            precip_mm=precip_mm,
            precip_prob=precip_prob,
        )
        self._last_weather_advisory_date = today_str

        friendly_name = str(attrs.get("friendly_name") or "").strip() or weather_state.entity_id
        meta = _EntityMetadata(
            entity_id=weather_state.entity_id,
            domain="weather",
            device_id="",
            device_name="Trợ lý Sora",
            area_id=UNASSIGNED_AREA_ID,
            room_name="",
            device_class=None,
            platform=None,
            has_real_device=False,
            friendly_name=friendly_name,
        )
        shared_event_id = f"weather_{today_str}_{uuid.uuid4().hex[:8]}"
        sent_any = False
        for reg_dev in self._store.list_devices():
            if not reg_dev.enabled or not reg_dev.fcm_token:
                continue
            is_active, _, _ = await self._async_resolve_live_auth(reg_dev)
            if not is_active:
                continue
            if not self._can_deliver_alert(reg_dev, PUSH_ERROR_WEATHER_ADVISORY, meta, True):
                continue
            send_res = await self._dispatch_if_ready(
                reg_dev=reg_dev,
                error_code=PUSH_ERROR_WEATHER_ADVISORY,
                meta=meta,
                error_detail=detail,
                metric_value=metric_val,
                metric_unit=metric_unit,
                area_allowed=True,
                shared_event_id=shared_event_id,
                skip_history_record=True,
                ttl_seconds=PUSH_WEATHER_ADVISORY_TTL_SECONDS,
                collapse_key=PUSH_WEATHER_ADVISORY_COLLAPSE_KEY,
                high_priority=(detail in {"storm", "heavy_rain"}),
            )
            if send_res is not None and send_res.success:
                sent_any = True
        return sent_any

    async def async_send_test_push(
        self,
        device_id: str,
        *,
        locale: str | None = None,
    ) -> FcmSendResult:
        """Send a verification test push notification to one registered device."""
        config = self._store.get_config()
        if config is None:
            return FcmSendResult(
                success=False,
                error_code="FCM_NOT_CONFIGURED",
                error_message="Firebase Service Account has not been configured on Home Assistant.",
            )
        reg_dev = self._store.get_device(device_id)
        if reg_dev is None:
            return FcmSendResult(
                success=False,
                error_code="DEVICE_NOT_REGISTERED",
                error_message="Push device is not registered on Home Assistant.",
            )

        now_ms = int(time.time() * 1000)
        event_id = f"test_{uuid.uuid4().hex[:12]}"
        payload = {
            "schema_version": "2",
            "alert_group": PUSH_GROUP_ENVIRONMENT,
            "error_code": "test",
            "error_detail": "",
            "alert_type": "test",
            "severity": "environment",
            "event_id": event_id,
            "ha_device_id": "",
            "device_name": PANEL_SIDEBAR_TITLE,
            "room_name": "",
            "entity_id": "",
            "action_kind": "",
            "action_entity_id": "",
            "metric_value": "",
            "metric_unit": "",
            "locale": locale or reg_dev.locale,
            "triggered_at_epoch_ms": str(now_ms),
            "is_test": "true",
        }
        if self._history_store is not None:
            await self._history_store.async_record(
                NotificationHistoryEntry(
                    event_id=event_id,
                    alert_group=PUSH_GROUP_ENVIRONMENT,
                    error_code="test",
                    alert_type="test",
                    severity="environment",
                    source="test",
                    device_name=PANEL_SIDEBAR_TITLE,
                    triggered_at_epoch_ms=now_ms,
                    is_test=True,
                    visibility="user_only",
                    target_user_key=build_push_user_key(reg_dev.ha_user_id, reg_dev.sora_account_id),
                )
            )
        result = await self._fcm_client.async_send_data_message(
            config,
            fcm_token=reg_dev.fcm_token,
            data=payload,
            high_priority=True,
            platform=reg_dev.platform,
            locale=locale or reg_dev.locale,
        )
        await self._store.async_mark_push_result(
            reg_dev.device_id,
            success=result.success,
            error=result.error_message,
            remove_if_unregistered=result.should_remove_token,
        )
        return result

    async def async_send_test_alert(
        self,
        error_code: str,
        *,
        device_id: str | None = None,
        locale: str | None = None,
    ) -> dict[str, Any]:
        """Send a simulated error_code test push to one or all registered devices."""
        clean_code = canonicalize_error_code(error_code)
        if clean_code is None:
            raise ValueError(f"Unsupported error_code: {error_code}")
        alert_group = error_code_to_group(clean_code) or PUSH_GROUP_ENVIRONMENT

        config = self._store.get_config()
        if config is None:
            return {
                "sent": False,
                "sent_count": 0,
                "failed_count": 0,
                "target_count": 0,
                "alert_group": alert_group,
                "error_code": clean_code,
                "alert_type": clean_code,
                "fcm_message_id": None,
                "error_message": "Firebase Service Account has not been configured on Home Assistant.",
            }

        if device_id:
            reg_dev = self._store.get_device(device_id)
            if reg_dev is None:
                return {
                    "sent": False,
                    "sent_count": 0,
                    "failed_count": 0,
                    "target_count": 0,
                    "alert_group": alert_group,
                    "error_code": clean_code,
                    "alert_type": clean_code,
                    "fcm_message_id": None,
                    "error_message": "Push device is not registered on Home Assistant.",
                }
            targets = [reg_dev]
        else:
            targets = [
                dev for dev in self._store.list_devices() if dev.fcm_token
            ]
            if not targets:
                return {
                    "sent": False,
                    "sent_count": 0,
                    "failed_count": 0,
                    "target_count": 0,
                    "alert_group": alert_group,
                    "error_code": clean_code,
                    "alert_type": clean_code,
                    "fcm_message_id": None,
                    "error_message": "No push devices are registered on Home Assistant.",
                }

        now_ms = int(time.time() * 1000)
        severity = _severity_for(alert_group)
        shared_test_event_id = f"test_{clean_code}_{uuid.uuid4().hex[:10]}"
        sent_count = 0
        failed_count = 0
        first_message_id: str | None = None
        last_error_message: str | None = None
        recorded_history = False

        for reg_dev in targets:
            effective_locale = locale or reg_dev.locale or "vi"
            samples = (
                _TEST_ALERT_SAMPLES_EN
                if effective_locale.lower().startswith("en")
                else _TEST_ALERT_SAMPLES_VI
            )
            sample = samples[clean_code]
            payload = {
                "schema_version": "2",
                "alert_group": alert_group,
                "error_code": clean_code,
                "error_detail": sample["error_detail"],
                "alert_type": clean_code,
                "safety_kind": sample["error_detail"],
                "severity": severity,
                "event_id": shared_test_event_id,
                "ha_device_id": "",
                "device_name": sample["device_name"],
                "room_name": sample["room_name"],
                "entity_id": "",
                "action_kind": "",
                "action_entity_id": "",
                "metric_value": sample["metric_value"],
                "metric_unit": sample["metric_unit"],
                "custom_title": sample["custom_title"],
                "custom_body": sample["custom_body"],
                "area_access": "true",
                "locale": effective_locale,
                "triggered_at_epoch_ms": str(now_ms),
                "is_test": "false",
            }
            if (
                self._history_store is not None
                and not recorded_history
                and clean_code != PUSH_ERROR_WEATHER_ADVISORY
            ):
                recorded_history = True
                target_user = (
                    build_push_user_key(targets[0].ha_user_id, targets[0].sora_account_id)
                    if device_id
                    else ""
                )
                await self._history_store.async_record(
                    NotificationHistoryEntry(
                        event_id=shared_test_event_id,
                        alert_group=alert_group,
                        error_code=clean_code,
                        error_detail=sample["error_detail"],
                        alert_type=clean_code,
                        severity=severity,
                        source="test",
                        title=sample["custom_title"],
                        body=sample["custom_body"],
                        device_name=sample["device_name"],
                        room_name=sample["room_name"],
                        metric_value=sample["metric_value"],
                        metric_unit=sample["metric_unit"],
                        safety_kind=sample["error_detail"],
                        triggered_at_epoch_ms=now_ms,
                        is_test=True,
                        visibility="user_only" if device_id else "all_users",
                        target_user_key=target_user,
                    )
                )
            is_weather_test = clean_code == PUSH_ERROR_WEATHER_ADVISORY
            res = await self._fcm_client.async_send_data_message(
                config,
                fcm_token=reg_dev.fcm_token,
                data=payload,
                high_priority=(
                    (sample["error_detail"] in {"storm", "heavy_rain"})
                    if is_weather_test
                    else (severity in {"critical", "security"})
                ),
                ttl_seconds=PUSH_WEATHER_ADVISORY_TTL_SECONDS if is_weather_test else 300,
                platform=reg_dev.platform,
                locale=effective_locale,
                collapse_key=PUSH_WEATHER_ADVISORY_COLLAPSE_KEY if is_weather_test else None,
            )
            await self._store.async_mark_push_result(
                reg_dev.device_id,
                success=res.success,
                error=res.error_message,
                remove_if_unregistered=res.should_remove_token,
            )
            if res.success:
                sent_count += 1
                if first_message_id is None:
                    first_message_id = res.message_id
            else:
                failed_count += 1
                last_error_message = res.error_message

        return {
            "sent": sent_count > 0,
            "sent_count": sent_count,
            "failed_count": failed_count,
            "target_count": len(targets),
            "alert_group": alert_group,
            "error_code": clean_code,
            "alert_type": clean_code,
            "fcm_message_id": first_message_id,
            "error_message": None if sent_count > 0 else last_error_message,
        }

    def _resolve_target_area_id(self, ha_device_id: str, entity_id: str) -> str:
        area_id = UNASSIGNED_AREA_ID
        try:
            ent_reg = er.async_get(self._hass)
            dev_reg = dr.async_get(self._hass)
            if entity_id and ent_reg is not None:
                ent_entry = ent_reg.async_get(entity_id)
                if ent_entry is not None:
                    if getattr(ent_entry, "area_id", None):
                        return str(ent_entry.area_id)
                    if getattr(ent_entry, "device_id", None) and not ha_device_id:
                        ha_device_id = str(ent_entry.device_id)
            if ha_device_id and dev_reg is not None:
                dev_entry = dev_reg.async_get(ha_device_id)
                if dev_entry is not None and getattr(dev_entry, "area_id", None):
                    return str(dev_entry.area_id)
        except Exception:
            pass
        return area_id

    async def async_send_custom_push(
        self,
        *,
        alert_group: str | None = None,
        error_code: str | None = None,
        error_detail: str = "",
        alert_type: str = "safety",
        title: str = "",
        body: str = "",
        ha_device_id: str = "",
        entity_id: str = "",
        target_device_id: str | None = None,
        ha_user_id: str | None = None,
        sora_account_id: str | None = None,
        family_account_id: str | None = None,
        priority: str | None = None,
        target: str | None = None,
        scope: str = "auto",
    ) -> int:
        """Send an explicit push notification (used by HA service `{DOMAIN}.send_push`)."""
        config = self._store.get_config()
        if config is None:
            return 0

        resolved_account_id = family_account_id or sora_account_id

        resolved_code = (error_code or alert_type or "custom").strip().lower()
        canonical_code = canonicalize_error_code(resolved_code) or resolved_code
        resolved_group = (
            (alert_group or "").strip().lower()
            or error_code_to_group(canonical_code)
            or ("custom" if resolved_code == "custom" else PUSH_GROUP_ENVIRONMENT)
        )
        severity = _severity_for_custom_push(
            resolved_group if resolved_group != "custom" else canonical_code,
            priority,
        )
        normalized_target = (target or "").strip().lower()
        normalized_scope = (scope or "auto").strip().lower()
        has_target_ref = bool((ha_device_id or "").strip() or (entity_id or "").strip())
        if normalized_scope in (PUSH_SCOPE_ALL_USERS, PUSH_SCOPE_ROOM_SCOPED):
            effective_scope = normalized_scope
        elif has_target_ref and severity != "critical":
            effective_scope = PUSH_SCOPE_ROOM_SCOPED
        else:
            effective_scope = PUSH_SCOPE_ALL_USERS

        target_area_id = self._resolve_target_area_id(ha_device_id, entity_id) if has_target_ref else None
        now_ms = int(time.time() * 1000)
        shared_svc_event_id = f"svc_{uuid.uuid4().hex[:12]}"
        if self._history_store is not None:
            if normalized_target == "admins_only":
                svc_visibility = "admin_only"
                svc_target_user = ""
            elif resolved_account_id or ha_user_id:
                svc_visibility = "user_only"
                svc_target_user = build_push_user_key(ha_user_id, resolved_account_id)
            elif effective_scope == PUSH_SCOPE_ROOM_SCOPED:
                svc_visibility = "room_scoped"
                svc_target_user = ""
            else:
                svc_visibility = "all_users"
                svc_target_user = ""
            await self._history_store.async_record(
                NotificationHistoryEntry(
                    event_id=shared_svc_event_id,
                    alert_group=resolved_group,
                    error_code=canonical_code,
                    error_detail=error_detail,
                    alert_type=canonical_code,
                    severity=severity,
                    source="automation" if canonical_code == "custom" else "push_device",
                    title=title,
                    body=body,
                    ha_device_id=ha_device_id,
                    area_id=target_area_id or "",
                    entity_id=entity_id,
                    triggered_at_epoch_ms=now_ms,
                    is_test=False,
                    visibility=svc_visibility,
                    target_user_key=svc_target_user,
                )
            )
        sent_count = 0

        for reg_dev in self._store.list_devices():
            if not reg_dev.enabled or not reg_dev.fcm_token:
                continue
            if target_device_id and reg_dev.device_id != target_device_id:
                continue
            if ha_user_id and reg_dev.ha_user_id != ha_user_id:
                continue
            if resolved_account_id and reg_dev.sora_account_id != resolved_account_id:
                continue
            if normalized_target == "admins_only" and reg_dev.sora_account_id is not None:
                continue

            is_active, all_rooms, allowed_areas = await self._async_resolve_live_auth(reg_dev)
            if not is_active:
                continue

            area_allowed = (
                True
                if target_area_id is None
                else self._check_area_allowed(target_area_id, all_rooms, allowed_areas)
            )
            if effective_scope == PUSH_SCOPE_ROOM_SCOPED and not area_allowed:
                continue

            if (
                canonical_code != "custom"
                and has_target_ref
                and resolved_group not in PUSH_MANDATORY_GROUPS
            ):
                if self._is_error_code_muted_for_device(reg_dev, canonical_code, ha_device_id, entity_id):
                    continue

            payload = {
                "schema_version": "2",
                "alert_group": resolved_group,
                "error_code": canonical_code,
                "error_detail": error_detail,
                "alert_type": canonical_code,
                "severity": severity,
                "event_id": shared_svc_event_id,
                "ha_device_id": ha_device_id,
                "device_name": "",
                "room_name": "",
                "entity_id": entity_id,
                "custom_title": title,
                "custom_body": body,
                "area_access": "true" if area_allowed else "false",
                "triggered_at_epoch_ms": str(now_ms),
                "is_test": "false",
            }
            res = await self._fcm_client.async_send_data_message(
                config,
                fcm_token=reg_dev.fcm_token,
                data=payload,
                high_priority=(severity in {"critical", "security"}),
                platform=reg_dev.platform,
                locale=reg_dev.locale,
            )
            await self._store.async_mark_push_result(
                reg_dev.device_id,
                success=res.success,
                error=res.error_message,
                remove_if_unregistered=res.should_remove_token,
            )
            if res.success:
                sent_count += 1
        return sent_count

    def _enrich_control_target_metadata(
        self,
        *,
        ha_device_id: str = "",
        entity_id: str = "",
        device_name: str = "",
        room_name: str = "",
        area_id: str = "",
    ) -> dict[str, str]:
        clean_dev_id = str(ha_device_id or "").strip()
        clean_eid = str(entity_id or "").strip()
        clean_name = sanitize_entity_name(str(device_name or "").strip())
        clean_room = str(room_name or "").strip()
        clean_area = str(area_id or "").strip()
        if clean_area == UNASSIGNED_AREA_ID:
            clean_area = ""

        try:
            ent_reg = er.async_get(self._hass)
            dev_reg = dr.async_get(self._hass)
            area_reg = ar.async_get(self._hass)

            if clean_eid and ent_reg is not None:
                ent_entry = ent_reg.async_get(clean_eid)
                if ent_entry is not None:
                    if not clean_area and getattr(ent_entry, "area_id", None):
                        clean_area = str(ent_entry.area_id)
                    if not clean_dev_id and getattr(ent_entry, "device_id", None):
                        clean_dev_id = str(ent_entry.device_id)
                    if not clean_name and getattr(ent_entry, "name", None):
                        clean_name = sanitize_entity_name(str(ent_entry.name))

            if clean_dev_id and dev_reg is not None:
                dev_entry = dev_reg.async_get(clean_dev_id)
                if dev_entry is not None:
                    if not clean_name:
                        raw_dev_name = (
                            getattr(dev_entry, "name_by_user", None)
                            or getattr(dev_entry, "name", None)
                            or ""
                        )
                        clean_name = sanitize_entity_name(str(raw_dev_name))
                    if not clean_area and getattr(dev_entry, "area_id", None):
                        clean_area = str(dev_entry.area_id)

            if clean_eid and not clean_name:
                st = self._hass.states.get(clean_eid)
                attrs = getattr(st, "attributes", {}) or {} if st is not None else {}
                friendly = str(attrs.get("friendly_name") or "").strip()
                if friendly:
                    clean_name = sanitize_entity_name(friendly)

            if clean_area and not clean_room and area_reg is not None:
                area_entry = area_reg.async_get_area(clean_area)
                if area_entry is not None and getattr(area_entry, "name", None):
                    clean_room = str(area_entry.name)
        except Exception:
            pass

        return {
            "ha_device_id": clean_dev_id,
            "entity_id": clean_eid,
            "device_name": clean_name,
            "room_name": clean_room,
            "area_id": clean_area,
        }

    async def async_dispatch_control_failure(
        self,
        *,
        failure_kind: str = "device_control",
        reason_code: str = "execution_error",
        target_entity_id: str = "",
        ha_device_id: str = "",
        target_name: str = "",
        room_name: str = "",
        area_id: str = "",
        failed_items: list[dict[str, Any]] | None = None,
        is_manual: bool = True,
        initiator_user_key: str | None = None,
        source_device_id: str | None = None,
    ) -> dict[str, Any]:
        """Deduplicate, scope, record history, and dispatch `control_failed` push notifications."""
        clean_kind = str(failure_kind or "device_control").strip().lower()
        if clean_kind not in PUSH_CONTROL_FAILURE_VALID_KINDS:
            clean_kind = "device_control"
        clean_reason = str(reason_code or "execution_error").strip().lower()
        if clean_reason not in PUSH_CONTROL_FAILURE_VALID_REASONS:
            clean_reason = "execution_error"

        top_meta = self._enrich_control_target_metadata(
            ha_device_id=ha_device_id,
            entity_id=target_entity_id,
            device_name=target_name,
            room_name=room_name,
            area_id=area_id,
        )
        clean_entity_id = top_meta["entity_id"]
        clean_dev_id = top_meta["ha_device_id"]
        clean_target_name = top_meta["device_name"]
        clean_room_name = top_meta["room_name"]
        clean_area_id = top_meta["area_id"]

        normalized_items: list[dict[str, str]] = []
        for raw_item in failed_items or ():
            if not isinstance(raw_item, dict):
                continue
            item_reason = str(raw_item.get("reason_code") or clean_reason).strip().lower()
            if item_reason not in PUSH_CONTROL_FAILURE_VALID_REASONS:
                item_reason = clean_reason
            enriched = self._enrich_control_target_metadata(
                ha_device_id=str(raw_item.get("ha_device_id") or ""),
                entity_id=str(raw_item.get("entity_id") or ""),
                device_name=str(raw_item.get("device_name") or ""),
                room_name=str(raw_item.get("room_name") or ""),
                area_id=str(raw_item.get("area_id") or ""),
            )
            enriched["reason_code"] = item_reason
            normalized_items.append(enriched)

        if not normalized_items and (clean_dev_id or clean_entity_id or clean_target_name):
            normalized_items.append(
                {
                    "ha_device_id": clean_dev_id,
                    "entity_id": clean_entity_id,
                    "device_name": clean_target_name,
                    "room_name": clean_room_name,
                    "area_id": clean_area_id,
                    "reason_code": clean_reason,
                }
            )

        dedup_scope = initiator_user_key if (is_manual and initiator_user_key) else "bg"
        dedup_target = clean_entity_id or clean_dev_id or clean_target_name or "unknown"
        dedup_key = (dedup_scope, dedup_target, clean_kind)
        dedup_window = (
            PUSH_CONTROL_FAILURE_MANUAL_DEDUP_SECONDS
            if clean_kind == "device_control"
            else PUSH_CONTROL_FAILURE_SCENARIO_DEDUP_SECONDS
        )
        now = time.time()
        last_dedup_at = self._control_failure_dedup.get(dedup_key)
        if last_dedup_at is not None and (now - last_dedup_at) < dedup_window:
            return {
                "sent": False,
                "sent_count": 0,
                "deduplicated": True,
                "history_recorded": False,
                "event_id": None,
                "fcm_configured": self._store.is_fcm_configured,
            }
        self._control_failure_dedup[dedup_key] = now

        failed_area_ids = list(
            dict.fromkeys(
                it["area_id"]
                for it in normalized_items
                if it.get("area_id") and it["area_id"] != UNASSIGNED_AREA_ID
            )
        )
        if not failed_area_ids and clean_area_id:
            failed_area_ids = [clean_area_id]

        scoped_items = [
            {"name": it["device_name"], "area_id": it["area_id"]}
            for it in normalized_items
            if it.get("device_name") or it.get("area_id")
        ]

        now_ms = int(now * 1000)
        config = self._store.get_config()
        fcm_configured = config is not None
        all_devices = self._store.list_devices()
        event_id = f"ctrl_{uuid.uuid4().hex[:12]}"
        error_detail = f"{clean_kind}:{clean_reason}"
        history_source = "push_device" if clean_kind == "device_control" else "automation"

        eligible_targets: list[tuple[RegisteredPushDevice, list[dict[str, str]]]] = []
        manual_history_allowed = False

        if is_manual and initiator_user_key:
            caller_devices = [
                dev
                for dev in all_devices
                if build_push_user_key(dev.ha_user_id, dev.sora_account_id) == initiator_user_key
            ]
            if not caller_devices:
                prefs = self._store.get_user_prefs(initiator_user_key)
                if prefs is None or prefs.updated_at == 0:
                    manual_history_allowed = True
                else:
                    manual_history_allowed = (
                        PUSH_GROUP_SYSTEM in prefs.alert_groups
                        and int(prefs.group_muted_until.get(PUSH_GROUP_SYSTEM) or 0) <= now_ms
                    )
            else:
                for reg_dev in caller_devices:
                    if not reg_dev.enabled:
                        continue
                    is_active, _, _ = await self._async_resolve_live_auth(reg_dev)
                    if not is_active:
                        continue
                    eff_groups, _, _, _, eff_muted_until = self._resolve_effective_user_prefs(reg_dev)
                    if PUSH_GROUP_SYSTEM not in eff_groups:
                        continue
                    if int(eff_muted_until.get(PUSH_GROUP_SYSTEM) or 0) > now_ms:
                        continue
                    if self._is_error_code_muted_for_device(
                        reg_dev,
                        "control_failed",
                        clean_dev_id,
                        clean_entity_id,
                    ):
                        continue
                    manual_history_allowed = True
                    if reg_dev.fcm_token:
                        eligible_targets.append((reg_dev, normalized_items))

            if not manual_history_allowed:
                return {
                    "sent": False,
                    "sent_count": 0,
                    "deduplicated": False,
                    "history_recorded": False,
                    "event_id": None,
                    "fcm_configured": fcm_configured,
                }
        else:
            for reg_dev in all_devices:
                if not reg_dev.enabled or not reg_dev.fcm_token:
                    continue
                is_active, all_rooms, allowed_areas = await self._async_resolve_live_auth(reg_dev)
                if not is_active:
                    continue
                is_admin_dev = reg_dev.sora_account_id is None
                if is_admin_dev or all_rooms:
                    visible_items = normalized_items
                else:
                    if not failed_area_ids:
                        continue
                    allowed_set = set(allowed_areas)
                    visible_items = [
                        it for it in normalized_items if it.get("area_id") in allowed_set
                    ]
                    if not visible_items:
                        continue

                eff_groups, eff_cooldown, _, _, eff_muted_until = self._resolve_effective_user_prefs(reg_dev)
                if PUSH_GROUP_SYSTEM not in eff_groups:
                    continue
                if int(eff_muted_until.get(PUSH_GROUP_SYSTEM) or 0) > now_ms:
                    continue
                if self._is_error_code_muted_for_device(
                    reg_dev,
                    "control_failed",
                    clean_dev_id,
                    clean_entity_id,
                ):
                    continue

                cd_target = clean_entity_id or clean_dev_id or "automation"
                cd_key = (reg_dev.device_id, cd_target, cd_target, "control_failed")
                last_at = self._last_sent_at.get(cd_key)
                if last_at is not None and eff_cooldown > 0 and (now - last_at) < eff_cooldown:
                    continue
                eligible_targets.append((reg_dev, visible_items))

            if not eligible_targets:
                return {
                    "sent": False,
                    "sent_count": 0,
                    "deduplicated": False,
                    "history_recorded": False,
                    "event_id": None,
                    "fcm_configured": fcm_configured,
                }

        def _format_metric(items: list[dict[str, str]]) -> tuple[str, str]:
            names = list(dict.fromkeys(it["device_name"] for it in items if it.get("device_name")))
            count = len(items) if items else 1
            return str(count), ", ".join(names)[:120]

        history_metric_val, history_metric_unit = _format_metric(normalized_items)
        history_recorded = False
        if self._history_store is not None:
            if is_manual and initiator_user_key:
                hist_visibility = "user_only"
                hist_target_user = initiator_user_key
            elif failed_area_ids:
                hist_visibility = "room_scoped"
                hist_target_user = ""
            else:
                hist_visibility = "admin_or_all_rooms"
                hist_target_user = ""

            history_recorded = await self._history_store.async_record(
                NotificationHistoryEntry(
                    event_id=event_id,
                    alert_group=PUSH_GROUP_SYSTEM,
                    error_code="control_failed",
                    error_detail=error_detail,
                    alert_type="control_failed",
                    severity="system",
                    source=history_source,
                    ha_device_id=clean_dev_id,
                    device_name=clean_target_name,
                    room_name=clean_room_name,
                    area_id=failed_area_ids[0] if failed_area_ids else "",
                    entity_id=clean_entity_id,
                    action_kind="",
                    action_entity_id="",
                    metric_value=history_metric_val,
                    metric_unit=history_metric_unit,
                    safety_kind=error_detail,
                    triggered_at_epoch_ms=now_ms,
                    is_test=False,
                    visibility=hist_visibility,
                    target_user_key=hist_target_user,
                    area_ids=failed_area_ids,
                    scoped_items=scoped_items,
                )
            )

        sent_count = 0
        if config is not None:
            for reg_dev, visible_items in eligible_targets:
                if not is_manual:
                    cd_target = clean_entity_id or clean_dev_id or "automation"
                    cd_key = (reg_dev.device_id, cd_target, cd_target, "control_failed")
                    self._last_sent_at[cd_key] = now

                m_val, m_unit = _format_metric(visible_items)
                recip_room = clean_room_name
                if not recip_room and len(visible_items) == 1:
                    recip_room = visible_items[0].get("room_name", "")
                payload = {
                    "schema_version": "2",
                    "alert_group": PUSH_GROUP_SYSTEM,
                    "error_code": "control_failed",
                    "error_detail": error_detail,
                    "alert_type": "control_failed",
                    "severity": "system",
                    "event_id": event_id,
                    "ha_device_id": clean_dev_id,
                    "device_name": clean_target_name,
                    "room_name": recip_room,
                    "entity_id": clean_entity_id,
                    "action_kind": "",
                    "action_entity_id": "",
                    "metric_value": m_val,
                    "metric_unit": m_unit,
                    "safety_kind": error_detail,
                    "area_access": "true",
                    "triggered_at_epoch_ms": str(now_ms),
                    "is_test": "false",
                }
                res = await self._fcm_client.async_send_data_message(
                    config,
                    fcm_token=reg_dev.fcm_token,
                    data=payload,
                    high_priority=False,
                    platform=reg_dev.platform,
                    locale=reg_dev.locale,
                )
                await self._store.async_mark_push_result(
                    reg_dev.device_id,
                    success=res.success,
                    error=res.error_message,
                    remove_if_unregistered=res.should_remove_token,
                )
                if res.success:
                    sent_count += 1

        return {
            "sent": sent_count > 0,
            "sent_count": sent_count,
            "deduplicated": False,
            "history_recorded": history_recorded,
            "event_id": event_id if (history_recorded or sent_count > 0) else None,
            "fcm_configured": fcm_configured,
        }
