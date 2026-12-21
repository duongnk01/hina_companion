# Hina Companion Protocol Specification

- **Integration Version:** `2.11.0` (LIVE `hina_companion`) / `2.11.0-dev` (DEV `hina_companion_dev`)
- **Wire API Version:** `API_VERSION = 1`
- **Push Schema Version:** `PUSH_SCHEMA_VERSION = 2`
- **Companion SDK & Flutter Bridge Contract:** See [`hina_core/PROTOCOL.md`](../hina_core/PROTOCOL.md) (`hina_core` `2.25.0`, `SDK_VERSION_CODE = 55`)

---

## 1. Overview, Domains & Versioning

`hina_companion` is the standalone Home Assistant Custom Integration (`custom_components/hina_companion/`) providing Family Auth (OTP + token accounts), 2-Tier Cloud Sync (`user_profile` + `home_config`), bundled IR/RF Database & Smart Match, Virtual Remote entities (`ir`/`rf`), Push Notifications v2 (FCM HTTP v1 + Notification History + Control Failure Monitor), and the built-in Web Admin Panel.

### Domains
| Variant | `DOMAIN` | Manifest Version | Sidebar Title | Panel URL Path | Purpose |
| --- | --- | --- | --- | --- | --- |
| **LIVE** | `hina_companion` | `2.11.0` | `Hina Companion` | `/hina-companion` | Production HACS release |
| **DEV** | `hina_companion_dev` | `2.11.0-dev` | `Hina Companion (Dev)` | `/hina-companion-dev` | Parallel Home Assistant test installation |
| **Legacy fallback** | `sora_home` | `< 2.9.0` | — | — | Optional fallback probing in legacy clients only |

- **Single instance rule:** Home Assistant Config Flow allows only one entry per integration domain (`single_instance_allowed`).
- **Dynamic domain prefixing:** All WebSocket command types (`{domain}/...`), HTTP routes (`/api/{domain}/...`), Home Assistant bus events (`{domain}_...`), and services (`{domain}.send_push`) use the active `DOMAIN`.
- **IR DB shared directory (`IR_DB_DIR_NAME`):** Both LIVE and DEV read from `/config/hina_companion/ir_db` (`index.json`, `rf_models.json`, `fingerprints.json.gz`, `brands/*.json[.gz]`).

### Schema Version Constants
| Subsystem | Constant | Value |
| --- | --- | --- |
| Integration Wire API | `API_VERSION` | `1` |
| Persistent Store Format | `STORAGE_VERSION` / `PUSH_STORAGE_VERSION` | `1` |
| Cloud Sync | `CLOUD_SYNC_SCHEMA_VERSION` | `1` |
| Family Auth | `AUTH_SCHEMA_VERSION` | `1` |
| IR DB | `IR_DB_SCHEMA_VERSION` | `1` |
| Virtual Remotes | `REMOTES_SCHEMA_VERSION` | `1` |
| Push Notifications | `PUSH_SCHEMA_VERSION` | `2` |

---

## 2. Admin Sidebar Panel & Dynamic Branding

Registered via `panel_custom.async_register_panel(...)` in [`panel.py`](custom_components/hina_companion/panel.py):

- `frontend_url_path`: `PANEL_URL_PATH` (`"hina-companion"` or `"hina-companion-dev"`)
- `sidebar_title`: `PANEL_SIDEBAR_TITLE` (`"Hina Companion"` or `"Hina Companion (Dev)"`)
- `sidebar_icon`: `"mdi:cloud-cog-outline"`
- `webcomponent_name`: `"hina-companion-panel"`
- `module_url`: `f"/api/{DOMAIN}/panel.js"` (served with `Cache-Control: no-store`)
- `require_admin`: `True`
- `config`: `{"domain": DOMAIN, "brand_title": PANEL_SIDEBAR_TITLE}`

