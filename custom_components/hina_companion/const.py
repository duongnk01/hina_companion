"""Constants for the Hina Companion integration."""

import re

DOMAIN = "hina_companion"
VERSION = "2.14.0"
API_VERSION = 1

CLOUD_SYNC_SCHEMA_VERSION = 1
MAX_USER_PROFILE_BYTES = 262_144  # 256 KB
MAX_HOME_CONFIG_BYTES = 524_288   # 512 KB
CLOUD_SYNC_MAX_STRING_LEN = 2048
CLOUD_SYNC_MAX_REVISION = 10_000

STORAGE_VERSION = 1
USER_PROFILE_STORAGE_PREFIX = f"{DOMAIN}.user_profile"
HOME_CONFIG_STORAGE_KEY = f"{DOMAIN}.home_config"
USER_KEY_PATTERN = re.compile(r"^(ha|family|sora):[a-zA-Z0-9_-]{1,96}$")
APP_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
EVENT_USER_PROFILE_UPDATED = f"{DOMAIN}_user_profile_updated"
EVENT_HOME_CONFIG_UPDATED = f"{DOMAIN}_home_config_updated"

REMOTES_SCHEMA_VERSION = 1
REMOTES_STORAGE_KEY = f"{DOMAIN}.remotes"
REMOTE_ID_PATTERN = re.compile(r"^[a-z0-9_-]{1,64}$")
SIGNAL_REMOTE_ADDED = f"{DOMAIN}_remote_added"
SIGNAL_REMOTE_REMOVED = f"{DOMAIN}_remote_removed"
PLATFORMS: tuple[str, ...] = (
    "climate",
    "fan",
    "light",
    "media_player",
    "cover",
    "button",
    "device_tracker",
    "sensor",
    "binary_sensor",
)

MOBILE_TRACKER_SCHEMA_VERSION = 2
MOBILE_TRACKER_STORAGE_VERSION = 1
MOBILE_TRACKER_STORAGE_KEY = f"{DOMAIN}.mobile_trackers"
MOBILE_TRACKER_HTTP_UPDATE_URL = f"/api/{DOMAIN}/tracker/update"
MOBILE_TRACKER_HTTP_VIEW_REGISTERED_KEY = f"{DOMAIN}_mobile_tracker_http_registered"
SIGNAL_MOBILE_TRACKER_ADDED = f"{DOMAIN}_mobile_tracker_added"
SIGNAL_MOBILE_TRACKER_UPDATED = f"{DOMAIN}_mobile_tracker_updated"
SIGNAL_MOBILE_TRACKER_REMOVED = f"{DOMAIN}_mobile_tracker_removed"
MOBILE_TRACKER_DEVICE_ID_PREFIX = "mobile_tracker_"

IR_DB_DIR_NAME = "hina_companion/ir_db"
IR_DB_INDEX_FILENAME = "index.json"
IR_DB_RF_MODELS_FILENAME = "rf_models.json"
IR_DB_FINGERPRINTS_FILENAME = "fingerprints.json.gz"
IR_DB_FINGERPRINTS_CACHE_FILENAME = ".fingerprints_cache.json.gz"
IR_DB_BRANDS_DIR_NAME = "brands"
IR_DB_SCHEMA_VERSION = 1
IR_DB_HTTP_VIEW_REGISTERED_KEY = f"{DOMAIN}_ir_db_http_registered"

BRAND_ID_PATTERN = re.compile(r"^[a-z0-9_-]{1,64}$")

PANEL_URL_PATH = "hina-companion"
PANEL_SIDEBAR_TITLE = "Hina Companion"
PANEL_SIDEBAR_ICON = "mdi:cloud-cog-outline"
PANEL_ASSET_URL = f"/api/{DOMAIN}/panel.js"
PANEL_WEBCOMPONENT_NAME = "hina-companion-panel"
PANEL_HTTP_VIEW_REGISTERED_KEY = f"{DOMAIN}_panel_http_registered"

AUTH_SCHEMA_VERSION = 1
AUTH_STORAGE_KEY = f"{DOMAIN}.auth"
UNASSIGNED_AREA_ID = "__UNASSIGNED__"
EVENT_AUTH_UPDATED = f"{DOMAIN}_auth_updated"
AUTH_OTP_TTL_SECONDS = 120
AUTH_OTP_MAX_ATTEMPTS = 5
AUTH_OTP_RATE_LIMIT_WINDOW_SECONDS = 60
AUTH_OTP_HTTP_URL = f"/api/{DOMAIN}/auth/exchange_otp"
AUTH_OTP_HTTP_VIEW_REGISTERED_KEY = f"{DOMAIN}_auth_otp_http_registered"

