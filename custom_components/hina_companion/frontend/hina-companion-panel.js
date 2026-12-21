const escapeHtml = (value) => {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
};

const formatBytes = (bytes) => {
  if (typeof bytes !== "number" || Number.isNaN(bytes)) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
};

const formatTimestamp = (value) => {
  if (!value) return "—";
  const date = typeof value === "number" ? new Date(value) : new Date(String(value));
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString();
};

class HinaCompanionPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._panel = null;
    this._domain = "hina_companion";
    this._brandTitle = "Hina Companion";
    this._narrow = false;
    this._loaded = false;
    this._loading = false;
    this._tab = "overview";

    // Family auth state
    this._accounts = [];
    this._areas = [];
    this._sessions = [];
    this._otps = [];
    this._latestOtp = null;
    this._editing = null;
    this._resetTarget = null;
    this._kioskConfig = null;

    // Cloud Sync & Hina Companion state
    this._info = null;
    this._cloudProfiles = [];
    this._homeConfig = null;
    this._remotes = [];
    this._irDb = null;
    this._remoteSearch = "";
    this._remoteSignalFilter = "all";
    this._irSearch = "";
    this._irSubTab = "brands";
    this._pushConfig = null;
    this._pushDevices = [];
    this._pushPolicy = null;
    this._pushJsonDraft = "";
    this._pushBusy = false;
    this._pushTestingType = null;
    this._pushTestGroup = "safety";
    this._pushTestErrorCode = "smoke";

    // Shared UI state
    this._status = "";
    this._error = "";
    this._modal = null; // { title, subtitle, jsonText, downloadName }
    this._toast = null;
  }

  set hass(hass) {
    const firstAttach = !this._hass && Boolean(hass);
    this._hass = hass;
    if (firstAttach && !this._loaded) {
      this._loaded = true;
      this._render();
      this._refreshAll();
    }
  }

  set narrow(narrow) {
    this._narrow = Boolean(narrow);
    if (this._loaded) {
      this._render();
    }
  }

  set panel(panel) {
    this._panel = panel || null;
    const cfg = (panel && panel.config) || {};
    const nextDomain =
      (typeof cfg.domain === "string" && cfg.domain.trim()) ||
      this._domain;
    const nextBrandTitle =
      (typeof cfg.brand_title === "string" && cfg.brand_title.trim()) ||
      (typeof panel?.title === "string" && panel.title.trim()) ||
      this._brandTitle;
    const domainChanged = nextDomain !== this._domain;
    const titleChanged = nextBrandTitle !== this._brandTitle;
    this._domain = nextDomain;
    this._brandTitle = nextBrandTitle;
    if (this._loaded) {
      if (domainChanged) {
        this._refreshAll();
      } else if (titleChanged) {
        this._render();
      }
    }
  }

  _wsType(path) {
    return `${this._domain}/${path}`;
  }

  _apiUrl(path) {
    return `/api/${this._domain}/${path}`;
  }

  _showToast(message, isError = false) {
    this._toast = { message, isError };
    this._render();
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => {
      this._toast = null;
      this._render();
    }, 3200);
  }

  async _callWs(msg) {
    if (!this._hass) return null;
    return this._hass.callWS(msg);
  }

  async _refreshAll() {
    if (!this._hass || this._loading) return;
    this._loading = true;
    this._error = "";
    this._render();

    try {
      const [accRes, sessRes, otpRes, cloudProfilesRes, homeConfigRes, infoRes, remotesRes, irDbRes, pushCfgRes, pushDevsRes, pushPolicyRes, kioskCfgRes] =
        await Promise.all([
          this._callWs({ type: this._wsType("auth/accounts/list") }),
          this._callWs({ type: this._wsType("auth/sessions/list") }),
          this._callWs({ type: this._wsType("auth/otp/list") }),
          this._callWs({ type: this._wsType("profile/admin/list") }),
          this._callWs({ type: this._wsType("home_config/admin/get") }),
          this._callWs({ type: this._wsType("info") }),
          this._callWs({ type: this._wsType("remotes/list") }),
          this._callWs({ type: this._wsType("ir_db/index") }),
          this._callWs({ type: this._wsType("push/admin/config_get") }).catch(() => null),
          this._callWs({ type: this._wsType("push/admin/devices_list") }).catch(() => null),
          this._callWs({ type: this._wsType("push/admin/policy_get") }).catch(() => null),
          this._callWs({ type: this._wsType("kiosk3d/config_get") }).catch(() => null),
        ]);

      this._accounts = (accRes && accRes.accounts) || [];
      this._areas = (accRes && accRes.areas) || [];
      this._sessions = (sessRes && sessRes.sessions) || [];
      this._otps = (otpRes && otpRes.otps) || [];
      this._cloudProfiles = Array.isArray(cloudProfilesRes?.profiles) ? cloudProfilesRes.profiles : [];
      this._homeConfig = homeConfigRes || null;

      this._info = infoRes || null;
      this._remotes = Array.isArray(remotesRes?.remotes) ? remotesRes.remotes : [];
      this._irDb = irDbRes || null;
      this._pushConfig = pushCfgRes || null;
      this._pushDevices = Array.isArray(pushDevsRes?.devices) ? pushDevsRes.devices : [];
      this._pushPolicy = pushPolicyRes || {
        group_scopes: {
          safety: "all_users",
          security: "room_scoped",
          environment: "room_scoped",
          maintenance: "room_scoped",
          system: "room_scoped",
          assistant: "all_users",
        },
        home_mandatory_groups: { safety: true },
        home_mandatory_muted_until: {},
        offline_delay_minutes: 15,
      };
      this._kioskConfig = kioskCfgRes || null;
    } catch (err) {
      this._error = (err && err.message) || `Không thể tải dữ liệu ${this._brandTitle}.`;
    } finally {
      this._loading = false;
      this._render();
    }
  }

  // ── Family Auth Actions ────────────────────────────────────────────────────

  async _createOtp() {
    this._error = "";
    const noteEl = this.shadowRoot.getElementById("otp-note");
    const note = noteEl ? noteEl.value.trim() : "";
    try {
      this._latestOtp = await this._callWs({ type: this._wsType("auth/otp/create"), note });
      this._status = "Đã tạo mã OTP ghép nối mới (hiệu lực 2 phút).";
      await this._refreshAll();
    } catch (err) {
      this._error = (err && err.message) || "Tạo OTP thất bại.";
      this._render();
    }
  }

  async _revokeOtp(otpId) {
    try {
      await this._callWs({ type: this._wsType("auth/otp/revoke"), otp_id: otpId });
      this._status = "Đã hủy mã OTP.";
      await this._refreshAll();
    } catch (err) {
      this._error = (err && err.message) || "Không thể hủy OTP.";
      this._render();
    }
  }

  async _revokeSession(sessionId, revokeHaToken) {
    try {
      await this._callWs({
        type: this._wsType("auth/sessions/revoke"),
        session_id: sessionId,
        revoke_ha_token: !!revokeHaToken,
      });
      this._status = "Đã thu hồi phiên đăng nhập.";
      await this._refreshAll();
    } catch (err) {
      this._error = (err && err.message) || "Thu hồi phiên thất bại.";
      this._render();
    }
  }

  async _saveAccount(e) {
    e.preventDefault();
    this._error = "";
    const root = this.shadowRoot;
    const displayName = root.getElementById("acc-display").value.trim();
    const enabled = root.getElementById("acc-enabled").checked;
    const allRooms = root.getElementById("perm-all-rooms").checked;
    const areaBoxes = Array.from(root.querySelectorAll(".area-check:checked"));
    const allowedAreaIds = areaBoxes.map((el) => el.value);
    const permissions = {
      all_rooms: allRooms,
      allowed_area_ids: allRooms ? [] : allowedAreaIds,
      modify_devices: root.getElementById("perm-modify-devices").checked,
      manage_devices: root.getElementById("perm-manage-devices").checked,
      modify_automations: root.getElementById("perm-modify-automations").checked,
    };

    try {
      const kioskPinInput = root.getElementById("acc-kiosk-pin");
      const clearKioskPin = root.getElementById("acc-clear-kiosk-pin")?.checked || false;
      const kioskPinVal = kioskPinInput ? kioskPinInput.value.trim() : "";
      if (this._editing && this._editing.account_id) {
        const payload = {
          type: this._wsType("auth/accounts/update"),
          account_id: this._editing.account_id,
          display_name: displayName,
          enabled,
          permissions,
        };
        if (clearKioskPin) {
          payload.kiosk_pin = "";
        } else if (kioskPinVal) {
          payload.kiosk_pin = kioskPinVal;
        }
        await this._callWs(payload);
        this._status = `Đã cập nhật tài khoản ${this._editing.username}.`;
      } else {
        const username = root.getElementById("acc-username").value.trim();
        const password = root.getElementById("acc-password").value;
        const payload = {
          type: this._wsType("auth/accounts/create"),
          username,
          display_name: displayName || username,
          password,
          enabled,
          permissions,
        };
        if (kioskPinVal) {
          payload.kiosk_pin = kioskPinVal;
        }
        await this._callWs(payload);
        this._status = `Đã tạo tài khoản ${username}.`;
      }
      this._editing = null;
      await this._refreshAll();
    } catch (err) {
      this._error = (err && err.message) || "Lưu tài khoản thất bại.";
      this._render();
    }
  }

  async _saveKioskConfig(e) {
    e.preventDefault();
    this._error = "";
    const root = this.shadowRoot;
    const standbyMode = root.getElementById("kiosk-standby-mode")?.value || "view_only_house";
    const idleTimeout = Number(root.getElementById("kiosk-idle-timeout")?.value || 90);
    const defaultPlan = root.getElementById("kiosk-default-plan")?.value.trim() || "main";
    const adminPin = root.getElementById("kiosk-admin-pin")?.value.trim() || "";
    const clearAdminPin = root.getElementById("kiosk-clear-admin-pin")?.checked || false;
    const standbyAreas = Array.from(root.querySelectorAll(".kiosk-area-check:checked")).map((el) => el.value);
    const payload = {
      type: this._wsType("kiosk3d/config_set"),
      standby_mode: standbyMode,
      standby_area_ids: standbyAreas,
      default_plan_id: defaultPlan,
      idle_timeout_seconds: idleTimeout,
    };
    if (clearAdminPin) {
      payload.admin_pin = "";
    } else if (adminPin) {
      payload.admin_pin = adminPin;
    }
    try {
      await this._callWs(payload);
      this._status = "Đã lưu cấu hình 3D Kiosk.";
      await this._refreshAll();
    } catch (err) {
      this._error = (err && err.message) || "Lưu cấu hình 3D Kiosk thất bại.";
      this._render();
    }
  }

  async _deleteAccount(accountId, username) {
    if (!confirm(`Xóa tài khoản "${username}" và toàn bộ phiên đang đăng nhập?`)) return;
    try {
      await this._callWs({ type: this._wsType("auth/accounts/delete"), account_id: accountId });
      this._status = `Đã xóa tài khoản ${username}.`;
      await this._refreshAll();
    } catch (err) {
      this._error = (err && err.message) || "Xóa tài khoản thất bại.";
      this._render();
    }
  }

  async _submitResetPassword(e) {
    e.preventDefault();
    if (!this._resetTarget) return;
    const newPassword = this.shadowRoot.getElementById("reset-new-pw").value;
    try {
      await this._callWs({
        type: this._wsType("auth/accounts/reset_password"),
        account_id: this._resetTarget.account_id,
        new_password: newPassword,
      });
      this._status = `Đã đặt lại mật khẩu cho ${this._resetTarget.username}.`;
      this._resetTarget = null;
      await this._refreshAll();
    } catch (err) {
      this._error = (err && err.message) || "Đặt lại mật khẩu thất bại.";
      this._render();
    }
  }

  // ── Cloud Sync Profile & Home-Shared Config Actions ────────────────────────

  async _inspectCloudProfile(userKey, appId = null) {
    if (!this._hass || !userKey) return;
    const cleanApp = appId ? String(appId).trim() : "";
    try {
      const res = await this._callWs({
        type: this._wsType("profile/admin/get"),
        user_key: userKey,
        ...(cleanApp ? { app_id: cleanApp } : {}),
        include_payload: true,
      });
      if (!res?.exists) {
        this._showToast("Người dùng này chưa có Cloud Profile.", true);
        return;
      }
      const meta = this._cloudProfiles.find(
        (p) => p.user_key === userKey && (p.app_id || "") === cleanApp
      );
      const label = meta?.display_name || meta?.username || userKey;
      const safeName = userKey.replace(/[^a-zA-Z0-9_-]/g, "_");
      const appSuffix = cleanApp ? `_${cleanApp.replace(/[^a-zA-Z0-9_-]/g, "_")}` : "";
      this._modal = {
        title: `Cloud Profile: ${label}`,
        subtitle: `Key: ${userKey}${cleanApp ? ` • App: ${cleanApp}` : ""} • Rev ${res.revision ?? 0} • Device: ${res.device_name || "—"} • App Ver: ${res.app_version || "—"} • Size: ${formatBytes(res.size_bytes)}`,
        jsonText: JSON.stringify(res, null, 2),
        downloadName: `hina_user_profile_${safeName}${appSuffix}.json`,
      };
      this._render();
    } catch (err) {
      this._showToast(`Không tải được Cloud Profile: ${err?.message || err}`, true);
    }
  }

  async _downloadCloudProfile(userKey, appId = null) {
    if (!this._hass || !userKey) return;
    const cleanApp = appId ? String(appId).trim() : "";
    try {
      const res = await this._callWs({
        type: this._wsType("profile/admin/get"),
        user_key: userKey,
        ...(cleanApp ? { app_id: cleanApp } : {}),
        include_payload: true,
      });
      if (!res?.exists) {
        this._showToast("Người dùng này chưa có Cloud Profile.", true);
        return;
      }
      const safeName = userKey.replace(/[^a-zA-Z0-9_-]/g, "_");
      const appSuffix = cleanApp ? `_${cleanApp.replace(/[^a-zA-Z0-9_-]/g, "_")}` : "";
      this._triggerDownload(
        `hina_user_profile_${safeName}${appSuffix}.json`,
        JSON.stringify(res, null, 2)
      );
      this._showToast(`Đã tải xuống Cloud Profile (${userKey}${cleanApp ? ` / ${cleanApp}` : ""}).`);
    } catch (err) {
      this._showToast(`Tải xuống thất bại: ${err?.message || err}`, true);
    }
  }

  async _deleteCloudProfile(userKey, label, appId = null) {
    if (!this._hass || !userKey) return;
    const cleanApp = appId ? String(appId).trim() : "";
    const scopeLabel = cleanApp ? `${userKey} / app: ${cleanApp}` : userKey;
    if (!window.confirm(`Xóa Cloud Profile của "${label || userKey}" (${scopeLabel})? Hành động này không thể hoàn tác.`)) {
      return;
    }
    try {
      await this._callWs({
        type: this._wsType("profile/admin/delete"),
        user_key: userKey,
        ...(cleanApp ? { app_id: cleanApp } : {}),
      });
      this._showToast(`Đã xóa Cloud Profile của "${label || userKey}"${cleanApp ? ` (${cleanApp})` : ""}.`);
      await this._refreshAll();
    } catch (err) {
      this._showToast(`Xóa Cloud Profile thất bại: ${err?.message || err}`, true);
    }
  }

  async _inspectHomeConfig() {
    if (!this._hass) return;
    try {
      const res = await this._callWs({ type: this._wsType("home_config/admin/get") });
      this._homeConfig = res || this._homeConfig;
      this._modal = {
        title: "Home-Shared Cloud Config",
        subtitle: `Revision ${res?.revision ?? 0} • Device: ${res?.device_name || "—"} • Size: ${formatBytes(res?.size_bytes ?? 0)}`,
        jsonText: JSON.stringify(res, null, 2),
        downloadName: "hina_home_config.json",
      };
      this._render();
    } catch (err) {
      this._showToast(`Không tải được Home Config: ${err?.message || err}`, true);
    }
  }

  async _downloadHomeConfig() {
    if (!this._hass) return;
    try {
      const res = await this._callWs({ type: this._wsType("home_config/admin/get") });
      this._triggerDownload("hina_home_config.json", JSON.stringify(res, null, 2));
      this._showToast("Đã tải xuống Home-Shared Config.");
    } catch (err) {
      this._showToast(`Tải xuống thất bại: ${err?.message || err}`, true);
    }
  }

  async _resetHomeConfig() {
    if (!this._hass) return;
    if (!window.confirm("Đặt lại toàn bộ Home-Shared Config (tuỳ biến thiết bị & công tắc cảnh)? Hành động này không thể hoàn tác.")) {
      return;
    }
    try {
      await this._callWs({ type: this._wsType("home_config/admin/reset") });
      this._showToast("Đã đặt lại Home-Shared Config.");
      await this._refreshAll();
    } catch (err) {
      this._showToast(`Đặt lại thất bại: ${err?.message || err}`, true);
    }
  }

  async _inspectRemote(remoteId) {
    if (!this._hass) return;
    try {
      const res = await this._callWs({
        type: this._wsType("remotes/get"),
        remote_id: remoteId,
      });
      this._modal = {
        title: `Remote: ${res.name || remoteId}`,
        subtitle: `ID: ${remoteId} • ${String(res.signal_type || "").toUpperCase()} • Category: ${res.category || "—"}`,
        jsonText: JSON.stringify(res, null, 2),
        downloadName: `${this._domain}_remote_${remoteId}.json`,
      };
      this._render();
    } catch (err) {
      this._showToast(`Failed to load remote: ${err?.message || err}`, true);
    }
  }

  async _deleteRemote(remoteId, name) {
    if (!this._hass) return;
    if (
      !window.confirm(
        `Delete virtual remote "${name || remoteId}" (${remoteId}) and its HA entities?`
      )
    ) {
      return;
    }
    try {
      await this._callWs({
        type: this._wsType("remotes/delete"),
        remote_id: remoteId,
      });
      this._showToast(`Deleted remote "${name || remoteId}".`);
      await this._refreshAll();
    } catch (err) {
      this._showToast(`Delete failed: ${err?.message || err}`, true);
    }
  }

  async _inspectBrand(brandId, brandName) {
    if (!this._hass) return;
    try {
      const response = await this._hass.fetchWithAuth(
        this._apiUrl(`ir_db/brands/${encodeURIComponent(brandId)}`)
      );
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const isGzipped = response.headers.get("X-Hina-Ir-Gzipped") === "true";
      let text;
      if (isGzipped && typeof DecompressionStream !== "undefined" && response.body) {
        const decompressedStream = response.body.pipeThrough(
          new DecompressionStream("gzip")
        );
        text = await new Response(decompressedStream).text();
      } else if (isGzipped) {
        const buf = await response.arrayBuffer();
        const blob = new Blob([buf], { type: "application/gzip" });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `${brandId}.json.gz`;
        link.click();
        URL.revokeObjectURL(url);
        this._showToast(`Downloaded compressed brand file ${brandId}.json.gz.`);
        return;
      } else {
        text = await response.text();
      }

      let formatted = text;
      try {
        formatted = JSON.stringify(JSON.parse(text), null, 2);
      } catch {
        // Keep raw text if not valid JSON.
      }
      this._modal = {
        title: `IR Brand: ${brandName || brandId}`,
        subtitle: `brand_id: ${brandId} • SHA-256: ${response.headers.get("X-Hina-Ir-Sha256") || "—"}`,
        jsonText: formatted,
        downloadName: `hina_ir_brand_${brandId}.json`,
      };
      this._render();
    } catch (err) {
      this._showToast(`Failed to fetch brand "${brandId}": ${err?.message || err}`, true);
    }
  }

  _triggerDownload(filename, content) {
    const blob = new Blob([content], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  }

  async _copyText(text, label = "Copied to clipboard.") {
    try {
      await navigator.clipboard.writeText(text);
      this._showToast(label);
    } catch {
      this._showToast("Clipboard copy failed.", true);
    }
  }

  // ── Render Sections ────────────────────────────────────────────────────────

  _renderAccountsTab() {
    const isEdit = !!(this._editing && this._editing.account_id);
    const ed = this._editing || {
      username: "",
      display_name: "",
      enabled: true,
      permissions: {
        all_rooms: false,
        allowed_area_ids: [],
        modify_devices: false,
        manage_devices: false,
        modify_automations: false,
      },
    };
    const perms = ed.permissions || {};
    const profileByKey = new Map();
    for (const p of this._cloudProfiles) {
      const existing = profileByKey.get(p.user_key);
      if (!existing || (existing.app_id && !p.app_id)) {
        profileByKey.set(p.user_key, p);
      }
    }

    return `
      <div class="card">
        <div class="card-header">
          <div>
            <h3>Danh sách tài khoản Family</h3>
            <p class="muted">Quản lý thành viên &amp; phạm vi quyền truy cập trong gia đình</p>
          </div>
          <button class="btn btn-primary" id="btn-new-account">+ Tạo tài khoản</button>
        </div>
        ${
          this._accounts.length === 0
            ? `<div class="muted">Chưa có tài khoản Family nào.</div>`
            : this._accounts
                .map((a) => {
                  const prof = profileByKey.get(`family:${a.account_id}`) || profileByKey.get(`sora:${a.account_id}`);
                  return `
          <div class="row">
            <div>
              <div>
                <strong>${escapeHtml(a.display_name)}</strong>
                <span class="muted">(@${escapeHtml(a.username)})</span>
                ${
                  a.enabled
                    ? `<span class="badge badge-ok">Hoạt động</span>`
                    : `<span class="badge badge-danger">Đã khóa</span>`
                }
                ${
                  prof
                    ? `<span class="badge badge-info">Cloud Profile: rev ${escapeHtml(prof.revision ?? 0)} (${escapeHtml(formatBytes(prof.size_bytes))})</span>`
                    : `<span class="badge badge-muted">Chưa đồng bộ</span>`
                }
              </div>
              <div style="margin-top:6px;">
                <span class="badge badge-info">${
                  a.permissions.all_rooms
                    ? "Toàn bộ nhà"
                    : `${(a.permissions.allowed_area_ids || []).length} phòng`
                }</span>
                ${a.permissions.modify_devices ? `<span class="badge badge-info">Sửa thiết bị</span>` : ""}
                ${a.permissions.manage_devices ? `<span class="badge badge-info">Thêm/Xóa thiết bị</span>` : ""}
                ${a.permissions.modify_automations ? `<span class="badge badge-info">Sửa Automation</span>` : ""}
                ${a.has_kiosk_pin ? `<span class="badge badge-ok">Kiosk PIN: Đã đặt</span>` : `<span class="badge badge-muted">Kiosk PIN: Chưa đặt</span>`}
              </div>
            </div>
            <div class="actions-cell">
              ${
                prof
                  ? `<button class="btn btn-secondary" data-action="inspect-cloud-profile" data-id="${escapeHtml(prof.user_key)}" data-app-id="${escapeHtml(prof.app_id || "")}">Cloud Profile</button>`
                  : ""
              }
              <button class="btn btn-secondary" data-edit="${escapeHtml(a.account_id)}">Sửa</button>
              <button class="btn btn-secondary" data-reset="${escapeHtml(a.account_id)}">Đặt lại MK</button>
              <button class="btn btn-danger" data-del="${escapeHtml(a.account_id)}" data-user="${escapeHtml(a.username)}">Xóa</button>
            </div>
          </div>
        `;
                })
                .join("")
        }
      </div>

      ${
        this._editing
          ? `
        <form class="card" id="form-account">
          <h3 style="margin:0 0 12px;">${
            isEdit ? `Chỉnh sửa: ${escapeHtml(ed.username)}` : "Tạo tài khoản Family mới"
          }</h3>
          <div class="grid">
            ${
              !isEdit
                ? `<div><label class="muted">Username</label><input class="input full" type="text" id="acc-username" required placeholder="vd: minh_ng" /></div>`
                : ""
            }
            <div><label class="muted">Tên hiển thị</label><input class="input full" type="text" id="acc-display" required value="${escapeHtml(ed.display_name)}" placeholder="vd: Minh" /></div>
            ${
              !isEdit
                ? `<div><label class="muted">Mật khẩu ban đầu</label><input class="input full" type="password" id="acc-password" required minlength="4" /></div>`
                : ""
            }
            <div>
              <label class="muted">Kiosk PIN (6 số, duy nhất)${ed.has_kiosk_pin ? " — Đã đặt" : ""}</label>
              <input class="input full" type="password" inputmode="numeric" pattern="\\d{6}" maxlength="6" id="acc-kiosk-pin" placeholder="${ed.has_kiosk_pin ? "Để trống để giữ nguyên" : "vd: 123456"}" />
              ${ed.has_kiosk_pin ? `<label class="chk" style="margin-top:4px;"><input type="checkbox" id="acc-clear-kiosk-pin" /> Gỡ Kiosk PIN hiện tại</label>` : ""}
            </div>
          </div>
          <label class="chk" style="margin:10px 0;"><input type="checkbox" id="acc-enabled" ${
            ed.enabled ? "checked" : ""
          } /> Kích hoạt tài khoản</label>
          <hr class="divider" />
          <strong>Phạm vi phòng (manage_rooms)</strong>
          <label class="chk" style="margin:8px 0;"><input type="checkbox" id="perm-all-rooms" ${
            perms.all_rooms ? "checked" : ""
          } /> Toàn bộ nhà</label>
          <div class="grid" id="areas-grid" style="${
            perms.all_rooms ? "opacity:0.45;pointer-events:none;" : ""
          }">
            ${this._areas
              .map(
                (ar) => `
              <label class="chk"><input type="checkbox" class="area-check" value="${escapeHtml(ar.area_id)}" ${
                  (perms.allowed_area_ids || []).includes(ar.area_id) ? "checked" : ""
                } /> ${escapeHtml(ar.name)}</label>
            `
              )
              .join("")}
          </div>
          <strong style="display:block;margin-top:12px;">Quyền chức năng</strong>
          <div class="grid">
            <label class="chk"><input type="checkbox" id="perm-modify-devices" ${
              perms.modify_devices ? "checked" : ""
            } /> Chỉnh sửa thiết bị</label>
            <label class="chk"><input type="checkbox" id="perm-manage-devices" ${
              perms.manage_devices ? "checked" : ""
            } /> Thêm / Gỡ thiết bị</label>
            <label class="chk"><input type="checkbox" id="perm-modify-automations" ${
              perms.modify_automations ? "checked" : ""
            } /> Thêm / Sửa / Xóa Automation</label>
          </div>
          <div class="toolbar" style="margin-top:14px;">
            <button type="submit" class="btn btn-primary">Lưu</button>
            <button type="button" class="btn btn-secondary" id="btn-cancel-edit">Hủy</button>
          </div>
        </form>
      `
          : ""
      }

      ${
        this._resetTarget
          ? `
        <form class="card" id="form-reset-pw">
          <h3 style="margin:0 0 10px;">Đặt lại mật khẩu cho @${escapeHtml(this._resetTarget.username)}</h3>
          <div style="margin:10px 0;"><input class="input full" type="password" id="reset-new-pw" required minlength="4" placeholder="Mật khẩu mới (>= 4 ký tự)" /></div>
          <div class="toolbar">
            <button type="submit" class="btn btn-primary">Cập nhật mật khẩu</button>
            <button type="button" class="btn btn-secondary" id="btn-cancel-reset">Hủy</button>
          </div>
        </form>
      `
          : ""
      }
    `;
  }

  _renderOtpTab() {
    return `
      <div class="card">
        <h3 style="margin:0 0 10px;">Tạo mã OTP 6 chữ số ghép nối thiết bị Family</h3>
        <div class="toolbar">
          <input class="input" type="text" id="otp-note" placeholder="Ghi chú (vd: iPad phòng khách)" style="flex:1;min-width:200px;" />
          <button class="btn btn-primary" id="btn-create-otp">Tạo mã OTP</button>
        </div>
        ${
          this._latestOtp
            ? `
          <div class="otp-box">
            <div class="muted">Mã ghép nối dùng 1 lần (hiệu lực 2 phút):</div>
            <div class="otp-big">${escapeHtml(this._latestOtp.code)}</div>
          </div>
        `
            : ""
        }
      </div>
      <div class="card">
        <h3 style="margin:0 0 10px;">Mã OTP đang chờ sử dụng</h3>
        ${
          this._otps.length === 0
            ? `<div class="muted">Không có mã OTP nào đang hoạt động.</div>`
            : this._otps
                .map(
                  (o) => `
          <div class="row">
            <div>
              <strong>${escapeHtml(o.masked_code)}</strong>
              ${o.note ? `<span class="muted"> • ${escapeHtml(o.note)}</span>` : ""}
              <div class="muted">Hết hạn: ${escapeHtml(formatTimestamp(o.expires_at * 1000))}</div>
            </div>
            <button class="btn btn-danger" data-revoke-otp="${escapeHtml(o.otp_id)}">Hủy OTP</button>
          </div>
        `
                )
                .join("")
        }
      </div>

      ${this._renderKioskConfigCard()}
    `;
  }

  _renderKioskConfigCard() {
    const kc = this._kioskConfig || {
      standby_mode: "view_only_house",
      standby_area_ids: [],
      default_plan_id: "main",
      idle_timeout_seconds: 90,
      has_admin_pin: false,
      neonplan3d_available: false,
    };
    const isStandbyRooms = kc.standby_mode === "standby_rooms";
    return `
      <form class="card" id="form-kiosk-config">
        <div class="toolbar" style="justify-content:space-between;">
          <h3 style="margin:0;">Cấu hình 3D Kiosk (Tablet)</h3>
          <span class="badge ${kc.neonplan3d_available ? "badge-ok" : "badge-muted"}">
            ${kc.neonplan3d_available ? "NeonPlan 3D: Đã kết nối" : "NeonPlan 3D: Chưa cài"}
          </span>
        </div>
        <div class="grid" style="margin-top:10px;">
          <div>
            <label class="muted">Chế độ chờ (Standby)</label>
            <select class="input full" id="kiosk-standby-mode">
              <option value="view_only_house" ${kc.standby_mode === "view_only_house" ? "selected" : ""}>Toàn nhà chỉ xem (mặc định)</option>
              <option value="standby_rooms" ${kc.standby_mode === "standby_rooms" ? "selected" : ""}>Chỉ hiển thị phòng chung</option>
              <option value="locked" ${kc.standby_mode === "locked" ? "selected" : ""}>Khóa màn hình (yêu cầu PIN)</option>
            </select>
          </div>
          <div>
            <label class="muted">Tự khóa về Standby (giây)</label>
            <input class="input full" type="number" min="15" max="3600" id="kiosk-idle-timeout" value="${escapeHtml(kc.idle_timeout_seconds ?? 90)}" />
          </div>
          <div>
            <label class="muted">Mã bản đồ (plan_id)</label>
            <input class="input full" type="text" id="kiosk-default-plan" value="${escapeHtml(kc.default_plan_id || "main")}" placeholder="main" />
          </div>
          <div>
            <label class="muted">Admin Kiosk PIN (6 số)${kc.has_admin_pin ? " — Đã đặt" : ""}</label>
            <input class="input full" type="password" inputmode="numeric" pattern="\\d{6}" maxlength="6" id="kiosk-admin-pin" placeholder="${kc.has_admin_pin ? "Để trống để giữ nguyên" : "vd: 999999"}" />
            ${kc.has_admin_pin ? `<label class="chk" style="margin-top:4px;"><input type="checkbox" id="kiosk-clear-admin-pin" /> Gỡ Admin PIN</label>` : ""}
          </div>
        </div>
        <div id="kiosk-standby-areas" style="margin-top:10px;${isStandbyRooms ? "" : "opacity:0.45;pointer-events:none;"}">
          <strong style="display:block;margin-bottom:6px;">Phòng chung khi Standby</strong>
          <div class="grid">
            ${this._areas
              .map(
                (ar) => `
              <label class="chk"><input type="checkbox" class="kiosk-area-check" value="${escapeHtml(ar.area_id)}" ${
                  (kc.standby_area_ids || []).includes(ar.area_id) ? "checked" : ""
                } /> ${escapeHtml(ar.name)}</label>
            `
              )
              .join("")}
          </div>
        </div>
        <div class="toolbar" style="margin-top:14px;">
          <button type="submit" class="btn btn-primary">Lưu cấu hình Kiosk</button>
        </div>
      </form>
    `;
  }

  _renderSessionsTab() {
    return `
      <div class="card">
        <h3 style="margin:0 0 10px;">Phiên Family đang đăng nhập</h3>
        ${
          this._sessions.length === 0
            ? `<div class="muted">Chưa có phiên nào.</div>`
            : this._sessions
                .map(
                  (s) => `
          <div class="row">
            <div>
              <div><strong>${escapeHtml(s.display_name || s.username)}</strong> (@${escapeHtml(s.username)}) • ${escapeHtml(s.device_name)}</div>
              <div class="muted">App ${escapeHtml(s.app_version || "-")} • Hoạt động gần nhất: ${escapeHtml(formatTimestamp(s.last_seen_at))}</div>
            </div>
            <button class="btn btn-danger" data-revoke-sess="${escapeHtml(s.session_id)}">Thu hồi phiên</button>
          </div>
        `
                )
                .join("")
        }
      </div>
    `;
  }

  _renderOverview() {
    const caps = this._info?.capabilities || {};
    const totalProfileBytes = this._cloudProfiles.reduce(
      (sum, p) => sum + (Number(p.size_bytes) || 0),
      0
    );
    const homeRev = Number(this._homeConfig?.revision || 0);
    const homeBytes = Number(this._homeConfig?.size_bytes || 0);
    const irCount = this._remotes.filter((r) => r.signal_type === "ir").length;
    const rfCount = this._remotes.filter((r) => r.signal_type === "rf").length;
    const irAvailable = Boolean(this._irDb?.available);
    const pushConfigured = Boolean(this._pushConfig?.configured);
    const activePushDevices = this._pushDevices.filter((d) => d.enabled).length;

    const capRows = Object.entries(caps)
      .map(([name, meta]) => {
        const enabled = Boolean(meta?.enabled);
        return `
          <tr>
            <td><code>${escapeHtml(name)}</code></td>
            <td>
              <span class="badge ${enabled ? "badge-ok" : "badge-muted"}">
                ${enabled ? "Enabled" : "Disabled"}
              </span>
            </td>
            <td>v${escapeHtml(meta?.schema_version ?? "—")}</td>
            <td class="muted">${escapeHtml(JSON.stringify(meta))}</td>
          </tr>
        `;
      })
      .join("");

    return `
      <div class="stats-grid">
        <div class="stat-card clickable" data-action="goto-tab" data-tab="accounts" title="Mở tab Tài khoản">
          <div class="stat-label">Family Accounts</div>
          <div class="stat-value">${this._accounts.length}</div>
          <div class="stat-sub">${this._sessions.length} active sessions • ${this._otps.length} OTPs</div>
        </div>
        <div class="stat-card clickable" data-action="goto-tab" data-tab="cloud_sync" title="Mở tab Cloud Sync">
          <div class="stat-label">Cloud Sync</div>
          <div class="stat-value">${this._cloudProfiles.length}</div>
          <div class="stat-sub">${this._cloudProfiles.length} profiles (${formatBytes(totalProfileBytes)}) • Home rev ${homeRev} (${formatBytes(homeBytes)})</div>
        </div>
        <div class="stat-card clickable" data-action="goto-tab" data-tab="remotes" title="Mở tab Remotes">
          <div class="stat-label">Virtual Remotes</div>
          <div class="stat-value">${this._remotes.length}</div>
          <div class="stat-sub">${irCount} IR • ${rfCount} RF</div>
        </div>
        <div class="stat-card clickable" data-action="goto-tab" data-tab="ir_db" title="Mở tab IR Database">
          <div class="stat-label">IR Database</div>
          <div class="stat-value">${irAvailable ? escapeHtml(this._irDb.brand_count ?? 0) : "Offline"}</div>
          <div class="stat-sub">${
            irAvailable
              ? `${escapeHtml(this._irDb.profile_count ?? 0)} profiles • ${(this._irDb.rf_models || []).length} RF models`
              : "No catalog in /config/hina_companion/ir_db"
          }</div>
        </div>
        <div class="stat-card clickable" data-action="goto-tab" data-tab="push" title="Mở tab Thông báo đẩy">
          <div class="stat-label">Thông báo đẩy (Push)</div>
          <div class="stat-value">${pushConfigured ? this._pushDevices.length : "Chưa bật"}</div>
          <div class="stat-sub">${
            pushConfigured
              ? `${activePushDevices}/${this._pushDevices.length} thiết bị đang bật • ${escapeHtml(this._pushConfig?.project_id || "FCM")}`
              : "Chưa cấu hình FCM Service Account"
          }</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">Integration</div>
          <div class="stat-value">v${escapeHtml(this._info?.version || "—")}</div>
          <div class="stat-sub">API v${escapeHtml(this._info?.api_version || "—")}</div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h3>Instance Identity</h3>
            <p class="muted">Home Assistant signature used by Hina Companion apps for cloud pairing</p>
          </div>
          ${
            this._info?.home_signature
              ? `<button class="btn btn-secondary" data-action="copy-signature">Copy Signature</button>`
              : ""
          }
        </div>
        <div class="kv-grid">
          <div><span class="muted">Home Name:</span> <strong>${escapeHtml(this._info?.home_name || "—")}</strong></div>
          <div><span class="muted">Signature:</span> <code class="break">${escapeHtml(this._info?.home_signature || "—")}</code></div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h3>Capabilities</h3>
            <p class="muted">Advertised modules returned by <code>${escapeHtml(this._domain)}/info</code></p>
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Module</th>
                <th>Status</th>
                <th>Schema</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              ${capRows || `<tr><td colspan="4" class="muted center">No capability data</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  _renderCloudSync() {
    const profileRows = this._cloudProfiles
      .map((p) => {
        const isFamily = p.user_type === "family";
        return `
        <tr>
          <td>
            <strong>${escapeHtml(p.display_name || p.user_key)}</strong>
            ${p.username ? `<span class="muted">(@${escapeHtml(p.username)})</span>` : ""}
            <span class="badge ${isFamily ? "badge-info" : "badge-ok"}">${isFamily ? "Family" : "Admin"}</span>
            ${p.app_id ? `<span class="badge badge-muted">app: ${escapeHtml(p.app_id)}</span>` : ""}
            <br/><code class="muted">${escapeHtml(p.user_key)}</code>
          </td>
          <td>${escapeHtml(p.device_name || "—")}</td>
          <td>${escapeHtml(p.app_version || "—")}</td>
          <td>v${escapeHtml(p.revision ?? 0)}</td>
          <td>${formatBytes(p.size_bytes)}</td>
          <td>${escapeHtml(formatTimestamp(p.updated_at))}</td>
          <td class="actions-cell">
            <button class="btn btn-secondary" data-action="inspect-cloud-profile" data-id="${escapeHtml(p.user_key)}" data-app-id="${escapeHtml(p.app_id || "")}">Inspect</button>
            <button class="btn btn-secondary" data-action="download-cloud-profile" data-id="${escapeHtml(p.user_key)}" data-app-id="${escapeHtml(p.app_id || "")}">Download</button>
            <button class="btn btn-danger" data-action="delete-cloud-profile" data-id="${escapeHtml(p.user_key)}" data-app-id="${escapeHtml(p.app_id || "")}" data-name="${escapeHtml(p.display_name || p.username || p.user_key)}">Delete</button>
          </td>
        </tr>
      `;
      })
      .join("");

    const hc = this._homeConfig || {};
    const hcExists = Boolean(hc.exists);
    const thresholdsCount = Number(hc.alert_thresholds_count ?? 0);
    const anyHomeSynced = hcExists || thresholdsCount > 0;

    return `
      <div class="card">
        <div class="card-header">
          <div>
            <h3>User Cloud Profiles</h3>
            <p class="muted">Tầng 1: giao diện, cảm biến tổng quan &amp; bật/tắt thông báo theo từng tài khoản (<code>.storage/${escapeHtml(this._domain)}.user_profile.*</code>)</p>
          </div>
          <span class="badge badge-info">${this._cloudProfiles.length} user(s)</span>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>User</th>
                <th>Device</th>
                <th>App Version</th>
                <th>Revision</th>
                <th>Size</th>
                <th>Updated</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              ${
                profileRows ||
                `<tr><td colspan="7" class="muted center">Chưa có User Cloud Profile nào được đồng bộ.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h3>Home-Shared Config</h3>
            <p class="muted">Tầng 2: phân loại/tuỳ biến thiết bị, cấu hình công tắc cảnh &amp; ngưỡng cảnh báo chia sẻ toàn nhà (<code>.storage/${escapeHtml(this._domain)}.home_config</code> &amp; <code>.storage/${escapeHtml(this._domain)}.device_thresholds</code>)</p>
          </div>
          <div class="actions-cell">
            <button class="btn btn-secondary" data-action="inspect-home-config">Inspect</button>
            <button class="btn btn-secondary" data-action="download-home-config">Download</button>
            ${
              hcExists
                ? `<button class="btn btn-danger" data-action="reset-home-config">Reset</button>`
                : ""
            }
          </div>
        </div>
        <div class="kv-grid">
          <div><span class="muted">Trạng thái:</span> <span class="badge ${anyHomeSynced ? "badge-ok" : "badge-muted"}">${anyHomeSynced ? "Đã đồng bộ" : "Trống"}</span></div>
          <div><span class="muted">Revision:</span> <strong>v${escapeHtml(hc.revision ?? 0)}</strong></div>
          <div><span class="muted">Size:</span> <strong>${formatBytes(hc.size_bytes ?? 0)}</strong></div>
          <div><span class="muted">Updated:</span> <strong>${escapeHtml(formatTimestamp(hc.updated_at))}</strong></div>
          <div><span class="muted">Tuỳ biến thiết bị:</span> <strong>${escapeHtml(hc.device_customizations_count ?? 0)} mục</strong></div>
          <div><span class="muted">Ngưỡng cảnh báo:</span> <strong>${escapeHtml(thresholdsCount)} mục</strong></div>
          <div><span class="muted">Công tắc cảnh:</span> <strong>${escapeHtml(hc.scene_buttons_count ?? 0)} mục</strong></div>
        </div>
        <p class="muted" style="margin-top:8px;">Lưu ý: Tác vụ gán nút cho công tắc cảnh được lưu trực tiếp thành HA Automation (nhãn <code>*_scene_button</code>); mục <code>scene_buttons</code> lưu layout nút &amp; nhãn nút tuỳ chỉnh.</p>
      </div>
    `;
  }

  _renderRemotes() {
    const q = this._remoteSearch.trim().toLowerCase();
    const filtered = this._remotes.filter((r) => {
      if (this._remoteSignalFilter !== "all" && r.signal_type !== this._remoteSignalFilter) {
        return false;
      }
      if (!q) return true;
      return (
        String(r.name || "").toLowerCase().includes(q) ||
        String(r.remote_id || "").toLowerCase().includes(q) ||
        String(r.category || "").toLowerCase().includes(q) ||
        String(r.blaster_remote_entity_id || "").toLowerCase().includes(q)
      );
    });

    const rows = filtered
      .map(
        (r) => `
        <tr>
          <td>
            <strong>${escapeHtml(r.name)}</strong><br/>
            <code class="muted">${escapeHtml(r.remote_id)}</code>
          </td>
          <td><span class="badge ${r.signal_type === "rf" ? "badge-warn" : "badge-info"}">${escapeHtml(String(r.signal_type || "").toUpperCase())}</span></td>
          <td>${escapeHtml(r.category || "—")}</td>
          <td><code>${escapeHtml(r.blaster_remote_entity_id || "—")}</code></td>
          <td>${
            Array.isArray(r.entity_ids) && r.entity_ids.length
              ? r.entity_ids.map((e) => `<div><code>${escapeHtml(e)}</code></div>`).join("")
              : `<span class="muted">—</span>`
          }</td>
          <td>${escapeHtml(formatTimestamp(r.created_at))}</td>
          <td class="actions-cell">
            <button class="btn btn-secondary" data-action="inspect-remote" data-id="${escapeHtml(r.remote_id)}">Inspect</button>
            <button class="btn btn-danger" data-action="delete-remote" data-id="${escapeHtml(r.remote_id)}" data-name="${escapeHtml(r.name)}">Delete</button>
          </td>
        </tr>
      `
      )
      .join("");

    return `
      <div class="card">
        <div class="card-header">
          <div>
            <h3>Virtual IR / RF Remotes</h3>
            <p class="muted">Persistent remotes stored in <code>.storage/${escapeHtml(this._domain)}.remotes</code></p>
          </div>
          <div class="toolbar">
            <input
              type="search"
              class="input"
              id="remote-search"
              placeholder="Search name, ID, category..."
              value="${escapeHtml(this._remoteSearch)}"
            />
            <select class="input" id="remote-signal-filter">
              <option value="all" ${this._remoteSignalFilter === "all" ? "selected" : ""}>All signals</option>
              <option value="ir" ${this._remoteSignalFilter === "ir" ? "selected" : ""}>IR only</option>
              <option value="rf" ${this._remoteSignalFilter === "rf" ? "selected" : ""}>RF only</option>
            </select>
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Remote</th>
                <th>Signal</th>
                <th>Category</th>
                <th>Blaster Entity</th>
                <th>HA Entities</th>
                <th>Created</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              ${
                rows ||
                `<tr><td colspan="7" class="muted center">No matching virtual remotes.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  _renderIrDb() {
    if (!this._irDb?.available) {
      return `
        <div class="card">
          <h3>IR Database Unavailable</h3>
          <p class="muted">
            No IR catalog was found under <code>/config/hina_companion/ir_db/index.json</code>.
            Upload your IR database bundle to that directory on the Home Assistant host to enable local IR brand distribution.
          </p>
        </div>
      `;
    }

    const q = this._irSearch.trim().toLowerCase();
    const brands = Array.isArray(this._irDb.brands) ? this._irDb.brands : [];
    const rfModels = Array.isArray(this._irDb.rf_models) ? this._irDb.rf_models : [];

    const filteredBrands = brands.filter((b) => {
      if (!q) return true;
      return (
        String(b.brand_id || "").toLowerCase().includes(q) ||
        String(b.name || "").toLowerCase().includes(q) ||
        (Array.isArray(b.categories) && b.categories.some((c) => String(c).toLowerCase().includes(q)))
      );
    });

    const filteredRf = rfModels.filter((m) => {
      if (!q) return true;
      return (
        String(m.integration || "").toLowerCase().includes(q) ||
        String(m.manufacturer || "").toLowerCase().includes(q) ||
        String(m.model_id || "").toLowerCase().includes(q) ||
        String(m.model || "").toLowerCase().includes(q)
      );
    });

    const tableBody =
      this._irSubTab === "brands"
        ? filteredBrands
            .slice(0, 200)
            .map(
              (b) => `
              <tr>
                <td><strong>${escapeHtml(b.name || b.brand_id)}</strong><br/><code class="muted">${escapeHtml(b.brand_id)}</code></td>
                <td>${escapeHtml((b.categories || []).join(", ") || "—")}</td>
                <td>${escapeHtml(b.profile_count ?? 0)}</td>
                <td>${formatBytes(b.size_bytes)}</td>
                <td><span class="badge ${b.gzipped ? "badge-info" : "badge-muted"}">${b.gzipped ? "gzip" : "json"}</span></td>
                <td class="actions-cell">
                  <button class="btn btn-secondary" data-action="inspect-brand" data-id="${escapeHtml(b.brand_id)}" data-name="${escapeHtml(b.name || b.brand_id)}">Inspect</button>
                </td>
              </tr>
            `
            )
            .join("")
        : filteredRf
            .slice(0, 200)
            .map(
              (m) => `
              <tr>
                <td>${escapeHtml(m.integration || "—")}</td>
                <td>${escapeHtml(m.manufacturer || "—")}</td>
                <td><code>${escapeHtml(m.model_id || "—")}</code></td>
                <td>${escapeHtml(m.model || "—")}</td>
              </tr>
            `
            )
            .join("");

    return `
      <div class="card">
        <div class="card-header">
          <div>
            <h3>IR &amp; RF Catalog</h3>
            <p class="muted">
              Generated: ${escapeHtml(formatTimestamp(this._irDb.generated_at_utc))} •
              ${escapeHtml(this._irDb.brand_count ?? brands.length)} brands •
              ${escapeHtml(this._irDb.profile_count ?? 0)} profiles
            </p>
          </div>
          <div class="toolbar">
            <button class="btn ${this._irSubTab === "brands" ? "btn-primary" : "btn-secondary"}" data-action="ir-subtab" data-subtab="brands">Brands (${brands.length})</button>
            <button class="btn ${this._irSubTab === "rf" ? "btn-primary" : "btn-secondary"}" data-action="ir-subtab" data-subtab="rf">RF Models (${rfModels.length})</button>
            <input
              type="search"
              class="input"
              id="ir-search"
              placeholder="Filter catalog..."
              value="${escapeHtml(this._irSearch)}"
            />
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              ${
                this._irSubTab === "brands"
                  ? `<tr><th>Brand</th><th>Categories</th><th>Profiles</th><th>Size</th><th>Format</th><th>Actions</th></tr>`
                  : `<tr><th>Integration</th><th>Manufacturer</th><th>Model ID</th><th>Model</th></tr>`
              }
            </thead>
            <tbody>
              ${
                tableBody ||
                `<tr><td colspan="${this._irSubTab === "brands" ? 6 : 4}" class="muted center">No matching entries.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  async _savePushConfig() {
    if (!this._hass || this._pushBusy) return;
    const raw = (this._pushJsonDraft || "").trim();
    if (!raw) {
      this._showToast("Vui lòng dán hoặc chọn file Service Account JSON.", true);
      return;
    }
    this._pushBusy = true;
    this._render();
    try {
      const res = await this._callWs({
        type: this._wsType("push/admin/config_set"),
        service_account_json: raw,
      });
      this._pushConfig = res || null;
      this._pushJsonDraft = "";
      this._showToast("Đã lưu & xác thực kết nối FCM thành công.");
      await this._refreshAll();
    } catch (err) {
      this._showToast(`Lưu FCM thất bại: ${err?.message || err}`, true);
    } finally {
      this._pushBusy = false;
      this._render();
    }
  }

  async _clearPushConfig() {
    if (!this._hass || this._pushBusy) return;
    if (!window.confirm("Xóa cấu hình Firebase Service Account khỏi Home Assistant?")) return;
    this._pushBusy = true;
    this._render();
    try {
      await this._callWs({ type: this._wsType("push/admin/config_clear") });
      this._pushConfig = { configured: false };
      this._showToast("Đã xóa cấu hình FCM.");
      await this._refreshAll();
    } catch (err) {
      this._showToast(`Xóa cấu hình thất bại: ${err?.message || err}`, true);
    } finally {
      this._pushBusy = false;
      this._render();
    }
  }

  async _sendTestPush(deviceId) {
    if (!this._hass) return;
    try {
      const res = await this._callWs({
        type: this._wsType("push/test"),
        device_id: deviceId,
      });
      if (res?.sent) {
        this._showToast(`Đã gửi thông báo thử tới ${deviceId}.`);
      } else {
        this._showToast(`Gửi thử thất bại: ${res?.error_message || res?.error_code || "Unknown error"}`, true);
      }
      await this._refreshAll();
    } catch (err) {
      this._showToast(`Gửi thử thất bại: ${err?.message || err}`, true);
    }
  }

  async _deletePushDevice(deviceId, name) {
    if (!this._hass) return;
    if (!window.confirm(`Xóa thiết bị push "${name || deviceId}"?`)) return;
    try {
      await this._callWs({
        type: this._wsType("push/admin/device_delete"),
        device_id: deviceId,
      });
      this._showToast(`Đã xóa thiết bị "${name || deviceId}".`);
      await this._refreshAll();
    } catch (err) {
      this._showToast(`Xóa thất bại: ${err?.message || err}`, true);
    }
  }

  async _sendTestPushAlert(errorCode, alertGroup = null) {
    const code = errorCode || this._pushTestErrorCode;
    if (!this._hass || !code || this._pushTestingType) return;
    this._pushTestingType = code;
    this._render();
    let sentOk = false;
    try {
      const payload = {
        type: this._wsType("push/test"),
        error_code: code,
      };
      if (alertGroup) {
        payload.alert_group = alertGroup;
      }
      const res = await this._callWs(payload);
      if (res?.sent) {
        sentOk = true;
        this._showToast(
          `Đã gửi thông báo thử nghiệm (${code}) tới ${res.sent_count ?? 1}/${res.target_count ?? 1} thiết bị đang đăng ký.`
        );
      } else {
        this._showToast(
          `Gửi thử ${code} thất bại: ${res?.error_message || res?.error_code || "Unknown error"}`,
          true
        );
      }
    } catch (err) {
      this._showToast(`Gửi thử ${code} thất bại: ${err?.message || err}`, true);
    } finally {
      this._pushTestingType = null;
      if (sentOk) {
        await this._refreshAll();
      } else {
        this._render();
      }
    }
  }

  async _savePushPolicy() {
    if (!this._hass || this._pushBusy || !this._pushPolicy) return;
    this._pushBusy = true;
    this._render();
    try {
      const res = await this._callWs({
        type: this._wsType("push/admin/policy_set"),
        group_scopes: this._pushPolicy.group_scopes || {},
        home_mandatory_groups: this._pushPolicy.home_mandatory_groups || {},
        offline_delay_minutes: Number(this._pushPolicy.offline_delay_minutes || 15),
      });
      this._pushPolicy = res || this._pushPolicy;
      this._showToast("Đã lưu chính sách 5 nhóm Push toàn nhà.");
    } catch (err) {
      this._showToast(`Lưu chính sách thất bại: ${err?.message || err}`, true);
    } finally {
      this._pushBusy = false;
      this._render();
    }
  }

  _renderPushTab() {
    const cfg = this._pushConfig || {};
    const configured = Boolean(cfg.configured);
    const policy = this._pushPolicy || {
      group_scopes: {
        safety: "all_users",
        security: "room_scoped",
        environment: "room_scoped",
        maintenance: "room_scoped",
        system: "room_scoped",
        assistant: "all_users",
      },
      home_mandatory_groups: { safety: true },
      offline_delay_minutes: 15,
    };
    const scopes = policy.group_scopes || {};
    const mandatoryGroups = policy.home_mandatory_groups || {};
    const offlineDelayMinutes = Number(policy.offline_delay_minutes || 15);

    const groupDefs = [
      {
        key: "safety",
        label: "An toàn",
        desc: "Cảnh báo khẩn cấp về sự cố nguy hiểm trong nhà",
        mandatory: true,
        codes: [
          ["siren", "Còi báo động (Siren)"],
          ["smoke", "Báo khói / Cháy"],
          ["gas", "Báo rò rỉ gas"],
          ["co", "Báo khí CO độc hại"],
          ["water_leak", "Rò rỉ / Tràn nước"],
          ["overload", "Ổ cắm quá tải / quá dòng"],
          ["water_heater_fault", "Lỗi bình nước nóng lạnh"],
          ["valve_fault", "Lỗi / Kẹt van nước & gas"],
          ["water_level_overflow", "Tràn bồn / Ngập hố ga"],
        ],
      },
      {
        key: "security",
        label: "An ninh",
        desc: "Theo dõi đột nhập, bảo vệ ra vào và vị trí tài sản",
        mandatory: false,
        codes: [
          ["door", "Cửa / Khóa mở lâu"],
          ["tamper", "Cạy cửa / Tháo thiết bị"],
          ["vibration", "Rung chấn / Vỡ kính"],
          ["human_detected", "Phát hiện người (Camera AI / mmWave)"],
          ["tracker_zone", "Định vị đến / rời khu vực"],
          ["doorbell_ring", "Khách bấm chuông cửa"],
        ],
      },
      {
        key: "environment",
        label: "Môi trường",
        desc: "Giám sát nhiệt độ, độ ẩm và chất lượng không gian sống",
        mandatory: false,
        codes: [
          ["temp", "Nhiệt độ vượt ngưỡng"],
          ["humidity", "Độ ẩm bất thường"],
          ["air_quality", "Chất lượng không khí (PM2.5)"],
          ["water_level_low", "Mực nước thấp / Cạn bồn"],
          ["soil_moisture_low", "Đất khô / Cần tưới"],
          ["soil_moisture_high", "Đất quá ẩm / Nguy cơ úng"],
        ],
      },
      {
        key: "maintenance",
        label: "Bảo trì",
        desc: "Nhắc nhở thay lõi lọc, nạp/xả nước và vệ sinh phụ kiện định kỳ",
        mandatory: false,
        codes: [
          ["air_filter", "Nhắc thay lõi lọc không khí"],
          ["water_full", "Đổ nước máy hút ẩm"],
          ["water_empty", "Châm nước máy tạo ẩm"],
          ["vacuum_consumable", "Robot hút bụi: Vệ sinh / thay chổi & phụ kiện"],
          ["vacuum_dock_maintenance", "Robot hút bụi: Bảo trì trạm dock (nước / túi rác)"],
        ],
      },
      {
        key: "system",
        label: "Hệ thống",
        desc: "Theo dõi trạng thái hoạt động, kết nối và cập nhật",
        mandatory: false,
        codes: [
          ["firmware_update", "Cập nhật firmware thiết bị"],
          ["control_failed", "Điều khiển & Kịch bản thất bại"],
          ["device_offline", "Thiết bị mất kết nối"],
          ["battery_low", "Pin yếu thiết bị (<= 15%)"],
          ["vacuum_error", "Lỗi robot hút bụi"],
          ["printer_3d_finished", "Máy in 3D: In hoàn tất"],
          ["printer_3d_error", "Máy in 3D: Lỗi HMS / Hết nhựa"],
          ["printer_3d_ams_humidity", "Máy in 3D: Độ ẩm hộp nhựa AMS cao"],
        ],
      },
      {
        key: "assistant",
        label: "Trợ lý Sora",
        desc: "Nhắc nhở thời tiết ngoài trời hằng ngày lúc 07:00 (im lặng trên Notification Centre)",
        mandatory: false,
        codes: [
          ["weather_advisory", "Nhắc thời tiết ngoài trời (07:00)"],
        ],
      },
    ];

    const selectedGroupDef =
      groupDefs.find((g) => g.key === this._pushTestGroup) || groupDefs[0];
    if (!selectedGroupDef.codes.some(([c]) => c === this._pushTestErrorCode)) {
      this._pushTestErrorCode = selectedGroupDef.codes[0][0];
    }

    const policyRows = groupDefs
      .map((grp) => {
        const curScope = scopes[grp.key] || (grp.mandatory ? "all_users" : "room_scoped");
        const mandatoryChecked = mandatoryGroups[grp.key] !== false;
        const offlineRow =
          grp.key === "system"
            ? `<div style="margin-top:8px;padding-top:8px;border-top:1px dashed var(--divider-color,rgba(0,0,0,0.12));display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <span class="muted" style="font-size:12px;">Độ trễ mất kết nối (An toàn, Hub &amp; Camera):</span>
                <select class="input" data-action="push-policy-offline-delay" ${this._pushBusy ? "disabled" : ""}>
                  ${[5, 15, 30, 60]
                    .map(
                      (m) =>
                        `<option value="${m}" ${offlineDelayMinutes === m ? "selected" : ""}>${m} phút</option>`
                    )
                    .join("")}
                </select>
              </div>`
            : "";
        return `
          <tr>
            <td>
              <strong>${escapeHtml(grp.label)}</strong>
              <span class="muted"><code>${escapeHtml(grp.key)}</code> • ${grp.codes.length} mã lỗi</span>
              <div class="muted" style="font-size:12px;margin-top:2px;">${escapeHtml(grp.desc)}</div>
            </td>
            <td>
              <select class="input" data-action="push-policy-scope" data-key="${escapeHtml(grp.key)}" ${this._pushBusy ? "disabled" : ""}>
                <option value="all_users" ${curScope === "all_users" ? "selected" : ""}>Toàn nhà (Tất cả user)</option>
                <option value="room_scoped" ${curScope === "room_scoped" ? "selected" : ""}>Theo quyền phòng</option>
              </select>
            </td>
            <td>
              ${grp.mandatory
                ? `<label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;"><input type="checkbox" data-action="push-policy-mandatory" data-key="${escapeHtml(grp.key)}" ${mandatoryChecked ? "checked" : ""} ${this._pushBusy ? "disabled" : ""} /> <span>Bắt buộc toàn nhà</span></label>`
                : `<span class="muted">Theo công tắc từng máy</span>`}
              ${offlineRow}
            </td>
          </tr>
        `;
      })
      .join("");

    const testDisabled =
      !configured ||
      this._pushDevices.length === 0 ||
      this._pushBusy ||
      Boolean(this._pushTestingType);

    const devRows = this._pushDevices
      .map((d) => {
        const grpCount = Array.isArray(d.alert_groups)
          ? d.alert_groups.length
          : 5;
        return `
        <tr>
          <td>
            <strong>${escapeHtml(d.device_name || d.device_id)}</strong>
            <div class="muted"><code>${escapeHtml(d.device_id)}</code> • v${escapeHtml(d.app_version || "—")}</div>
          </td>
          <td>
            <span class="badge ${d.enabled ? "badge-ok" : "badge-muted"}">${d.enabled ? "Bật" : "Tắt"}</span>
            ${(d.family_account_id || d.sora_account_id) ? `<div class="muted">Family: ${escapeHtml(d.all_rooms ? "Toàn nhà" : `${(d.allowed_area_ids || []).length} phòng`)}</div>` : `<div class="muted">HA User</div>`}
          </td>
          <td>${escapeHtml(grpCount)}/5 nhóm • ${escapeHtml(d.cooldown_seconds)}s</td>
          <td class="muted">
            <div>Token: <code>${escapeHtml(d.fcm_token_masked || "***")}</code></div>
            <div>Lần cuối: ${escapeHtml(formatTimestamp(d.last_push_at))}</div>
            ${d.last_error ? `<div style="color:#dc2626">${escapeHtml(d.last_error)}</div>` : ""}
          </td>
          <td>
            <div class="actions-cell">
              <button class="btn btn-secondary" data-action="push-test-device" data-id="${escapeHtml(d.device_id)}" ${!configured ? "disabled" : ""}>Gửi thử</button>
              <button class="btn btn-danger" data-action="push-delete-device" data-id="${escapeHtml(d.device_id)}" data-name="${escapeHtml(d.device_name || d.device_id)}">Xóa</button>
            </div>
          </td>
        </tr>
      `;
      })
      .join("");

    return `
      <div class="card">
        <div class="card-header">
          <div>
            <h3>Cấu hình Firebase Cloud Messaging (HTTP v1)</h3>
            <p class="muted">Nạp file Firebase Admin SDK Service Account JSON để gửi thông báo đẩy trực tiếp từ Home Assistant</p>
          </div>
          <span class="badge ${configured ? "badge-ok" : "badge-warn"}">
            ${configured ? "Đã sẵn sàng" : "Chưa cấu hình"}
          </span>
        </div>
        ${configured ? `
          <div class="kv-grid" style="margin-bottom:14px;">
            <div><span class="muted">Project ID:</span> <strong>${escapeHtml(cfg.project_id)}</strong></div>
            <div><span class="muted">Client Email:</span> <code>${escapeHtml(cfg.client_email)}</code></div>
            <div><span class="muted">Xác thực lúc:</span> ${escapeHtml(formatTimestamp(cfg.last_verified_at || cfg.updated_at))}</div>
          </div>
        ` : ""}
        <div style="display:flex;flex-direction:column;gap:10px;">
          <div class="toolbar">
            <label class="btn btn-secondary" style="display:inline-flex;align-items:center;gap:6px;">
              Chọn file .json từ máy tính
              <input type="file" id="push-sa-file" accept=".json,application/json" style="display:none;" />
            </label>
          </div>
          <textarea
            id="push-sa-json"
            class="input full"
            rows="6"
            style="font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;"
            placeholder='{"type":"service_account","project_id":"...","private_key":"...","client_email":"..."}'
          >${escapeHtml(this._pushJsonDraft)}</textarea>
          <div class="toolbar">
            <button class="btn btn-primary" data-action="push-save-config" ${this._pushBusy ? "disabled" : ""}>
              ${this._pushBusy ? "Đang kiểm tra…" : "Lưu &amp; Kiểm tra kết nối FCM"}
            </button>
            ${configured ? `<button class="btn btn-danger" data-action="push-clear-config" ${this._pushBusy ? "disabled" : ""}>Xóa cấu hình</button>` : ""}
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h3>Chính sách 5 Nhóm Push (Toàn nhà)</h3>
            <p class="muted">Quy định phạm vi gửi theo từng nhóm chức năng, bật/tắt bắt buộc nhóm An toàn và độ trễ xác nhận thiết bị ngoại tuyến.</p>
          </div>
          <button class="btn btn-primary" data-action="push-save-policy" ${this._pushBusy ? "disabled" : ""}>Lưu chính sách</button>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Nhóm thông báo</th>
                <th>Phạm vi gửi</th>
                <th>Chế độ / Cấu hình</th>
              </tr>
            </thead>
            <tbody>${policyRows}</tbody>
          </table>
        </div>
        <div style="margin-top:14px;padding:12px;border-radius:10px;background:var(--secondary-background-color,rgba(0,0,0,0.03));display:flex;flex-wrap:wrap;align-items:center;gap:10px;">
          <strong style="font-size:13px;">Gửi thông báo thử nghiệm:</strong>
          <select class="input" id="push-test-group" ${this._pushBusy ? "disabled" : ""}>
            ${groupDefs.map((g) => `<option value="${escapeHtml(g.key)}" ${selectedGroupDef.key === g.key ? "selected" : ""}>${escapeHtml(g.label)}</option>`).join("")}
          </select>
          <select class="input" id="push-test-error-code" ${this._pushBusy ? "disabled" : ""}>
            ${selectedGroupDef.codes.map(([code, title]) => `<option value="${escapeHtml(code)}" ${this._pushTestErrorCode === code ? "selected" : ""}>${escapeHtml(title)} (${escapeHtml(code)})</option>`).join("")}
          </select>
          <button
            class="btn btn-secondary"
            data-action="push-test-alert"
            ${testDisabled ? "disabled" : ""}
          >${this._pushTestingType ? "Đang gửi…" : `Gửi thử tới ${this._pushDevices.length} thiết bị`}</button>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h3>Thiết bị đã đăng ký (${this._pushDevices.length})</h3>
            <p class="muted">Quản lý các thiết bị di động đang nhận thông báo đẩy từ máy chủ này</p>
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Thiết bị</th>
                <th>Trạng thái &amp; Quyền</th>
                <th>Loại / Cooldown</th>
                <th>FCM &amp; Hoạt động</th>
                <th>Thao tác</th>
              </tr>
            </thead>
            <tbody>
              ${devRows || `<tr><td colspan="5" class="muted center">Chưa có thiết bị nào đăng ký Push Notification.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  _renderModal() {
    if (!this._modal) return "";
    return `
      <div class="modal-backdrop" data-action="close-modal">
        <div class="modal" onclick="event.stopPropagation()">
          <div class="modal-header">
            <div>
              <h3>${escapeHtml(this._modal.title)}</h3>
              <p class="muted">${escapeHtml(this._modal.subtitle)}</p>
            </div>
            <div class="toolbar">
              <button class="btn btn-secondary" data-action="copy-modal">Copy JSON</button>
              <button class="btn btn-secondary" data-action="download-modal">Download</button>
              <button class="btn btn-primary" data-action="close-modal">Close</button>
            </div>
          </div>
          <pre class="json-view">${escapeHtml(this._modal.jsonText)}</pre>
        </div>
      </div>
    `;
  }

  _render() {
    if (!this.shadowRoot) return;

    const tabs = [
      { id: "overview", label: this._brandTitle },
      { id: "accounts", label: `Tài khoản (${this._accounts.length})` },
      { id: "otp", label: `Mã OTP (${this._otps.length})` },
      { id: "sessions", label: `Phiên (${this._sessions.length})` },
      { id: "cloud_sync", label: `Cloud Sync (${this._cloudProfiles.length})` },
      { id: "remotes", label: `Remotes (${this._remotes.length})` },
      { id: "ir_db", label: "IR Database" },
      { id: "push", label: `Push (${this._pushDevices.length})` },
    ];

    let bodyContent = "";
    if (this._loading && !this._info && this._accounts.length === 0) {
      bodyContent = `<div class="card center muted">Đang tải dữ liệu ${escapeHtml(this._brandTitle)}…</div>`;
    } else if (this._tab === "accounts") {
      bodyContent = this._renderAccountsTab();
    } else if (this._tab === "otp") {
      bodyContent = this._renderOtpTab();
    } else if (this._tab === "sessions") {
      bodyContent = this._renderSessionsTab();
    } else if (this._tab === "overview") {
      bodyContent = this._renderOverview();
    } else if (this._tab === "cloud_sync") {
      bodyContent = this._renderCloudSync();
    } else if (this._tab === "remotes") {
      bodyContent = this._renderRemotes();
    } else if (this._tab === "ir_db") {
      bodyContent = this._renderIrDb();
    } else if (this._tab === "push") {
      bodyContent = this._renderPushTab();
    }

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          min-height: 100vh;
          background: var(--primary-background-color, #f4f6f9);
          color: var(--primary-text-color, #1e293b);
          font-family: var(--paper-font-body1_-_font-family, Roboto, system-ui, -apple-system, sans-serif);
          box-sizing: border-box;
        }
        * { box-sizing: border-box; }
        .topbar {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          padding: 14px 20px;
          background: var(--app-header-background-color, var(--card-background-color, #fff));
          border-bottom: 1px solid var(--divider-color, rgba(0,0,0,0.08));
          position: sticky;
          top: 0;
          z-index: 10;
        }
        .topbar-left {
          display: flex;
          align-items: center;
          gap: 12px;
        }
        .title {
          font-size: 19px;
          font-weight: 700;
          margin: 0;
        }
        .subtitle {
          font-size: 12px;
          color: var(--secondary-text-color, #64748b);
        }
        .tabs {
          display: flex;
          gap: 6px;
          padding: 10px 20px 0;
          border-bottom: 1px solid var(--divider-color, rgba(0,0,0,0.08));
          overflow-x: auto;
          background: var(--card-background-color, #fff);
        }
        .tab {
          background: transparent;
          border: none;
          border-bottom: 2px solid transparent;
          color: var(--secondary-text-color, #64748b);
          padding: 10px 14px;
          cursor: pointer;
          font-size: 14px;
          font-weight: 600;
          white-space: nowrap;
        }
        .tab.active {
          color: var(--primary-color, #03a9f4);
          border-bottom-color: var(--primary-color, #03a9f4);
        }
        .container {
          max-width: 1220px;
          margin: 0 auto;
          padding: 20px;
          display: flex;
          flex-direction: column;
          gap: 16px;
        }
        .stats-grid {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
          gap: 14px;
        }
        .stat-card, .card {
          background: var(--card-background-color, #fff);
          border: 1px solid var(--divider-color, rgba(0,0,0,0.08));
          border-radius: var(--ha-card-border-radius, 14px);
          padding: 16px;
          box-shadow: 0 2px 8px rgba(0,0,0,0.04);
        }
        .stat-card.clickable {
          cursor: pointer;
          transition: border-color 0.15s ease, transform 0.15s ease, box-shadow 0.15s ease;
        }
        .stat-card.clickable:hover {
          border-color: var(--primary-color, #03a9f4);
          transform: translateY(-2px);
          box-shadow: 0 6px 16px rgba(3, 169, 244, 0.14);
        }
        .stat-label {
          font-size: 12px;
          text-transform: uppercase;
          letter-spacing: 0.04em;
          color: var(--secondary-text-color, #64748b);
        }
        .stat-value {
          font-size: 26px;
          font-weight: 700;
          margin: 6px 0 4px;
        }
        .stat-sub {
          font-size: 13px;
          color: var(--secondary-text-color, #64748b);
        }
        .card-header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          flex-wrap: wrap;
          gap: 12px;
          margin-bottom: 14px;
        }
        .card-header h3 { margin: 0 0 4px; font-size: 16px; }
        .card-header p { margin: 0; font-size: 13px; }
        .row {
          display: flex;
          justify-content: space-between;
          align-items: center;
          gap: 12px;
          flex-wrap: wrap;
          padding: 10px 0;
          border-bottom: 1px solid var(--divider-color, rgba(0,0,0,0.06));
        }
        .row:last-child { border-bottom: none; }
        .kv-grid {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
          gap: 12px;
          font-size: 14px;
        }
        .grid {
          display: grid;
          grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
          gap: 8px;
          margin: 10px 0;
        }
        .break { word-break: break-all; }
        .toolbar {
          display: flex;
          align-items: center;
          flex-wrap: wrap;
          gap: 8px;
        }
        .input {
          background: var(--primary-background-color, #f8fafc);
          color: var(--primary-text-color, #1e293b);
          border: 1px solid var(--divider-color, #cbd5e1);
          border-radius: 8px;
          padding: 8px 10px;
          font-size: 13px;
        }
        .input.full { width: 100%; }
        label.chk { display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: 14px; }
        .divider { border: none; border-top: 1px solid var(--divider-color, rgba(0,0,0,0.08)); margin: 12px 0; }
        .table-wrap { overflow-x: auto; }
        table {
          width: 100%;
          border-collapse: collapse;
          font-size: 13px;
        }
        th, td {
          text-align: left;
          padding: 10px 8px;
          border-bottom: 1px solid var(--divider-color, rgba(0,0,0,0.08));
          vertical-align: top;
        }
        th {
          font-weight: 600;
          color: var(--secondary-text-color, #64748b);
          font-size: 12px;
          text-transform: uppercase;
        }
        .actions-cell {
          display: flex;
          gap: 6px;
          flex-wrap: wrap;
        }
        .btn {
          border: 1px solid transparent;
          border-radius: 8px;
          padding: 7px 12px;
          font-size: 13px;
          font-weight: 600;
          cursor: pointer;
        }
        .btn-primary {
          background: var(--primary-color, #03a9f4);
          color: #fff;
        }
        .btn-secondary {
          background: var(--secondary-background-color, rgba(148,163,184,0.14));
          border-color: var(--divider-color, #cbd5e1);
          color: var(--primary-text-color, inherit);
        }
        .btn-danger {
          background: rgba(239, 68, 68, 0.14);
          border-color: rgba(239, 68, 68, 0.35);
          color: var(--error-color, #dc2626);
        }
        .badge {
          display: inline-block;
          padding: 2px 8px;
          border-radius: 999px;
          font-size: 11px;
          font-weight: 700;
          margin-right: 4px;
        }
        .badge-ok { background: rgba(34, 197, 94, 0.16); color: #16a34a; }
        .badge-info { background: rgba(3, 169, 244, 0.14); color: var(--primary-color, #0284c7); }
        .badge-warn { background: rgba(245, 158, 11, 0.16); color: #d97706; }
        .badge-danger { background: rgba(239, 68, 68, 0.14); color: #dc2626; }
        .badge-muted { background: rgba(148, 163, 184, 0.16); color: var(--secondary-text-color, #64748b); }
        .banner { padding: 10px 14px; border-radius: 10px; font-size: 13px; font-weight: 600; }
        .banner.ok { background: rgba(34,197,94,0.14); color: #16a34a; }
        .banner.err { background: rgba(239,68,68,0.14); color: #dc2626; }
        .otp-box { margin-top: 14px; padding: 12px; border-radius: 10px; background: rgba(3,169,244,0.08); }
        .otp-big { font-size: 28px; letter-spacing: 6px; font-weight: 800; color: var(--primary-color, #0284c7); margin-top: 6px; }
        .muted { color: var(--secondary-text-color, #64748b); font-size: 13px; }
        .center { text-align: center; padding: 24px; }
        code {
          font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
          font-size: 12px;
        }
        .modal-backdrop {
          position: fixed;
          inset: 0;
          background: rgba(0, 0, 0, 0.65);
          display: flex;
          align-items: center;
          justify-content: center;
          padding: 20px;
          z-index: 50;
        }
        .modal {
          background: var(--card-background-color, #fff);
          border: 1px solid var(--divider-color, rgba(0,0,0,0.16));
          border-radius: 12px;
          width: min(920px, 100%);
          max-height: 86vh;
          display: flex;
          flex-direction: column;
          padding: 16px;
          gap: 12px;
        }
        .modal-header {
          display: flex;
          justify-content: space-between;
          align-items: flex-start;
          flex-wrap: wrap;
          gap: 10px;
        }
        .modal-header h3 { margin: 0 0 4px; }
        .modal-header p { margin: 0; font-size: 12px; }
        .json-view {
          margin: 0;
          padding: 12px;
          border-radius: 8px;
          background: var(--primary-background-color, #0d1117);
          color: var(--primary-text-color, #e6edf3);
          border: 1px solid var(--divider-color, rgba(255,255,255,0.1));
          overflow: auto;
          font-size: 12px;
          line-height: 1.45;
          max-height: 64vh;
        }
        .toast {
          position: fixed;
          right: 20px;
          bottom: 20px;
          padding: 10px 14px;
          border-radius: 8px;
          background: var(--card-background-color, #1e293b);
          border: 1px solid var(--primary-color, #03a9f4);
          color: var(--primary-text-color, #fff);
          font-size: 13px;
          z-index: 60;
          box-shadow: 0 6px 20px rgba(0,0,0,0.28);
        }
        .toast.error { border-color: var(--error-color, #ef4444); }
      </style>

      <header class="topbar">
        <div class="topbar-left">
          ${
            this._narrow
              ? `<button class="btn btn-secondary" data-action="toggle-menu" aria-label="Menu">☰</button>`
              : ""
          }
          <div>
            <h1 class="title">${escapeHtml(this._brandTitle)}</h1>
            <div class="subtitle">${escapeHtml(this._info?.home_name || `Quản trị ${this._brandTitle} & Thành viên gia đình`)}</div>
          </div>
        </div>
        <button class="btn btn-primary" id="btn-refresh" ${this._loading ? "disabled" : ""}>
          ${this._loading ? "Đang tải…" : "Làm mới"}
        </button>
      </header>

      <nav class="tabs">
        ${tabs
          .map(
            (t) => `
          <button
            class="tab ${this._tab === t.id ? "active" : ""}"
            data-tab="${t.id}"
          >${escapeHtml(t.label)}</button>
        `
          )
          .join("")}
      </nav>

      <main class="container">
        ${this._status ? `<div class="banner ok">${escapeHtml(this._status)}</div>` : ""}
        ${this._error ? `<div class="banner err">${escapeHtml(this._error)}</div>` : ""}
        ${bodyContent}
      </main>

      ${this._renderModal()}
      ${
        this._toast
          ? `<div class="toast ${this._toast.isError ? "error" : ""}">${escapeHtml(this._toast.message)}</div>`
          : ""
      }
    `;

    this._bindEvents();
  }

  _bindEvents() {
    const root = this.shadowRoot;
    if (!root) return;

    const refreshBtn = root.getElementById("btn-refresh");
    if (refreshBtn) refreshBtn.onclick = () => this._refreshAll();

    root.querySelectorAll(".tab").forEach((btn) => {
      btn.onclick = () => {
        this._tab = btn.dataset.tab || "accounts";
        this._render();
      };
    });

    // Family auth bindings
    const newBtn = root.getElementById("btn-new-account");
    if (newBtn) {
      newBtn.onclick = () => {
        this._editing = { enabled: true, permissions: { all_rooms: false, allowed_area_ids: [] } };
        this._resetTarget = null;
        this._render();
      };
    }

    root.querySelectorAll("[data-edit]").forEach((btn) => {
      btn.onclick = () => {
        const acc = this._accounts.find((a) => a.account_id === btn.dataset.edit);
        if (acc) {
          this._editing = JSON.parse(JSON.stringify(acc));
          this._resetTarget = null;
          this._render();
        }
      };
    });

    root.querySelectorAll("[data-reset]").forEach((btn) => {
      btn.onclick = () => {
        const acc = this._accounts.find((a) => a.account_id === btn.dataset.reset);
        if (acc) {
          this._resetTarget = acc;
          this._editing = null;
          this._render();
        }
      };
    });

    root.querySelectorAll("[data-del]").forEach((btn) => {
      btn.onclick = () => this._deleteAccount(btn.dataset.del, btn.dataset.user);
    });

    const allRoomsChk = root.getElementById("perm-all-rooms");
    if (allRoomsChk) {
      allRoomsChk.onchange = () => {
        const grid = root.getElementById("areas-grid");
        if (grid) {
          grid.style.opacity = allRoomsChk.checked ? "0.45" : "1";
          grid.style.pointerEvents = allRoomsChk.checked ? "none" : "auto";
        }
      };
    }

    const formAcc = root.getElementById("form-account");
    if (formAcc) formAcc.onsubmit = (e) => this._saveAccount(e);

    const formKiosk = root.getElementById("form-kiosk-config");
    if (formKiosk) formKiosk.onsubmit = (e) => this._saveKioskConfig(e);

    const kioskModeSel = root.getElementById("kiosk-standby-mode");
    if (kioskModeSel) {
      kioskModeSel.onchange = () => {
        const box = root.getElementById("kiosk-standby-areas");
        if (box) {
          const enabled = kioskModeSel.value === "standby_rooms";
          box.style.opacity = enabled ? "1" : "0.45";
          box.style.pointerEvents = enabled ? "auto" : "none";
        }
      };
    }

    const cancelEdit = root.getElementById("btn-cancel-edit");
    if (cancelEdit) {
      cancelEdit.onclick = () => {
        this._editing = null;
        this._render();
      };
    }

    const formReset = root.getElementById("form-reset-pw");
    if (formReset) formReset.onsubmit = (e) => this._submitResetPassword(e);

    const cancelReset = root.getElementById("btn-cancel-reset");
    if (cancelReset) {
      cancelReset.onclick = () => {
        this._resetTarget = null;
        this._render();
      };
    }

    const createOtpBtn = root.getElementById("btn-create-otp");
    if (createOtpBtn) createOtpBtn.onclick = () => this._createOtp();

    root.querySelectorAll("[data-revoke-otp]").forEach((btn) => {
      btn.onclick = () => this._revokeOtp(btn.dataset.revokeOtp);
    });

    root.querySelectorAll("[data-revoke-sess]").forEach((btn) => {
      btn.onclick = () => this._revokeSession(btn.dataset.revokeSess, false);
    });

    // Cloud sync & shared bindings
    root.querySelectorAll("[data-action]").forEach((el) => {
      el.addEventListener("click", () => {
        const action = el.getAttribute("data-action");
        if (action === "toggle-menu") {
          this.dispatchEvent(
            new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true })
          );
        } else if (action === "goto-tab") {
          const targetTab = el.getAttribute("data-tab");
          if (targetTab) {
            this._tab = targetTab;
            this._render();
          }
        } else if (action === "ir-subtab") {
          this._irSubTab = el.getAttribute("data-subtab") || "brands";
          this._render();
        } else if (action === "copy-signature" && this._info?.home_signature) {
          this._copyText(this._info.home_signature, "Home signature copied.");
        } else if (action === "inspect-cloud-profile") {
          this._inspectCloudProfile(el.getAttribute("data-id"), el.getAttribute("data-app-id"));
        } else if (action === "download-cloud-profile") {
          this._downloadCloudProfile(el.getAttribute("data-id"), el.getAttribute("data-app-id"));
        } else if (action === "delete-cloud-profile") {
          this._deleteCloudProfile(
            el.getAttribute("data-id"),
            el.getAttribute("data-name"),
            el.getAttribute("data-app-id")
          );
        } else if (action === "inspect-home-config") {
          this._inspectHomeConfig();
        } else if (action === "download-home-config") {
          this._downloadHomeConfig();
        } else if (action === "reset-home-config") {
          this._resetHomeConfig();
        } else if (action === "inspect-remote") {
          this._inspectRemote(el.getAttribute("data-id"));
        } else if (action === "delete-remote") {
          this._deleteRemote(el.getAttribute("data-id"), el.getAttribute("data-name"));
        } else if (action === "inspect-brand") {
          this._inspectBrand(el.getAttribute("data-id"), el.getAttribute("data-name"));
        } else if (action === "close-modal") {
          this._modal = null;
          this._render();
        } else if (action === "copy-modal" && this._modal) {
          this._copyText(this._modal.jsonText, "JSON copied to clipboard.");
        } else if (action === "download-modal" && this._modal) {
          this._triggerDownload(this._modal.downloadName, this._modal.jsonText);
        } else if (action === "push-save-config") {
          this._savePushConfig();
        } else if (action === "push-clear-config") {
          this._clearPushConfig();
        } else if (action === "push-test-device") {
          this._sendTestPush(el.getAttribute("data-id"));
        } else if (action === "push-test-alert") {
          this._sendTestPushAlert(this._pushTestErrorCode, this._pushTestGroup);
        } else if (action === "push-delete-device") {
          this._deletePushDevice(el.getAttribute("data-id"), el.getAttribute("data-name"));
        } else if (action === "push-save-policy") {
          this._savePushPolicy();
        }
      });
    });

    root.querySelectorAll("[data-action='push-policy-scope']").forEach((sel) => {
      sel.addEventListener("change", (e) => {
        const key = sel.getAttribute("data-key");
        if (!key || !this._pushPolicy) return;
        this._pushPolicy.group_scopes = {
          ...(this._pushPolicy.group_scopes || {}),
          [key]: e.target.value,
        };
      });
    });

    root.querySelectorAll("[data-action='push-policy-mandatory']").forEach((chk) => {
      chk.addEventListener("change", (e) => {
        const key = chk.getAttribute("data-key");
        if (!key || !this._pushPolicy) return;
        this._pushPolicy.home_mandatory_groups = {
          ...(this._pushPolicy.home_mandatory_groups || {}),
          [key]: Boolean(e.target.checked),
        };
      });
    });

    root.querySelectorAll("[data-action='push-policy-offline-delay']").forEach((sel) => {
      sel.addEventListener("change", (e) => {
        if (!this._pushPolicy) return;
        this._pushPolicy.offline_delay_minutes = Number(e.target.value) || 15;
      });
    });

    const pushTestGroupEl = root.getElementById("push-test-group");
    if (pushTestGroupEl) {
      pushTestGroupEl.addEventListener("change", (e) => {
        this._pushTestGroup = e.target.value;
        this._pushTestErrorCode = "";
        this._render();
      });
    }
    const pushTestErrorEl = root.getElementById("push-test-error-code");
    if (pushTestErrorEl) {
      pushTestErrorEl.addEventListener("change", (e) => {
        this._pushTestErrorCode = e.target.value;
      });
    }

    const pushJsonInput = root.getElementById("push-sa-json");
    if (pushJsonInput) {
      pushJsonInput.addEventListener("input", (e) => {
        this._pushJsonDraft = e.target.value;
      });
    }
    const pushFileInput = root.getElementById("push-sa-file");
    if (pushFileInput) {
      pushFileInput.addEventListener("change", async (e) => {
        const file = e.target.files && e.target.files[0];
        if (!file) return;
        try {
          this._pushJsonDraft = await file.text();
          this._render();
        } catch (err) {
          this._showToast(`Không đọc được file JSON: ${err?.message || err}`, true);
        }
      });
    }

    const remoteSearch = root.getElementById("remote-search");
    if (remoteSearch) {
      remoteSearch.addEventListener("input", (e) => {
        this._remoteSearch = e.target.value;
        this._render();
        const next = root.getElementById("remote-search");
        if (next) {
          next.focus();
          next.setSelectionRange(next.value.length, next.value.length);
        }
      });
    }

    const remoteFilter = root.getElementById("remote-signal-filter");
    if (remoteFilter) {
      remoteFilter.addEventListener("change", (e) => {
        this._remoteSignalFilter = e.target.value;
        this._render();
      });
    }

    const irSearch = root.getElementById("ir-search");
    if (irSearch) {
      irSearch.addEventListener("input", (e) => {
        this._irSearch = e.target.value;
        this._render();
        const next = root.getElementById("ir-search");
        if (next) {
          next.focus();
          next.setSelectionRange(next.value.length, next.value.length);
        }
      });
    }
  }
}

if (!customElements.get("hina-companion-panel")) {
  customElements.define("hina-companion-panel", HinaCompanionPanel);
}