In [`frontend/hina-companion-panel.js`](custom_components/hina_companion/frontend/hina-companion-panel.js), `set panel(panel)` reads `panel.config.domain` and `panel.config.brand_title` dynamically:
- `_wsType(path)` resolves `${this._domain}/${path}` (used for every `hass.callWS(...)` request and event filter).
- `_apiUrl(path)` resolves `/api/${this._domain}/${path}` (used for HTTP downloads such as `/api/${domain}/ir_db/brands/${brand_id}`).
- Default UI/export labels reflect `this._brandTitle` (`Hina Companion`) and neutral `hina_*` naming (e.g., `hina_scene_button`, `hina_ir_brand_${brandId}.json`).

---

## 3. Identity, Auth Tokens & Backward Compatibility

### Canonical `user_key` Format
- **Regex (`USER_KEY_PATTERN`):** `^(ha|family|sora):[a-zA-Z0-9_-]{1,96}$`
- **Safe `.storage` suffix mapping:**
  - `ha:<id>` ↔ `ha_<id>`
  - `family:<id>` ↔ `family_<id>`
  - `sora:<id>` ↔ `sora_<id>`
- **Storage continuity & dual cleanup:**
  - Existing Sora Home deployments store per-user push records under `sora:<account_id>`. `build_push_user_key(ha_user_id, family_account_id)` retains `sora:<id>` for Push storage continuity while `family_user_key_variants(account_id)` resolves both `("sora:<id>", "family:<id>")`.
  - When deleting a Family account or inspecting `admin/get`, both `family:<id>` and `sora:<id>` Cloud Sync profiles and push preferences are checked/cleaned up.

### Family Tokens & Auth Compatibility
- **Token format:** `FamilyAuthStoreManager.async_login(...)` issues `fam_<urlsafe>` tokens (legacy `sora_` tokens stored on disk continue to authenticate until revoked/rotated).
- **Login & OTP Exchange responses:** Return **both** `"family_token"` and `"sora_token"` with the identical token value so neutral apps and Sora Home work interchangeably.
- **WebSocket commands accepting a Family session token:** Accept either `"family_token"` (preferred) or `"sora_token"` (legacy fallback) via `_extract_family_token(msg)`.
- **Wire Error Codes:**
  - `"invalid_sora_token"` is intentionally preserved on the wire whenever a `family_token`/`sora_token` is missing, malformed, expired, revoked, or belongs to a disabled account so existing clients (e.g. `SoraAuthViewModel`) reject and clear the session reliably.
  - Other standard WS error codes: `"account_disabled"`, `"not_ready"`, `"not_loaded"`, `"forbidden"`, `"validation_error"`, `"payload_too_large"`, `"not_found"`, `"unauthorized"`, `"rate_limited"`.

### White-Label HA Labels in `PushAlertEngine`
When inspecting Home Assistant device/entity labels for device-role overrides (for example overriding a switch as a water valve or siren), `_has_override_type_label(labels, type_slug)` matches case-insensitively against any white-label prefix:
- `*_type_<type_slug>` (e.g., `hina_type_doorbell`, `nova_type_valve`, `sora_type_camera`)
- `*:type:<type_slug>` (e.g., `hina:type:doorbell`, `nova:type:valve`, `sora:type:valve`)

---

## 4. WebSocket API Contract (`51` Commands)

All commands are registered via `homeassistant.components.websocket_api.async_register_command`. Access levels:
- **HA User:** Any authenticated Home Assistant WebSocket connection (`connection.user`).
- **Admin:** Requires `connection.user.is_admin`.
- **Dual (HA or Family):** If `family_token` / `sora_token` is supplied, validates the Family session; otherwise uses `connection.user`.

### 4.1 Core (`1` Command)
| Command `{domain}/...` | Access | Request Fields | Response Fields |
| --- | --- | --- | --- |
| `{domain}/info` | HA User | — | `version`, `api_version`, `home_signature`, `home_name`, `capabilities` (`cloud_sync.app_id_namespacing = true`, `push.apns_supported = true`) |