PUSH_STORAGE_VERSION = 1
PUSH_SCHEMA_VERSION = 2
PUSH_CONFIG_STORAGE_KEY = f"{DOMAIN}.push_config"
PUSH_DEVICES_STORAGE_KEY = f"{DOMAIN}.push_devices"

PUSH_SCOPE_ALL_USERS = "all_users"
PUSH_SCOPE_ROOM_SCOPED = "room_scoped"
PUSH_VALID_SCOPES: tuple[str, ...] = (PUSH_SCOPE_ALL_USERS, PUSH_SCOPE_ROOM_SCOPED)

PUSH_GROUP_SAFETY = "safety"
PUSH_GROUP_SECURITY = "security"
PUSH_GROUP_ENVIRONMENT = "environment"
PUSH_GROUP_MAINTENANCE = "maintenance"
PUSH_GROUP_SYSTEM = "system"
PUSH_GROUP_ASSISTANT = "assistant"
PUSH_ALERT_GROUPS: tuple[str, ...] = (
    PUSH_GROUP_SAFETY,
    PUSH_GROUP_SECURITY,
    PUSH_GROUP_ENVIRONMENT,
    PUSH_GROUP_MAINTENANCE,
    PUSH_GROUP_SYSTEM,
    PUSH_GROUP_ASSISTANT,
)
PUSH_MANDATORY_GROUPS: tuple[str, ...] = (PUSH_GROUP_SAFETY,)
PUSH_DEFAULT_GROUP_SCOPES: dict[str, str] = {
    PUSH_GROUP_SAFETY: PUSH_SCOPE_ALL_USERS,
    PUSH_GROUP_SECURITY: PUSH_SCOPE_ROOM_SCOPED,
    PUSH_GROUP_ENVIRONMENT: PUSH_SCOPE_ROOM_SCOPED,
    PUSH_GROUP_MAINTENANCE: PUSH_SCOPE_ROOM_SCOPED,
    PUSH_GROUP_SYSTEM: PUSH_SCOPE_ROOM_SCOPED,
    PUSH_GROUP_ASSISTANT: PUSH_SCOPE_ALL_USERS,
}

PUSH_ERROR_CODE_TO_GROUP: dict[str, str] = {
    # SAFETY (9)
    "siren": PUSH_GROUP_SAFETY,
    "smoke": PUSH_GROUP_SAFETY,
    "gas": PUSH_GROUP_SAFETY,
    "co": PUSH_GROUP_SAFETY,
    "water_leak": PUSH_GROUP_SAFETY,
    "overload": PUSH_GROUP_SAFETY,
    "water_heater_fault": PUSH_GROUP_SAFETY,
    "valve_fault": PUSH_GROUP_SAFETY,
    "water_level_overflow": PUSH_GROUP_SAFETY,
    # SECURITY (6)
    "door": PUSH_GROUP_SECURITY,
    "tamper": PUSH_GROUP_SECURITY,
    "vibration": PUSH_GROUP_SECURITY,
    "human_detected": PUSH_GROUP_SECURITY,
    "tracker_zone": PUSH_GROUP_SECURITY,
    "doorbell_ring": PUSH_GROUP_SECURITY,
    # ENVIRONMENT (6)
    "temp": PUSH_GROUP_ENVIRONMENT,
    "humidity": PUSH_GROUP_ENVIRONMENT,
    "air_quality": PUSH_GROUP_ENVIRONMENT,
    "water_level_low": PUSH_GROUP_ENVIRONMENT,
    "soil_moisture_low": PUSH_GROUP_ENVIRONMENT,
    "soil_moisture_high": PUSH_GROUP_ENVIRONMENT,
    # MAINTENANCE (5)
    "air_filter": PUSH_GROUP_MAINTENANCE,
    "water_full": PUSH_GROUP_MAINTENANCE,
    "water_empty": PUSH_GROUP_MAINTENANCE,
    "vacuum_consumable": PUSH_GROUP_MAINTENANCE,
    "vacuum_dock_maintenance": PUSH_GROUP_MAINTENANCE,
    # SYSTEM (8)
    "firmware_update": PUSH_GROUP_SYSTEM,
    "control_failed": PUSH_GROUP_SYSTEM,
    "device_offline": PUSH_GROUP_SYSTEM,
    "battery_low": PUSH_GROUP_SYSTEM,
    "vacuum_error": PUSH_GROUP_SYSTEM,
    "printer_3d_finished": PUSH_GROUP_SYSTEM,
    "printer_3d_error": PUSH_GROUP_SYSTEM,
    "printer_3d_ams_humidity": PUSH_GROUP_SYSTEM,
    # ASSISTANT (1)
    "weather_advisory": PUSH_GROUP_ASSISTANT,
}
PUSH_VALID_ERROR_CODES: tuple[str, ...] = tuple(PUSH_ERROR_CODE_TO_GROUP.keys())
PUSH_LEGACY_SAFETY_ERROR_CODES: tuple[str, ...] = ("smoke", "gas", "co", "water_leak")

