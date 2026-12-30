  // --- Must-Have #1: Schedule Profile Switcher ---
  window.__activeScheduleProfile = "ตารางเรียนปกติ";
  window.__scheduleProfiles = ["ตารางเรียนปกติ", "ตารางสอบ", "วันกีฬาสี"];

  function resolveEventProfileName(ev) {
    if (!ev) return "ตารางเรียนปกติ";
    if (ev.profile_name && String(ev.profile_name).trim()) {
      return String(ev.profile_name).trim();
    }
    var sid = ev.schedule_id !== undefined ? ev.schedule_id : ev.id;
    if (sid !== undefined && Array.isArray(appState.allSchedules)) {
      var found = appState.allSchedules.find(function (s) { return Number(s.id) === Number(sid); });
      if (found && found.profile_name && String(found.profile_name).trim()) {
        return String(found.profile_name).trim();
      }
    }
    return "ตารางเรียนปกติ";
  }

  function syncScheduleProfileSelectOptions() {
    var sel = document.getElementById("schedProfileSelect");
    if (!sel) return;
    var prev = sel.value;
    var list = Array.isArray(window.__scheduleProfiles) && window.__scheduleProfiles.length
      ? window.__scheduleProfiles
      : ["ตารางเรียนปกติ", "ตารางสอบ", "วันกีฬาสี"];
    var html = "";
    for (var i = 0; i < list.length; i += 1) {
      var p = list[i];
      html += '<option value="' + escapeV3Html(p) + '">' + escapeV3Html(p) + '</option>';
    }
    sel.innerHTML = html;
    if (studioState && studioState.editingScheduleId && prev && list.indexOf(prev) !== -1) {
      sel.value = prev;
    } else if (list.indexOf(window.__activeScheduleProfile) !== -1) {
      sel.value = window.__activeScheduleProfile;
    } else {
      sel.value = list[0];
    }
  }

  function renderScheduleProfileBar() {
    var pill = document.getElementById("activeScheduleProfilePill");
    if (pill) pill.textContent = window.__activeScheduleProfile || "ตารางเรียนปกติ";

    var btnWrap = document.getElementById("scheduleProfileButtons");
    if (btnWrap) {
      var list = Array.isArray(window.__scheduleProfiles) && window.__scheduleProfiles.length
        ? window.__scheduleProfiles
        : ["ตารางเรียนปกติ", "ตารางสอบ", "วันกีฬาสี"];
      var html = "";
      for (var i = 0; i < list.length; i += 1) {
        var p = list[i];
        var isActive = p === window.__activeScheduleProfile;
        html += '<button type="button" class="cal-profile-btn' + (isActive ? ' active' : '') + '" onclick="activateScheduleProfile(this.dataset.profile)" data-profile="' + escapeV3Html(p) + '">' + escapeV3Html(p) + '</button>';
      }
      html += '<button type="button" class="cal-profile-btn custom" id="btnCustomScheduleProfile" onclick="promptCustomScheduleProfile()">+ กำหนดเอง</button>';
      btnWrap.innerHTML = html;
    }
    syncScheduleProfileSelectOptions();
  }

  async function loadScheduleProfiles() {
    try {
      var res = await fetch("/api/schedule-profiles", { cache: "no-store" });
      if (!res.ok) return;
      var data = await res.json();
      var active = (data && (data.active_profile || data.active_schedule_profile)) || "ตารางเรียนปกติ";
      var rawList = (data && Array.isArray(data.profiles)) ? data.profiles : [];
      var defaults = ["ตารางเรียนปกติ", "ตารางสอบ", "วันกีฬาสี"];
      var merged = defaults.slice();
      for (var i = 0; i < rawList.length; i += 1) {
        var item = rawList[i];
        var name = typeof item === "string" ? item.trim() : String((item && (item.name || item.profile_name)) || "").trim();
        if (name && merged.indexOf(name) === -1) merged.push(name);
      }
      if (active && merged.indexOf(active) === -1) merged.push(active);
      window.__activeScheduleProfile = active;
      window.__scheduleProfiles = merged;
      renderScheduleProfileBar();
      if (typeof renderCalendar === "function") renderCalendar();
    } catch (_) {
      renderScheduleProfileBar();
    }
  }

  async function activateScheduleProfile(profileName) {
    var name = String(profileName || "").trim();
    if (!name) return;
    try {
      var res = await fetch("/api/schedule-profiles/activate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile_name: name })
      });
      if (!res.ok) {
        if (typeof showToast === "function") showToast("สลับชุดโปรไฟล์ตารางเวลาไม่สำเร็จ", "danger");
        return;
      }
      var data = await res.json().catch(function () { return {}; });
      window.__activeScheduleProfile = (data && (data.active_profile || data.profile_name)) || name;
      if (window.__scheduleProfiles.indexOf(window.__activeScheduleProfile) === -1) {
        window.__scheduleProfiles.push(window.__activeScheduleProfile);
      }
      renderScheduleProfileBar();
      if (typeof loadCalendarEvents === "function") {
        await loadCalendarEvents();
      } else if (typeof renderCalendar === "function") {
        renderCalendar();
      }
      if (typeof showToast === "function") {
        showToast("สลับชุดโปรไฟล์เป็น \"" + window.__activeScheduleProfile + "\" แล้ว", "success");
      }
    } catch (_) {
      if (typeof showToast === "function") showToast("ไม่สามารถเชื่อมต่อเซิร์ฟเวอร์เพื่อสลับโปรไฟล์ได้", "danger");
    }
  }

  function promptCustomScheduleProfile() {
    var customName = window.prompt("ระบุชื่อชุดโปรไฟล์ตารางเวลาใหม่ (เช่น กิจกรรมพิเศษ, วันไหว้ครู):", "");
    if (!customName) return;
    var trimmed = customName.trim();
    if (!trimmed) return;
    activateScheduleProfile(trimmed);
  }

  // --- Must-Have #3: System Health Alert Banner ---
  window.__healthBannerDismissedKey = "";
  window.__healthBannerCurrentKey = "";

  function formatHealthThaiTime(isoStr) {
    if (!isoStr) return "";
    try {
      var d = new Date(isoStr);
      if (Number.isNaN(d.getTime())) return String(isoStr);
      return d.toLocaleString("th-TH", { hour12: false });
    } catch (_) {
      return String(isoStr);
    }
  }

  function renderSystemHealthBanner(warnings, isCritical) {
    var banner = document.getElementById("systemHealthAlertBanner");
    var textEl = document.getElementById("systemHealthAlertText");
    var tagEl = document.getElementById("systemHealthAlertTag");
    if (!banner || !textEl) return;

    if (!warnings || warnings.length === 0) {
      window.__healthBannerCurrentKey = "";
      banner.classList.remove("is-visible", "is-critical");
      return;
    }

    var key = (isCritical ? "CRIT:" : "WARN:") + warnings.join("|");
    window.__healthBannerCurrentKey = key;
    if (window.__healthBannerDismissedKey === key) {
      banner.classList.remove("is-visible");
      return;
    }

    if (tagEl) tagEl.textContent = isCritical ? "แจ้งเตือนเร่งด่วน" : "สุขภาพระบบ";
    textEl.textContent = warnings.join("  •  ");
    banner.classList.toggle("is-critical", !!isCritical);
    banner.classList.add("is-visible");
  }

  function dismissSystemHealthBanner() {
    window.__healthBannerDismissedKey = window.__healthBannerCurrentKey || "dismissed";
    var banner = document.getElementById("systemHealthAlertBanner");
    if (banner) banner.classList.remove("is-visible");
  }

  async function pollSystemHealthBanner(manualRefresh) {
    if (manualRefresh) {
      window.__healthBannerDismissedKey = "";
    }
    var data = null;
    var fetchOk = false;
    try {
      var res = await fetch("/api/remote/summary", { cache: "no-store" });
      if (res.ok) {
        data = await res.json();
        fetchOk = true;
      }
    } catch (_) {}

    if (!fetchOk) {
      try {
        var hRes = await fetch("/api/health", { cache: "no-store" });
        if (hRes.ok) {
          data = await hRes.json();
          fetchOk = true;
        }
      } catch (_) {}
    }

    if (!fetchOk || !data) {
      renderSystemHealthBanner(["ไม่สามารถเชื่อมต่อเซิร์ฟเวอร์หลัก (Master ออฟไลน์ หรือ API ขัดข้อง)"], true);
      return;
    }

    var warnings = [];
    var isCritical = false;

    // Sync active profile if provided by health/summary
    if (data.active_schedule_profile && data.active_schedule_profile !== window.__activeScheduleProfile) {
      window.__activeScheduleProfile = data.active_schedule_profile;
      if (window.__scheduleProfiles.indexOf(data.active_schedule_profile) === -1) {
        window.__scheduleProfiles.push(data.active_schedule_profile);
      }
      renderScheduleProfileBar();
    }

    // Update Master app_version badge in Settings
    var masterVerBadge = document.getElementById("settingsMasterVersionBadge");
    if (masterVerBadge) {
      var appVer = data.app_version ? String(data.app_version).trim() : "";
      if (appVer) {
        masterVerBadge.textContent = "ระบบหลัก v" + appVer;
        masterVerBadge.classList.remove("is-outdated");
        masterVerBadge.classList.add("is-ok");
      } else {
        masterVerBadge.textContent = "ระบบหลัก: เวอร์ชันเก่า";
        masterVerBadge.classList.remove("is-ok");
        masterVerBadge.classList.add("is-outdated");
      }
    }

    // (a) Offline child nodes
    var offlineList = Array.isArray(data.offline_nodes) ? data.offline_nodes : [];
    if (offlineList.length > 0) {
      var names = offlineList.map(function (item) {
        if (typeof item === "string") return item;
        return (item && (item.name || item.node_id)) || "ไม่ทราบชื่อ";
      });
      warnings.push("โหนดลำโพงออฟไลน์ " + offlineList.length + " โซน (" + names.join(", ") + ")");
    }

    // (a2) Outdated child firmware nodes
    var outdatedList = Array.isArray(data.outdated_nodes) ? data.outdated_nodes : [];
    if (outdatedList.length > 0) {
      warnings.push("พบบอร์ดลูกเวอร์ชันเก่า " + outdatedList.length + " ตัว — เปิดแอป PTC Voice เพื่อกดอัปเดต");
    }

    // (b) Recent restart / power recovery
    if (data.boot_recovered_at) {
      var recoveredTs = Date.parse(data.boot_recovered_at);
      var within24h = Number.isNaN(recoveredTs) || ((Date.now() - recoveredTs) < 24 * 60 * 60 * 1000);
      if (within24h) {
        warnings.push("ระบบเพิ่งรีสตาร์ท/กู้คืนหลังไฟดับเมื่อ " + formatHealthThaiTime(data.boot_recovered_at));
      }
    }

    if (data.clock_trusted === false) {
      isCritical = true;
      warnings.push("นาฬิกาของ Pi ยังไม่ตรง จึงพักประกาศตามเวลาไว้ก่อน ไปที่ตั้งค่า แล้วกดซิงค์เวลา");
    }
    if (data.db_restored_at && Date.now() - Date.parse(data.db_restored_at) < 7 * 24 * 60 * 60 * 1000) {
      warnings.push("กู้ฐานข้อมูลที่เสียหายเมื่อ " + formatHealthThaiTime(data.db_restored_at) + " กรุณาตรวจตารางประกาศ");
    }

    // (c) Explicit master/status error field
    if (data.status && String(data.status).toLowerCase() === "error") {
      isCritical = true;
      warnings.push("เซิร์ฟเวอร์หลักรายงานสถานะผิดปกติ");
    }

    renderSystemHealthBanner(warnings, isCritical);
  }