### 4.2 Cloud Sync (`9` Commands)
Limits: `MAX_USER_PROFILE_BYTES = 262_144` (256 KB), `MAX_HOME_CONFIG_BYTES = 524_288` (512 KB), `CLOUD_SYNC_MAX_STRING_LEN = 2048`, `CLOUD_SYNC_MAX_REVISION = 10_000` (wraps around to `1`).
Optional Tier-1 `app_id` namespace: `APP_ID_PATTERN = ^[a-z0-9][a-z0-9_-]{0,63}$`. Omitting `app_id` (or passing `null`/blank) targets the legacy `.storage/{domain}.user_profile.<safe_user_key>` record and omits `"app_id"` from the response; passing `"app_id"` stores `.storage/{domain}.user_profile.<safe_user_key>.<app_id>` separately so multiple client apps (e.g., Sora Home and white-label Flutter apps) never overwrite each other's UI settings.

| Command `{domain}/...` | Access | Request Fields | Key Response Fields |
| --- | --- | --- | --- |
| `{domain}/profile/get` | Dual (HA or Family) | `family_token?`, `sora_token?`, `app_id?` | Per-user Tier-1 profile JSON (`revision`, `user_key`, `app_id?`, settings/rooms/devices prefs) |
| `{domain}/profile/patch` | Dual (HA or Family) | `family_token?`, `sora_token?`, `app_id?`, `expected_revision?`, `patch: dict` (`sections`) | Updated Tier-1 profile JSON with incremented `revision` (auto-assigns `1..10000`) |
| `{domain}/profile/admin/list` | Admin | `app_id?` (optional filter) | `profiles: list[{user_key, app_id?, revision, updated_at, account_info?}]` (discovers default & app-scoped profiles) |
| `{domain}/profile/admin/get` | Admin | `user_key`, `app_id?` | Full profile + `push_user_prefs` (resolving sibling `family:`/`sora:` prefs if present) |
| `{domain}/profile/admin/delete` | Admin | `user_key`, `app_id?` | `{deleted: bool, user_key, app_id: str\|null}` |
| `{domain}/home_config/get` | Dual (HA or Family) | `family_token?`, `sora_token?` | Shared Tier-2 Home Config JSON (`revision`, shared rooms/scenes/devices metadata) |
| `{domain}/home_config/patch` | Dual (HA or Family; non-readonly) | `family_token?`, `sora_token?`, `expected_revision?`, `patch: dict` | Updated Tier-2 Home Config JSON (rejects read-only Family accounts with `"forbidden"`) |
| `{domain}/home_config/admin/get` | Admin | — | Full Tier-2 Home Config JSON |
| `{domain}/home_config/admin/reset` | Admin | — | `{reset: true, revision}` |

### 4.3 IR / RF Database (`2` Commands)
| Command `{domain}/...` | Access | Request Fields | Key Response Fields |
| --- | --- | --- | --- |
| `{domain}/ir_db/index` | HA User | — | `available`, `schema_version`, `generated_at_utc`, `encoding`, `command_prefix`, `gzipped`, `rf_capable_models`, `brands` |
| `{domain}/ir_db/match` | HA User | Learned signal sample / code payload | Ranked IR DB brand/profile matches with similarity scores |

### 4.4 Virtual Remotes (`4` Commands)
Platforms (`PLATFORMS`): `climate`, `fan`, `light`, `media_player`, `cover`, `button`. Signal types: `"ir"` | `"rf"`. `REMOTE_ID_PATTERN = ^[a-z0-9_-]{1,64}$`.

| Command `{domain}/...` | Access | Request Fields | Key Response Fields |
| --- | --- | --- | --- |
| `{domain}/remotes/create` | HA User | `name`, `blaster_remote_entity_id`, `category?`, `signal_type?` (`ir`\|`rf`), `commands?`, `buttons?`, `climate?`, `blaster_device_id?`, `blaster_integration?`, `area_id?`, `brand_id?`, `source?` | Summary (`remote_id`, `ha_device_id`, `entity_ids`, `name`, `category`, `signal_type`, `area_id`, `blaster_device_id`, `blaster_remote_entity_id`, `created_at`) |
| `{domain}/remotes/list` | HA User | — | `remotes: list[summary]` |
| `{domain}/remotes/get` | HA User | `remote_id` | Full stored remote record + resolved `ha_device_id` & `entity_ids` (`"not_found"` if absent) |
| `{domain}/remotes/delete` | HA User | `remote_id` | `{deleted: bool, remote_id}` (removes storage + HA device registry entry) |