# Backward-compatible aliases while callers migrate from v1 flat alert types to 2-tier error codes.
PUSH_VALID_ALERT_TYPES: tuple[str, ...] = PUSH_VALID_ERROR_CODES
PUSH_DEFAULT_ENABLED_ALERT_TYPES: tuple[str, ...] = PUSH_VALID_ERROR_CODES
PUSH_ALLOWED_COOLDOWNS_SECONDS: tuple[int, ...] = (0, 60, 300, 900, 1800)
PUSH_DEFAULT_COOLDOWN_SECONDS = 300
PUSH_SERVICE_SEND = "send_push"
DEVICE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_.:-]{4,128}$")

PUSH_MANDATORY_ALERT_TYPES: tuple[str, ...] = tuple(
    code for code, grp in PUSH_ERROR_CODE_TO_GROUP.items() if grp in PUSH_MANDATORY_GROUPS
)
PUSH_DEFAULT_ALERT_SCOPES: dict[str, str] = {
    code: PUSH_DEFAULT_GROUP_SCOPES[grp] for code, grp in PUSH_ERROR_CODE_TO_GROUP.items()
}
PUSH_ALLOWED_OFFLINE_DELAY_MINUTES: tuple[int, ...] = (5, 15, 30, 60)
PUSH_DEFAULT_OFFLINE_DELAY_MINUTES = 15
PUSH_OFFLINE_STARTUP_GRACE_SECONDS = 180
PUSH_OFFLINE_BATCH_WINDOW_SECONDS = 15
PUSH_OFFLINE_BATCH_MIN_DEVICES = 3
PUSH_BATTERY_LOW_THRESHOLD = 15.0
PUSH_BATTERY_RECOVERY_HYSTERESIS = 25.0
PUSH_VACUUM_CONSUMABLE_LOW_THRESHOLD = 15.0
PUSH_VACUUM_CONSUMABLE_RECOVERY_HYSTERESIS = 25.0
PUSH_GROUPS_VERSION = 3

PUSH_ERROR_WEATHER_ADVISORY = "weather_advisory"
PUSH_WEATHER_ADVISORY_HOUR = 7
PUSH_WEATHER_ADVISORY_MINUTE = 0
PUSH_WEATHER_ADVISORY_TTL_SECONDS = 3600
PUSH_WEATHER_ADVISORY_COLLAPSE_KEY = "sora_weather_advisory"
PUSH_WATER_LEVEL_RECOVERY_HYSTERESIS = 5.0
PUSH_SOIL_MOISTURE_RECOVERY_HYSTERESIS = 5.0
PUSH_SOIL_OVERWATERED_DELAY_MINUTES = 30
PUSH_THRESHOLD_CATEGORIES: tuple[str, ...] = (
    "temp_humidity",
    "outlet_current",
    "lock_open",
    "air_quality",
    "tracker_zone",
    "water_level",
    "soil_moisture",
)
PUSH_DEVICE_OFFLINE_MINUTES = PUSH_DEFAULT_OFFLINE_DELAY_MINUTES

PUSH_CONTROL_FAILURE_MANUAL_DEDUP_SECONDS = 3.0
PUSH_CONTROL_FAILURE_SCENARIO_DEDUP_SECONDS = 5.0
PUSH_CONTROL_FAILURE_MANUAL_INTENT_TTL_SECONDS = 60.0
PUSH_CONTROL_FAILURE_VALID_REASONS: tuple[str, ...] = (
    "device_offline",
    "no_response",
    "permission_denied",
    "service_not_found",
    "execution_error",
)
PUSH_CONTROL_FAILURE_VALID_KINDS: tuple[str, ...] = (
    "device_control",
    "scene_run",
    "script_run",
    "automation_run",
)
DEVICE_THRESHOLDS_STORAGE_KEY = f"{DOMAIN}.device_thresholds"
EVENT_THRESHOLDS_UPDATED = f"{DOMAIN}_thresholds_updated"
PUSH_USER_PREFS_STORAGE_KEY = f"{DOMAIN}.push_user_prefs"
EVENT_USER_PUSH_PREFS_UPDATED = f"{DOMAIN}_user_push_prefs_updated"
PUSH_HISTORY_STORAGE_KEY = f"{DOMAIN}.push_history"
PUSH_HISTORY_MAX_ITEMS = 200
PUSH_HISTORY_RETENTION_DAYS = 30
EVENT_NOTIFICATION_HISTORY_UPDATED = f"{DOMAIN}_notification_history_updated"
PUSH_SYSTEM_ALERT_TYPES: tuple[str, ...] = (
    "auth_security",
    "cloud_sync",
)
