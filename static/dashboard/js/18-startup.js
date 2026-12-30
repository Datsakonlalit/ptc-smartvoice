  // --- Master Clock Synchronization (Orange Pi Master Server Time) ---
  var _serverTimeOffsetMs = null;

  function syncMasterServerTime(serverIsoTime) {
    if (!serverIsoTime) return;
    const sDate = new Date(serverIsoTime);
    if (!isNaN(sDate.getTime())) {
      _serverTimeOffsetMs = sDate.getTime() - Date.now();
      updateClock();
    }
  }

  function getMasterClockDate() {
    if (_serverTimeOffsetMs !== null) {
      return new Date(Date.now() + _serverTimeOffsetMs);
    }
    return new Date();
  }

  function updateClock(serverIsoTime = null) {
    if (serverIsoTime) {
      syncMasterServerTime(serverIsoTime);
      return;
    }
    const sDate = getMasterClockDate();
    const pad = n => String(n).padStart(2, "0");
    const timeStr = `${pad(sDate.getHours())}:${pad(sDate.getMinutes())}:${pad(sDate.getSeconds())} น.`;
    const clockEl = document.getElementById("liveClockDisplay");
    if (clockEl) clockEl.innerText = timeStr;
    const clockMobEl = document.getElementById("liveClockDisplayMobile");
    if (clockMobEl) clockMobEl.innerText = timeStr;

    // Settings screen clock comparison
    const boardTimeEl = document.getElementById("settingsBoardTime");
    const browserTimeEl = document.getElementById("settingsBrowserTime");
    if (boardTimeEl) boardTimeEl.innerText = timeStr;
    if (browserTimeEl) {
      const bNow = new Date();
      browserTimeEl.innerText = `${pad(bNow.getHours())}:${pad(bNow.getMinutes())}:${pad(bNow.getSeconds())} น.`;
    }

    // Keep day view red line marker (current time) updated in real time with clock
    if (appState && appState.calendarViewMode === "day" && typeof updateCurrentTimeLine === "function") {
      updateCurrentTimeLine();
    }
  }

  function initMinuteOptions() {
    const minSel = document.getElementById("schedMinuteSelect");
    if (minSel && minSel.options.length <= 1) {
      const cur = minSel.value || "00";
      minSel.innerHTML = Array.from({ length: 60 }, (_, i) => {
        const val = String(i).padStart(2, "0");
        return `<option value="${val}">${val}</option>`;
      }).join("");
      minSel.value = cur;
    }
  }

  // --- Initial Data Loader ---

  async function loadAllInitialData() {
    const profilesPromise = loadGpioProfiles();
    try {
      const pad = n => String(n).padStart(2, "0");
      const d = appState.calendarDate;
      const sDate = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
      const res = await fetch(`/api/init?start_date=${sDate}&end_date=${sDate}`);
      if (res.ok) {
        const initData = await res.json();
        if (initData.pause) {
          appState.isMasterPaused = !!initData.pause.paused;
          const descEl = document.getElementById("settingsMasterPauseDesc");
          const btnEl = document.getElementById("btnToggleMasterPause");
          if (descEl) descEl.innerText = appState.isMasterPaused ? "ระบบหยุดการทำงานชั่วคราวอยู่" : "ระบบเปิดการทำงานอัตโนมัติตามปกติ";
          if (btnEl) {
            btnEl.innerText = appState.isMasterPaused ? "เปิดระบบทำงานต่อ" : "หยุดระบบชั่วคราว";
            btnEl.className = appState.isMasterPaused ? "btn btn-primary" : "btn btn-secondary";
          }
        }
        if (initData.presets) {
          appState.presets = initData.presets;
          if (typeof renderStudioPresetChips === "function") {
            renderStudioPresetChips();
          } else {
            const container = document.getElementById("studioPresetChipsContainer");
            if (container) {
              let chipHtml = `<span style="font-size:11.5px; font-weight:600; color:var(--text-muted); margin-right:2px;">ข้อความ/เสียงสำเร็จรูป:</span>`;
              appState.presets.forEach(p => {
                const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
                if (isAudio) {
                  chipHtml += `<button type="button" class="studio-chip" onclick="applyPresetToStudio(${p.id})" style="border-color:#93C5FD; background:#EFF6FF; color:#1D4ED8; font-weight:600; display:inline-flex; align-items:center; gap:4px;"><svg class="icon icon-xs" style="width:11px; height:11px;" viewBox="0 0 24 24"><path d="M9 18V5l12-2v13"></path><circle cx="6" cy="18" r="3"></circle><circle cx="18" cy="16" r="3"></circle></svg>${escapeHtml(p.title)}</button>`;
                } else {
                  chipHtml += `<button type="button" class="studio-chip" onclick="applyPresetToStudio(${p.id})">${escapeHtml(p.title)}</button>`;
                }
              });
              container.innerHTML = chipHtml;
            }
          }
        }
        if (initData.holidays) {
          appState.holidays = initData.holidays;
          if (typeof updateHolidayButtonsBadge === "function") updateHolidayButtonsBadge();
        }
        if (initData.schedules) {
          appState.allSchedules = initData.schedules;
        }
        if (initData.calendar_events) {
          appState.calendarEvents = (initData.calendar_events || []).map(ev => {
            if (!ev.start_time && ev.scheduled_time) {
              const parts = ev.scheduled_time.split("T");
              if (parts[1]) ev.start_time = parts[1].substring(0, 8);
            }
            if (!ev.start_time) ev.start_time = "00:00:00";
            return ev;
          });
          renderCalendar();
          if (typeof renderDailyDetailPanel === "function") {
            renderDailyDetailPanel();
          }
        }
        if (initData.server_time) {
          syncMasterServerTime(initData.server_time);
        }
        if (initData.settings) {
          await profilesPromise;
          applySystemSettingsToUI(initData.settings);
        }
        return;
      }
    } catch (e) {
      console.warn("Single /api/init error, fallback to multi-fetch:", e);
    }

    // Fallback if /api/init fails
    await profilesPromise;
    await loadMasterPauseStatus();
    await loadStudioPresetChips();
    await loadCalendarEvents();
    await loadSystemSettings();
  }

  let gpioProfilesMap = {};
  let lastSavedSystemSettings = null;
  let pendingSettingsNavTab = null;

  function getRelayPinMeta(pinNameOverride) {
    const pinName = pinNameOverride || document.getElementById("settingRelayPin")?.value || "PA20";
    const profile = gpioProfilesMap[pinName];
    const physicalPin = profile ? profile.physical_pin : (pinName === "PA20" ? 37 : null);
    return { pinName, physicalPin };
  }

  function updateRelayPinLabels(pinName, physPinOverride) {
    const meta = getRelayPinMeta(pinName);
    const resolvedPin = meta.pinName;
    const resolvedPhys = (physPinOverride !== undefined && physPinOverride !== null)
      ? physPinOverride
      : meta.physicalPin;

    const pinBadge = document.getElementById("settingsRelayPinBadge");
    if (pinBadge) {
      pinBadge.textContent = resolvedPhys != null
        ? `${resolvedPin} • Pin ${resolvedPhys}`
        : `${resolvedPin}`;
    }

    const pinLbl = document.getElementById("speakerVisualPinLabel");
    if (pinLbl) pinLbl.textContent = `รีเลย์ ${resolvedPin}`;

    const hwTitle = document.getElementById("hwRelayCardTitle");
    if (hwTitle) hwTitle.textContent = `รีเลย์ไฟ (${resolvedPin})`;

    const btnTestRelay = document.getElementById("btnTestRelay");
    if (btnTestRelay && !btnTestRelay.disabled) {
      const span = btnTestRelay.querySelector("span");
      if (span) span.textContent = `ทดสอบรีเลย์ ${resolvedPin} (3 วิ)`;
    }
  }

  async function loadGpioProfiles() {
    const sel = document.getElementById("settingRelayPin");
    const prevValue = sel?.value || lastSavedSystemSettings?.relay_pin || "PA20";
    try {
      const res = await fetch("/api/system/gpio-profiles");
      if (!res.ok) return;
      const data = await res.json();
      const profiles = Array.isArray(data.profiles) ? data.profiles : [];
      if (!profiles.length) return;

      gpioProfilesMap = {};
      profiles.forEach(p => {
        if (p && p.pin_name) {
          gpioProfilesMap[p.pin_name] = p;
        }
      });

      if (sel) {
        sel.innerHTML = "";
        profiles.forEach(p => {
          const opt = document.createElement("option");
          opt.value = p.pin_name;
          let suffix = "";
          if (p.pin_name === "PA20") suffix = " • ค่าเริ่มต้น";
          else if (p.pin_name === "PA6") suffix = " • ช่องสำรอง";
          opt.textContent = `ขา ${p.pin_name} (Pin ${p.physical_pin}${suffix})`;
          sel.appendChild(opt);
        });
        const targetPin = gpioProfilesMap[prevValue] ? prevValue : (gpioProfilesMap["PA20"] ? "PA20" : profiles[0].pin_name);
        sel.value = targetPin;
      }
      updateRelayPinLabels(sel?.value || prevValue);
    } catch (e) {
      console.warn("Failed to load GPIO profiles:", e);
    }
  }

  function getCurrentSettingsFormValues() {
    return {
      relay_pin: document.getElementById("settingRelayPin")?.value || "PA20",
      prewarm_seconds: parseInt(document.getElementById("settingPrewarmSeconds")?.value || "60", 10),
      cooldown_seconds: parseInt(document.getElementById("settingCooldownSeconds")?.value || "10", 10),
      default_voice: document.getElementById("settingDefaultVoice")?.value || "female",
      default_speed: document.getElementById("settingDefaultSpeed")?.value || "1.00x",
      default_use_chime: Boolean(document.getElementById("settingDefaultChime")?.checked),
      default_use_outro: Boolean(document.getElementById("settingDefaultOutro")?.checked),
      master_volume: parseInt(document.getElementById("settingMasterVolume")?.value ?? "80", 10),
    };
  }

  function hasUnsavedSystemSettings() {
    if (!lastSavedSystemSettings) return false;
    const cur = getCurrentSettingsFormValues();
    return (
      cur.prewarm_seconds !== lastSavedSystemSettings.prewarm_seconds ||
      cur.cooldown_seconds !== lastSavedSystemSettings.cooldown_seconds ||
      cur.default_voice !== lastSavedSystemSettings.default_voice ||
      cur.default_speed !== lastSavedSystemSettings.default_speed ||
      cur.default_use_chime !== lastSavedSystemSettings.default_use_chime ||
      cur.default_use_outro !== lastSavedSystemSettings.default_use_outro ||
      cur.master_volume !== lastSavedSystemSettings.master_volume
    );
  }

  function openUnsavedSettingsModal(targetTab) {
    pendingSettingsNavTab = targetTab;
    const overlay = document.getElementById("unsavedSettingsModalOverlay");
    if (overlay) overlay.classList.add("active");
  }

  function cancelUnsavedSettingsModal() {
    pendingSettingsNavTab = null;
    const overlay = document.getElementById("unsavedSettingsModalOverlay");
    if (overlay) overlay.classList.remove("active");
  }

  function confirmUnsavedSettingsDiscard() {
    const targetTab = pendingSettingsNavTab;
    pendingSettingsNavTab = null;
    const overlay = document.getElementById("unsavedSettingsModalOverlay");
    if (overlay) overlay.classList.remove("active");
    if (lastSavedSystemSettings) {
      applySystemSettingsToUI(lastSavedSystemSettings);
    }
    if (targetTab) {
      switchMainTab(targetTab, true);
    }
  }

  async function confirmUnsavedSettingsSave() {
    const targetTab = pendingSettingsNavTab;
    const ok = await saveSystemSettings();
    const overlay = document.getElementById("unsavedSettingsModalOverlay");
    if (overlay) overlay.classList.remove("active");
    pendingSettingsNavTab = null;
    if (ok && targetTab) {
      switchMainTab(targetTab, true);
    }
  }

  function onMasterVolumeInput(val) {
    const raw = (val === undefined || val === null || val === "") ? 80 : parseInt(val, 10);
    const num = Math.max(0, Math.min(100, Number.isNaN(raw) ? 80 : raw));
    const lbl = document.getElementById("settingMasterVolumeLabel");
    if (lbl) {
      let tag = "พอดี (แนะนำ)";
      let bg = "#FFF1F2", fg = "#8B0016", bd = "#FECDD3";
      if (num === 0) {
        tag = "ปิดเสียง";
        bg = "#F1F5F9"; fg = "#475569"; bd = "#CBD5E1";
      } else if (num < 50) {
        tag = "เบา";
        bg = "#EFF6FF"; fg = "#1D4ED8"; bd = "#BFDBFE";
      } else if (num > 85) {
        tag = "ดังมาก";
        bg = "#FEF3C7"; fg = "#B45309"; bd = "#FDE68A";
      }
      lbl.textContent = `${num}% • ${tag}`;
      lbl.style.background = bg;
      lbl.style.color = fg;
      lbl.style.borderColor = bd;
    }
  }

  function resetMasterVolumeDefault() {
    const mv = document.getElementById("settingMasterVolume");
    if (mv) mv.value = "80";
    onMasterVolumeInput(80);
  }

  function stepMasterVolume(delta) {
    const mv = document.getElementById("settingMasterVolume");
    if (!mv) return;
    const cur = parseInt(mv.value ?? "80", 10);
    const next = Math.max(0, Math.min(100, (Number.isNaN(cur) ? 80 : cur) + delta));
    mv.value = String(next);
    onMasterVolumeInput(next);
  }

  function applySystemSettingsToUI(s) {
    if (!s) return;
    const rp = document.getElementById("settingRelayPin");
    const pw = document.getElementById("settingPrewarmSeconds");
    const cd = document.getElementById("settingCooldownSeconds");
    const dv = document.getElementById("settingDefaultVoice");
    const ds = document.getElementById("settingDefaultSpeed");
    const dc = document.getElementById("settingDefaultChime");
    const doEl = document.getElementById("settingDefaultOutro");
    const mvEl = document.getElementById("settingMasterVolume");
    if (rp && s.relay_pin) {
      if (!Array.from(rp.options).some(opt => opt.value === s.relay_pin)) {
        const opt = document.createElement("option");
        opt.value = s.relay_pin;
        const meta = getRelayPinMeta(s.relay_pin);
        opt.textContent = meta.physicalPin != null
          ? `ขา ${s.relay_pin} (Pin ${meta.physicalPin})`
          : `ขา ${s.relay_pin}`;
        rp.appendChild(opt);
      }
      rp.value = s.relay_pin;
      updateRelayPinLabels(s.relay_pin);
    }
    if (pw && s.prewarm_seconds !== undefined && s.prewarm_seconds !== null) pw.value = String(s.prewarm_seconds);
    if (cd && s.cooldown_seconds !== undefined && s.cooldown_seconds !== null) cd.value = String(s.cooldown_seconds);
    if (dv && s.default_voice) dv.value = s.default_voice;
    if (ds && s.default_speed) ds.value = s.default_speed;
    if (dc && typeof s.default_use_chime === "boolean") dc.checked = s.default_use_chime;
    if (doEl && typeof s.default_use_outro === "boolean") doEl.checked = s.default_use_outro;
    const masterVol = (typeof s.master_volume === "number") ? Math.max(0, Math.min(100, s.master_volume)) : 80;
    if (mvEl) mvEl.value = String(masterVol);
    onMasterVolumeInput(masterVol);

    if (s.default_voice && typeof selectVoice === "function") {
      selectVoice(s.default_voice);
    }
    if (s.default_speed) {
      studioState.speed = s.default_speed;
      const spEl = document.getElementById("studioSpeedSelect");
      if (spEl) spEl.value = s.default_speed;
    }
    if (typeof s.default_use_chime === "boolean") {
      studioState.useChime = s.default_use_chime;
      const cToggle = document.getElementById("studioChimeToggle");
      if (cToggle) cToggle.checked = s.default_use_chime;
      const cSel = document.getElementById("studioChimeSelect");
      if (cSel) cSel.value = s.default_use_chime ? "true" : "false";
    }
    if (typeof s.default_use_outro === "boolean") {
      studioState.useOutro = s.default_use_outro;
      const oToggle = document.getElementById("studioOutroToggle");
      if (oToggle) oToggle.checked = s.default_use_outro;
    }
    const voiceSummaryEl = document.getElementById("studioVoiceSummaryText");
    if (voiceSummaryEl) {
      const voiceLabel = voiceDisplayName(studioState.voice);
      const chimeLabel = studioState.useChime ? "เปิด" : "ปิด";
      const outroLabel = studioState.useOutro ? "เปิด" : "ปิด";
      voiceSummaryEl.textContent = `ผู้ประกาศ: ${voiceLabel} • ความดัง: ${masterVol}% • กริ่งนำ: ${chimeLabel} • กริ่งปิดท้าย: ${outroLabel}`;
    }
    if (typeof onStudioTextInput === "function") {
      onStudioTextInput();
    }
    lastSavedSystemSettings = getCurrentSettingsFormValues();
  }

  window._boardAlsaMuted = false;

  function renderBoardAlsaVolumeUI(data) {
    if (!data) return;
    const vol = Math.max(0, Math.min(100, parseInt(data.volume_percent ?? 80, 10)));
    const muted = Boolean(data.muted);
    window._boardAlsaMuted = muted;

    const slider = document.getElementById("settingBoardAlsaVolume");
    const valPill = document.getElementById("boardAlsaVolumeValue");
    const badge = document.getElementById("boardAudioReadbackBadge");
    const muteBtn = document.getElementById("btnToggleBoardMute");

    if (slider) slider.value = String(vol);
    if (valPill) valPill.textContent = `${vol}%`;
    if (badge) {
      const ctrl = data.control || "Lineout";
      badge.textContent = muted
        ? `ยืนยันจาก ALSA บอร์ด: ${vol}% • ปิดเสียงอยู่ (${ctrl})`
        : `ยืนยันจาก ALSA บอร์ด: ${vol}% • เปิดเสียงอยู่ (${ctrl})`;
      badge.style.color = muted ? "#DC2626" : "#059669";
    }
    if (muteBtn) {
      muteBtn.textContent = muted ? "เปิดเสียงบอร์ด" : "ปิดเสียงบอร์ด";
      muteBtn.style.background = muted ? "#DC2626" : "";
      muteBtn.style.color = muted ? "#FFFFFF" : "";
      muteBtn.style.borderColor = muted ? "#B91C1C" : "";
    }
  }

  function onBoardAlsaVolumeInput(val) {
    const num = Math.max(0, Math.min(100, parseInt(val ?? 80, 10) || 0));
    const pill = document.getElementById("boardAlsaVolumeValue");
    if (pill) pill.textContent = `${num}%`;
  }

  async function applyBoardAlsaVolume(val, mutedOverride) {
    const num = Math.max(0, Math.min(100, parseInt(val ?? document.getElementById("settingBoardAlsaVolume")?.value ?? 80, 10) || 0));
    const payload = { volume_percent: num };
    if (typeof mutedOverride === "boolean") {
      payload.muted = mutedOverride;
    }
    try {
      const res = await fetch("/api/audio/board-volume", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (res.ok) {
        const data = await res.json();
        renderBoardAlsaVolumeUI(data);
        showToast(data.muted ? "ปิดเสียงลำโพงบอร์ดแล้ว" : `ปรับเสียงบอร์ดเป็น ${data.volume_percent}% แล้ว`, "success");
      } else {
        showToast("ไม่สามารถปรับระดับเสียงบอร์ดได้", "error");
      }
    } catch (_) {
      showToast("เกิดข้อผิดพลาดในการเชื่อมต่อเสียงบอร์ด", "error");
    }
  }

  function stepBoardAlsaVolume(delta) {
    const slider = document.getElementById("settingBoardAlsaVolume");
    const cur = parseInt(slider?.value ?? "80", 10) || 0;
    const next = Math.max(0, Math.min(100, cur + delta));
    if (slider) slider.value = String(next);
    onBoardAlsaVolumeInput(next);
    applyBoardAlsaVolume(next);
  }

  function toggleBoardAlsaMute() {
    const cur = parseInt(document.getElementById("settingBoardAlsaVolume")?.value ?? "80", 10) || 0;
    applyBoardAlsaVolume(cur, !window._boardAlsaMuted);
  }

  async function loadBoardAlsaVolume() {
    try {
      const res = await fetch("/api/audio/board-volume");
      if (res.ok) {
        const data = await res.json();
        renderBoardAlsaVolumeUI(data);
      }
    } catch (_) {}
  }

  async function loadSystemSettings() {
    if (Object.keys(gpioProfilesMap).length === 0) {
      await loadGpioProfiles();
    }
    try {
      const res = await fetch("/api/system/settings");
      if (res.ok) {
        const data = await res.json();
        applySystemSettingsToUI(data);
      }
    } catch (_) {}
    loadBoardAlsaVolume();
  }

  async function saveSystemSettings() {
    const payload = getCurrentSettingsFormValues();
    let ok = false;
    await runWithLock("กำลังบันทึกการตั้งค่าระบบ...", async () => {
      try {
        const res = await fetch("/api/system/settings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (res.ok) {
          const saved = await res.json();
          applySystemSettingsToUI(saved);
          showToast("บันทึกการตั้งค่าระบบเรียบร้อยแล้ว", "success");
          ok = true;
        } else {
          showToast("ไม่สามารถบันทึกการตั้งค่าระบบได้", "error");
        }
      } catch (_) {
        showToast("เกิดข้อผิดพลาดในการเชื่อมต่อเซิร์ฟเวอร์", "error");
      }
    });
    return ok;
  }