### 4.5 Family Auth (`15` Commands)
Constants: `AUTH_OTP_TTL_SECONDS = 120`, `AUTH_OTP_MAX_ATTEMPTS = 5`, `AUTH_OTP_RATE_LIMIT_WINDOW_SECONDS = 60`, `UNASSIGNED_AREA_ID = "__UNASSIGNED__"`.

| Command `{domain}/...` | Access | Request Fields | Key Response Fields |
| --- | --- | --- | --- |
| `{domain}/auth/otp/create` | Admin | `account_id`, `expires_in_seconds?` | `{otp_id, otp_code, account_id, expires_at}` |
| `{domain}/auth/otp/list` | Admin | — | `{otps: list[...]}` |
| `{domain}/auth/otp/revoke` | Admin | `otp_id` | `{revoked: bool}` |
| `{domain}/auth/accounts/list` | Admin | — | `{accounts: list[...]}` (normalized account summaries without password hashes) |
| `{domain}/auth/accounts/create` | Admin | `username`, `password`, `display_name`, `role?`, `allowed_area_ids?`, `all_rooms?`, `permissions?`, `disabled?`, `kiosk_pin?` (unique 6 digits) | `{account: {...}}` (`has_kiosk_pin`, never exposes hash) |
| `{domain}/auth/accounts/update` | Admin | `account_id`, `display_name?`, `role?`, `allowed_area_ids?`, `all_rooms?`, `permissions?`, `disabled?`, `kiosk_pin?` (`""`/`null` clears) | `{account: {...}}` |
| `{domain}/auth/accounts/reset_password` | Admin | `account_id`, `new_password` | `{updated: bool}` |
| `{domain}/auth/accounts/delete` | Admin | `account_id` | `{deleted: bool}` (revokes sessions + deletes `family:<id>` & `sora:<id>` Cloud Sync & Push prefs) |
| `{domain}/auth/sessions/list` | Admin | `account_id?` | `{sessions: list[...]}` |
| `{domain}/auth/sessions/revoke` | Admin | `session_id` | `{revoked: bool}` |
| `{domain}/auth/login` | HA User | `username`, `password`, `device_name?` | `{family_token, sora_token, session, account, scope}` |
| `{domain}/auth/me` | Family Token | `family_token?`, `sora_token?` | `{account, session, scope}` |
| `{domain}/auth/logout` | Family Token | `family_token?`, `sora_token?` | `{logged_out: bool}` |
| `{domain}/auth/change_password` | Family Token | `family_token?`, `sora_token?`, `old_password`, `new_password` | `{changed: bool}` |
| `{domain}/auth/scope_metadata` | Family Token | `family_token?`, `sora_token?` | `{account_id, all_rooms, allowed_area_ids, unassigned_area_id, permissions, disabled}` |

### 4.6 Push Notifications, Thresholds, History & Control Failure (`20` Commands)
Constants: `DEVICE_ID_PATTERN = ^[a-zA-Z0-9_.:-]{4,128}$`, `PUSH_ALLOWED_COOLDOWNS_SECONDS = (0, 60, 300, 900, 1800)`, `PUSH_ALLOWED_OFFLINE_DELAY_MINUTES = (5, 15, 30, 60)`, `PUSH_HISTORY_MAX_ITEMS = 200`, `PUSH_HISTORY_RETENTION_DAYS = 30`.

| Command `{domain}/...` | Access | Request Fields | Key Response Fields |
| --- | --- | --- | --- |
| `{domain}/push/register` | Dual (HA or Family) | `device_id`, `fcm_token`, `platform?` (`android`\|`ios`), `device_name?`, `app_version?`, `enabled?`, `muted_error_codes?` / `muted_alert_types?`, `device_muted_error_codes?` / `device_muted_alert_types?`, `cooldown_seconds?`, `quiet_hours?`, `locale?`, `family_token?`, `sora_token?` | `{registered: true, device: {...}}` |
| `{domain}/push/unregister` | Dual (HA or Family) | `device_id`, `family_token?`, `sora_token?` | `{removed: bool}` |
| `{domain}/push/status` | Dual (HA or Family) | `device_id?`, `family_token?`, `sora_token?` | `{fcm_configured, schema_version, registered_devices, current_device?}` |
| `{domain}/push/test` | Dual (HA or Family) | `device_id?`, `title?`, `body?`, `error_code?`, `alert_type?`, `family_token?`, `sora_token?` | `{sent_count, failed_count, results: list[...]}` |
| `{domain}/push/thresholds_get` | Dual (HA or Family) | `family_token?`, `sora_token?` | Shared thresholds config (`temp_humidity`, `outlet_current`, `lock_open`, `air_quality`, `tracker_zone`, `water_level`, `soil_moisture`, `offline_delay_minutes`) |
| `{domain}/push/thresholds_set` | Admin or Family w/ `can_manage_shared_thresholds` | Same threshold payload + `family_token?`, `sora_token?` | Updated shared thresholds config |
| `{domain}/push/user_prefs_get` | Dual (HA or Family) | `family_token?`, `sora_token?` | Per-user `enabled`, `muted_error_codes`, `device_muted_error_codes`, `cooldown_seconds`, `quiet_hours`, `locale` |
| `{domain}/push/user_prefs_set` | Dual (HA or Family) | Partial/full prefs + `family_token?`, `sora_token?` | Updated per-user push prefs (also syncs to all devices registered by this user) |
| `{domain}/push/history/list` | Dual (HA or Family) | `limit?`, `before_id?`, `alert_group?`, `unread_only?`, `family_token?`, `sora_token?` | `{items: list[...], unread_count, has_more}` |
| `{domain}/push/history/mark_read` | Dual (HA or Family) | `ids?: list[str]`, `mark_all?: bool`, `family_token?`, `sora_token?` | `{updated_count, unread_count}` |
| `{domain}/push/history/delete` | Dual (HA or Family) | `ids?: list[str]`, `delete_all?: bool`, `family_token?`, `sora_token?` | `{deleted_count, unread_count}` |
| `{domain}/push/report_control_failure` | Dual (HA or Family) | `target_name`, `reason` (`device_offline`\|`no_response`\|`permission_denied`\|`service_not_found`\|`execution_error`), `kind` (`device_control`\|`scene_run`\|`script_run`\|`automation_run`), `ha_device_id?`, `entity_id?`, `detail?`, `family_token?`, `sora_token?` | `{recorded: bool, sent_count, deduped: bool}` |
| `{domain}/push/register_manual_intent` | Dual (HA or Family) | `entity_id?`, `ha_device_id?`, `ttl_seconds?`, `family_token?`, `sora_token?` | `{registered: bool, expires_at_epoch_ms}` |
| `{domain}/push/admin/config_get` | Admin | — | Masked FCM config (`configured`, `project_id`, `client_email`, etc.) |
| `{domain}/push/admin/config_set` | Admin | `service_account_json` (dict or JSON string) | `{configured: true, project_id, client_email}` |
| `{domain}/push/admin/config_clear` | Admin | — | `{configured: false}` |
| `{domain}/push/admin/devices_list` | Admin | — | `{devices: list[{device_id, platform, device_name, ..., family_account_id, family_session_id, sora_account_id, sora_session_id}]}` |
| `{domain}/push/admin/device_delete` | Admin | `device_id` | `{deleted: bool}` |
| `{domain}/push/admin/policy_get` | Admin | — | `{alert_scopes: dict[error_code, scope], mandatory_groups}` |
| `{domain}/push/admin/policy_set` | Admin | `alert_scopes?: dict[error_code, "all_users"\|"room_scoped"]` | Updated policy dict |

### 4.7 Kiosk 3D (`5` Commands)
Defaults: `standby_mode = "view_only_house"`, `idle_timeout_seconds = 90` (`15..3600`), `default_plan_id = "main"`, PIN rate limit: `5` failures per `300s` → `60s` lockout (escalating to `300s`).

| Command `{domain}/...` | Access | Request Fields | Key Response Fields |
| --- | --- | --- | --- |
| `{domain}/kiosk3d/config_get` | HA User | — | `standby_mode`, `standby_area_ids`, `default_plan_id`, `idle_timeout_seconds`, `has_admin_pin`, `neonplan3d_available` |
| `{domain}/kiosk3d/config_set` | Admin | `standby_mode?`, `standby_area_ids?`, `default_plan_id?`, `idle_timeout_seconds?`, `admin_pin?` (unique 6 digits, `""`/`null` clears) | Updated public config dict |
| `{domain}/kiosk3d/pin_login` | HA User | `pin` (6 digits), `device_name?`, `app_version?`, `device_id?` | `{mode: "family"\|"admin", verified, family_token?, sora_token?, session_id?, account?, scope_metadata?}` (`rate_limited` / `invalid_pin` / `account_disabled`) |
| `{domain}/kiosk3d/building` | Dual (HA or Family) | `plan_id?`, `family_token?`, `sora_token?`, `mode?` (`standby`\|`family`\|`admin`), `admin_pin?` | `{plan_id, revision, has_access, all_rooms, view_only, allowed_room_ids, allowed_entity_ids, building}` (server-sanitized) |
| `{domain}/kiosk3d/call_service` | Dual (HA or Family) | `domain`, `service`, `service_data?`, `family_token?`, `sora_token?`, `mode?` | `{ok: true}` (enforces safe domain allowlist + area scope) |

---

## 5. HTTP Endpoints (`3` Views)

| Method & Path | `requires_auth` | Request / Headers | Responses & Headers |
| --- | --- | --- | --- |
| `GET /api/{domain}/ir_db/brands/{brand_id}` | `True` (HA Bearer/Session) | Path `brand_id` (`^[a-z0-9_-]{1,64}$`); optional `If-None-Match` | `200 OK` (JSON or gzipped binary payload + `ETag`, `X-Hina-Ir-Sha256`, `X-Hina-Ir-Gzipped`), `304 Not Modified`, `400`, `404` |
| `POST /api/{domain}/auth/exchange_otp` | `False` | JSON body `{otp_code: str, device_name?: str}` | `200 OK` `{family_token, sora_token, session, account, scope, ha_access_token?}` or `400` / `401` / `409` / `429` / `500` / `503` |
| `GET /api/{domain}/panel.js` | `False` | — | `200 OK` (`application/javascript`, `Cache-Control: no-store`) or `404` |

---

## 6. Home Assistant Bus Events (`6`) & Service (`1`)

### Bus Events
- `{domain}_auth_updated`: Emitted on Family OTP, account, or session changes.
- `{domain}_user_profile_updated`: Emitted when Cloud Sync Tier-1 profile changes or is deleted.
- `{domain}_home_config_updated`: Emitted when Cloud Sync Tier-2 home config changes or resets.
- `{domain}_thresholds_updated`: Emitted when shared alert thresholds are updated.
- `{domain}_user_push_prefs_updated`: Emitted when per-user push preferences change.
- `{domain}_notification_history_updated`: Emitted when notification history items are appended, marked read, or deleted.
- `{domain}_kiosk3d_updated`: Emitted when Kiosk 3D config changes (`action: "config_updated"`) or when `neonplan3d` saves a building (`action: "building_updated"`, `plan_id`, `revision`).

### Service: `{domain}.send_push`
Schema (`SEND_PUSH_SCHEMA` in [`push/service.py`](custom_components/hina_companion/push/service.py)):
- `alert_group`: `"safety" | "security" | "environment" | "system"`
- `error_code`: Any of the 32 `PUSH_VALID_ERROR_CODES` (or custom override mapped to group)
- `error_detail`: `str`
- `alert_type`: legacy alias for `error_code`
- `title`, `body`, `message`: `str` (`message` falls back to `body`)
- `priority`: `"normal" | "high" | "critical"` (default `"high"`)
- `target`: `"all_devices" | "admins_only"` (default `"all_devices"`)
- `scope`: `"auto" | "all_users" | "room_scoped"` (default `"auto"`)
- Targeting filters: `ha_device_id?`, `entity_id?`, `device_id?`, `ha_user_id?`, `family_account_id?`, `sora_account_id?`

---

## 7. Push Notification v2 Schema & Error Codes (`32`)

### 4 Alert Groups & Scope Defaults
| Group | Mandatory? (`PUSH_MANDATORY_GROUPS`) | Default Scope | Error Codes (`32` total in `PUSH_ERROR_CODE_TO_GROUP`) |
| --- | --- | --- | --- |
| `safety` | **Yes** (cannot be globally muted by user) | `all_users` | `siren`, `smoke`, `gas`, `co`, `water_leak`, `overload`, `water_heater_fault`, `valve_fault`, `water_level_overflow` (`9`) |
| `security` | No | `room_scoped` | `door`, `tamper`, `vibration`, `human_detected`, `tracker_zone`, `doorbell_ring` (`6`) |
| `environment` | No | `room_scoped` | `temp`, `humidity`, `air_quality`, `air_filter`, `water_full`, `water_empty`, `water_level_low`, `soil_moisture_low`, `soil_moisture_high` (`9`) |
| `system` | No | `room_scoped` | `firmware_update`, `control_failed`, `device_offline`, `battery_low`, `vacuum_error`, `printer_3d_finished`, `printer_3d_error`, `printer_3d_ams_humidity` (`8`) |

### FCM HTTP v1 `data` Payload Keys
Every FCM `message.data` entry is serialized as `dict[str, str]` with these canonical keys:
- `schema_version`: `"2"`
- `alert_group`: `"safety" | "security" | "environment" | "system"`
- `error_code`: canonical code (or `"custom"`)
- `error_detail`: subtype / detail string (e.g., `"batch"`, `"single"`, error reason)
- `alert_type`: legacy mirror of `error_code`
- `safety_kind`: legacy subtype / detail string
- `severity`: `"critical" | "security" | "environment" | "system" | "high" | "normal"`
- `event_id`: unique notification ID
- `ha_device_id`, `device_name`, `room_name`, `entity_id`
- `action_kind`, `action_entity_id` (optional quick-action context)
- `metric_value`, `metric_unit` (optional numeric reading)
- `custom_title`, `custom_body` (present for service/custom pushes)
- `area_access`: `"true" | "false"`
- `triggered_at_epoch_ms`: stringified epoch milliseconds
- `is_test`: `"true" | "false"`

### Transport Notes & Planned Phase 2 Extensions
- **Current Multi-Platform Transport (`v2.11.0`):** `build_fcm_v1_payload` / `FcmHttpV1Client.async_send_data_message` in [`push/fcm_client.py`](custom_components/hina_companion/push/fcm_client.py):
  - **All platforms:** Sends `message.android = {"priority": "HIGH" | "NORMAL", "ttl": "<seconds>s"}` and Schema v2 `message.data`.
  - **Apple / iOS (`platform` in `{"ios", "apple", "ipados", "tvos", "macos"}`):** Also attaches `message.apns`:
    - `headers`: `apns-push-type: "alert"`, `apns-priority: "10"` (urgent/safety/critical/security) or `"5"` (normal), `apns-expiration: "<unix_epoch_seconds>"`.
    - `payload.aps`: `alert: {"title", "body"}` (prefers `custom_title`/`custom_body`, otherwise localized VI/EN fallback by `reg_dev.locale`), `sound: "default"`, `mutable-content: 1`, `content-available: 1`, `interruption-level: "time-sensitive"` or `"active"`, optional `thread-id` (`alert_group`) and `category` (`action_kind`).
- **Planned (Phase 3 — Commercial Multi-App):** Multi-app FCM service accounts keyed by `app_id`, `OptionsFlow` module/brand overrides, and server-side Family Auth enforcement.
