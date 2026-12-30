  // --- Presets Controller ---

  async function loadPresetsList() {

    try {

      const res = await fetch("/api/presets");

      if (res.ok) {

        appState.presets = await res.json();

        renderPresetsList(appState.presets);

      }

    } catch (e) {}

  }

  const PRESET_PAGE_STEP = 24;

  // Saved items may hold a full voice name such as th-TH-NiwatNeural; the menus use these two
  function voiceKey(voice) {
    const v = String(voice || "");
    return (v === "male" || v === "man" || v === "ชาย" || v.includes("Niwat")) ? "male" : "female";
  }

  function voiceDisplayName(voice) {
    return voiceKey(voice) === "male" ? "เสียงผู้ชาย" : "เสียงผู้หญิง";
  }

  function speedKey(speed) {
    const value = parseFloat(speed);
    return `${(value > 0 ? value : 1).toFixed(2)}x`;
  }

  // Each saved message keeps its own voice, so changing the default does not touch it
  function presetsNotOnDefaultVoice() {
    const def = lastSavedSystemSettings;
    if (!def) return [];
    return (appState.presets || []).filter(p => !Number(p.is_audio_file)
      && (voiceKey(p.voice) !== voiceKey(def.default_voice) || speedKey(p.speed) !== speedKey(def.default_speed)));
  }

  function renderPresetVoiceNotice() {
    const box = document.getElementById("presetVoiceNotice");
    if (!box) return;
    const others = presetsNotOnDefaultVoice();
    box.style.display = others.length ? "flex" : "none";
    if (!others.length) return;
    const def = lastSavedSystemSettings;
    document.getElementById("presetVoiceNoticeText").textContent =
      `${others.length} ข้อความไม่ได้ใช้ค่าเริ่มต้นที่ตั้งไว้ (${voiceDisplayName(def.default_voice)} ${parseFloat(def.default_speed).toFixed(2)} เท่า)`;
  }

  async function applyDefaultVoiceToPresets() {
    const others = presetsNotOnDefaultVoice();
    const def = lastSavedSystemSettings;
    if (!others.length || !def) return;
    await runWithLock("กำลังเปลี่ยนเสียงข้อความในคลัง...", async () => {
      let failed = 0;
      for (const p of others) {
        try {
          const res = await fetch(`/api/presets/${p.id}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ voice: voiceKey(def.default_voice), speed: speedKey(def.default_speed) }),
          });
          if (!res.ok) failed++;
        } catch (_) {
          failed++;
        }
      }
      await loadPresetsList();
      showToast(failed ? `เปลี่ยนไม่สำเร็จ ${failed} ข้อความ` : `เปลี่ยนเสียงแล้ว ${others.length} ข้อความ`, failed ? "error" : "success");
    });
  }

  function updatePresetFilterCounts() {
    const all = appState.presets || [];
    let ttsCnt = 0, audioCnt = 0, enabledCnt = 0, disabledCnt = 0;
    all.forEach(p => {
      const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
      const isEn = (p.is_enabled === undefined || p.is_enabled === null || p.is_enabled === 1 || p.is_enabled === true);
      if (isAudio) audioCnt++; else ttsCnt++;
      if (isEn) enabledCnt++; else disabledCnt++;
    });
    const map = { all: all.length, tts: ttsCnt, audio: audioCnt, enabled: enabledCnt, disabled: disabledCnt };
    Object.keys(map).forEach(k => {
      const el = document.getElementById(`presetPillCnt_${k}`);
      if (el) el.textContent = String(map[k]);
    });
  }

  function getFilteredPresetsList(basePresets) {
    const typeFilter = appState.presetTypeFilter || "all";
    const input = document.getElementById("presetSearchInput");
    const query = (input ? input.value : "").trim().toLowerCase();

    return (basePresets || []).filter(p => {
      const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
      const isEn = (p.is_enabled === undefined || p.is_enabled === null || p.is_enabled === 1 || p.is_enabled === true);
      if (typeFilter === "tts" && isAudio) return false;
      if (typeFilter === "audio" && !isAudio) return false;
      if (typeFilter === "enabled" && !isEn) return false;
      if (typeFilter === "disabled" && isEn) return false;
      if (query) {
        const hit = (p.title && p.title.toLowerCase().includes(query)) || (p.text && p.text.toLowerCase().includes(query));
        if (!hit) return false;
      }
      return true;
    });
  }

  function setPresetTypeFilter(filter) {
    appState.presetTypeFilter = filter || "all";
    appState.presetVisibleLimit = PRESET_PAGE_STEP;
    ["all", "tts", "audio", "enabled", "disabled"].forEach(k => {
      const btn = document.getElementById(`presetFilterPill_${k}`);
      if (btn) btn.classList.toggle("active", k === appState.presetTypeFilter);
    });
    renderPresetsList(appState.presets);
  }

  function setPresetViewMode(mode) {
    appState.presetViewMode = (mode === "list") ? "list" : "grid";
    const gridBtn = document.getElementById("btnPresetViewGrid");
    const listBtn = document.getElementById("btnPresetViewList");
    if (gridBtn) gridBtn.classList.toggle("active", appState.presetViewMode === "grid");
    if (listBtn) listBtn.classList.toggle("active", appState.presetViewMode === "list");
    const container = document.getElementById("presetsGridContainer");
    if (container) container.classList.toggle("compact-list", appState.presetViewMode === "list");
  }

  function showMorePresets() {
    appState.presetVisibleLimit = (appState.presetVisibleLimit || PRESET_PAGE_STEP) + PRESET_PAGE_STEP;
    renderPresetsList(appState.presets);
  }

  function showAllPresets() {
    appState.presetVisibleLimit = (appState.presets || []).length || 9999;
    renderPresetsList(appState.presets);
  }

  function renderPresetsList(presets) {

    const container = document.getElementById("presetsGridContainer");
    const pagBar = document.getElementById("presetPaginationBar");

    if (!container) return;

    container.classList.toggle("compact-list", appState.presetViewMode === "list");
    updatePresetFilterCounts();
    renderPresetVoiceNotice();

    const filtered = getFilteredPresetsList(presets || appState.presets || []);

    // อัปเดตตัวเลขจำนวนรายการในแคปซูลอัตโนมัติ

    const countBadge = document.getElementById("presetCountBadge");

    if (countBadge) {

      countBadge.innerText = `${filtered.length} รายการ`;

    }

    if (filtered.length === 0) {

      container.innerHTML = `

        <div style="grid-column: 1 / -1; text-align:center; padding:48px 16px; color:var(--text-muted); background:var(--bg-surface); border:1px dashed var(--border-subtle); border-radius:12px;">

          <svg class="icon" style="width:36px; height:36px; stroke-width:1.5; color:var(--text-muted); margin-bottom:8px;" viewBox="0 0 24 24"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"></path><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"></path></svg>

          <div style="font-size:14px; font-weight:600;">${(appState.presets || []).length === 0 ? "ยังไม่มีข้อความสำเร็จรูปในคลัง" : "ไม่พบข้อความที่ตรงกับตัวกรองหรือคำค้นหา"}</div>

          <div style="font-size:12px; margin-top:4px;">${(appState.presets || []).length === 0 ? 'กดปุ่ม "เพิ่มข้อความสำเร็จรูป" ด้านบน เพื่อสร้างข้อความใหม่' : "ลองเปลี่ยนตัวกรองหรือล้างคำค้นหา"}</div>

        </div>

      `;

      if (pagBar) pagBar.style.display = "none";

      return;

    }

    const limit = appState.presetVisibleLimit || PRESET_PAGE_STEP;
    const visiblePresets = filtered.slice(0, limit);

    container.innerHTML = visiblePresets.map((p, index) => {
      const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
      const isEnabled = (p.is_enabled === undefined || p.is_enabled === null || p.is_enabled === 1 || p.is_enabled === true);

      let retentionBadgeHtml = "";
      if (p.expires_at) {
        let expDateStr = "";
        try {
          const expDt = new Date(p.expires_at);
          const d = String(expDt.getDate()).padStart(2, '0');
          const m = String(expDt.getMonth() + 1).padStart(2, '0');
          const y = expDt.getFullYear();
          expDateStr = `${d}/${m}/${y}`;
        } catch(e) {
          expDateStr = p.expires_at;
        }
        const retLbl = p.retention === '1_month' ? 'เก็บ 1 เดือน' : 'เก็บ 1 สัปดาห์';
        retentionBadgeHtml = `<span class="preset-prop-badge" style="background:#FEF3C7; color:#92400E; border:1px solid #FDE68A; font-size:11px; font-weight:600;">${retLbl} - หมดอายุ ${expDateStr}</span>`;
      } else {
        retentionBadgeHtml = `<span class="preset-prop-badge" style="background:#F1F5F9; color:#475569; border:1px solid #E2E8F0; font-size:11px;">เก็บถาวร</span>`;
      }

      let contentSnippet = "";
      if (isAudio) {
        const dur = (p.duration || 0).toFixed(1);
        contentSnippet = `ไฟล์เสียงบันทึกสำเร็จรูป (${dur} วินาที) พร้อมส่งออกอากาศหรือตั้งเวลา`;
      } else {
        contentSnippet = escapeHtml(p.text || "");
      }

      return `
        <div class="preset-row-item preset-card ${!isEnabled ? 'is-disabled' : ''}" id="presetRow_${p.id}">
          <div class="preset-card-badges status-inset-pill" style="display:none;">${isAudio ? 'ไฟล์เสียง .WAV' : 'เปิดกริ่ง เสียงผู้หญิง'}</div>
          <div class="preset-card-body" style="display:none; min-height:72px;"></div>

          <!-- ส่วนที่ 1: รหัสและประเภท -->
          <div class="preset-col-id-type">
            <div style="display:flex; align-items:center; gap:6px;">
              <span class="preset-order-badge tabular-nums" style="background:#8B0016; color:#FFF; font-weight:700; font-size:12px; padding:2px 8px; border-radius:6px;">#${p.id}</span>
            </div>
            <span class="preset-prop-badge" style="font-size:11px; padding:2px 6px; border-radius:4px; font-weight:600; width:fit-content; ${isAudio ? 'background:#EFF6FF; color:#1D4ED8; border:1px solid #DBEAFE;' : 'background:#FEF2F2; color:#991B1B; border:1px solid #FEE2E2;'}">
              ${isAudio ? 'ไฟล์เสียง' : `${voiceDisplayName(p.voice)} ${speedKey(p.speed)}`}
            </span>
          </div>

          <!-- ส่วนที่ 2: ชื่อและเนื้อหา -->
          <div class="preset-col-info">
            <h3 class="preset-row-title" style="margin:0; font-size:14.5px; font-weight:700; color:var(--text-primary);">${escapeHtml(p.title || 'ไม่มีชื่อ')}</h3>
            <div class="preset-row-snippet">
              ${contentSnippet}
            </div>
          </div>

          <!-- ส่วนที่ 3: สถานะเสียงและการเก็บรักษา (ล็อกคอลัมน์ตรงกันทุกแถว) -->
          <div class="preset-col-status">
            <span id="presetAudioStatusBadge_${p.id}" style="width:100%;">${renderPresetAudioStatusBadge(p)}</span>
            ${retentionBadgeHtml}
          </div>

          <!-- ส่วนที่ 4: กลุ่มปุ่มปฏิบัติการ 6 ปุ่มลักษณะและขนาดเท่ากันทั้งหมด -->
          <div class="preset-col-actions">
            <button type="button" class="preset-u-btn ${isEnabled ? 'status-on' : 'status-off'}" id="presetToggleBtn_${p.id}" onclick="togglePresetStatus(${p.id})" title="คลิกเพื่อสลับสถานะเปิด/ปิดการใช้งาน">${isEnabled ? 'เปิดใช้งาน' : 'ปิดใช้งาน'}</button>
            <button type="button" class="preset-u-btn btn-preset-preview" id="btnPreviewPreset_${p.id}" onclick="playPresetInBrowser(${p.id}, event)" title="ฟังตัวอย่างเสียงในเครื่องนี้ (ไม่เปิดลำโพงตามสาย)">
              <span id="lblPreviewPreset_${p.id}">ฟังตัวอย่าง</span>
            </button>
            <button type="button" class="preset-u-btn broadcast btn-preset-test-pa" id="btnTestPaPreset_${p.id}" data-title="${escapeHtml(p.title)}" onclick="testPresetOnPA(${p.id}, this.dataset.title || '')" title="ส่งออกอากาศผ่านลำโพงตามสายทันที">ออกลำโพง</button>
            <button type="button" class="preset-u-btn primary btn-preset-apply" onclick="applyPresetToStudio(${p.id})" title="นำข้อความหรือไฟล์เสียงนี้ไปตั้งเวลาในหน้าสตูดิโอ">ใช้ในสตูดิโอ</button>
            <button type="button" class="preset-u-btn btn-preset-edit" id="btnEditPreset_${p.id}" onclick="openPresetModal(${p.id})" title="แก้ไขชื่อหรือข้อความประกาศ">แก้ไข</button>
            <button type="button" class="preset-u-btn danger btn-preset-delete" data-title="${escapeHtml(p.title)}" onclick="confirmDeletePreset(${p.id}, this.dataset.title || '')" title="ลบรายการนี้ออกจากคลัง">ลบ</button>
          </div>
        </div>
      `;
    }).join("");

    if (pagBar) {
      if (filtered.length > visiblePresets.length) {
        pagBar.style.display = "flex";
        pagBar.innerHTML = `
          <span class="tabular-nums">แสดง <strong>${visiblePresets.length}</strong> จาก <strong>${filtered.length}</strong> รายการ</span>
          <div class="hv-pagination-actions">
            <button type="button" class="btn btn-secondary btn-sm" id="btnShowMorePresets" onclick="showMorePresets()">แสดงเพิ่มอีก ${Math.min(PRESET_PAGE_STEP, filtered.length - visiblePresets.length)}</button>
            <button type="button" class="btn btn-secondary btn-sm" id="btnShowAllPresets" onclick="showAllPresets()">แสดงทั้งหมด (${filtered.length})</button>
          </div>
        `;
      } else {
        pagBar.style.display = "none";
      }
    }
    if (typeof updatePlaybackBusyUI === "function") {
      updatePlaybackBusyUI(appState._lastState || "STANDBY");
    }
  }

  window._activePresetAudioPlayer = null;
  window._activePresetAudioId = null;

  async function togglePresetStatus(id) {
    const chk = document.getElementById(`presetToggle_${id}`);
    const lbl = document.getElementById(`presetStatusLabel_${id}`);
    const btn = document.getElementById(`presetToggleBtn_${id}`);
    const row = document.getElementById(`presetRow_${id}`);

    try {
      const res = await fetch(`/api/presets/${id}/toggle`, { method: "PATCH" });
      if (res.ok) {
        const updated = await res.json();
        const isEnabled = (updated.is_enabled === 1 || updated.is_enabled === true);
        if (chk) chk.checked = isEnabled;
        if (lbl) {
          lbl.textContent = isEnabled ? "เปิดใช้งาน" : "ปิดใช้งาน";
          lbl.style.color = isEnabled ? "#059669" : "#64748B";
        }
        if (btn) {
          btn.textContent = isEnabled ? "เปิดใช้งาน" : "ปิดใช้งาน";
          btn.classList.toggle("status-on", isEnabled);
          btn.classList.toggle("status-off", !isEnabled);
        }
        if (row) {
          row.classList.toggle("is-disabled", !isEnabled);
        }
        if (appState.presets) {
          const p = appState.presets.find(x => x.id === id);
          if (p) p.is_enabled = updated.is_enabled;
        }
        updatePresetFilterCounts();
        renderStudioPresetChips();
        showToast(`เปลี่ยนสถานะเป็น ${isEnabled ? 'เปิดใช้งาน' : 'ปิดใช้งาน'} เรียบร้อย`, "success");
      } else {
        const err = await res.json().catch(() => ({}));
        showToast(extractErrorMessage(err, "ไม่สามารถสลับสถานะได้"), "error");
        if (chk) chk.checked = !chk.checked;
      }
    } catch (e) {
      showToast("เกิดข้อผิดพลาดในการสลับสถานะ", "error");
      if (chk) chk.checked = !chk.checked;
    }
  }

  window._activePresetAudioBlobUrl = null;

  function renderPresetAudioStatusBadge(p) {
    if (!p) return "";
    const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
    const status = p.audio_status || (isAudio ? "ready" : "pending");
    const dur = Number(p.duration || 0);
    const durText = dur > 0 ? ` (${dur.toFixed(1)} วิ)` : "";

    if (status === "ready") {
      return `<span class="preset-audio-badge is-ready" title="ไฟล์เสียงถูกสร้างรอไว้เรียบร้อยแล้ว พร้อมใช้งานทันที">พร้อมประกาศ${durText}</span>`;
    }
    if (status === "generating") {
      return `<span class="preset-audio-badge is-generating" title="${escapeHtml(p.audio_error || "ระบบกำลังสังเคราะห์และเตรียมไฟล์เสียงในเบื้องหลัง")}">
        <span class="preset-audio-spinner"></span>
        <span>${p.audio_error ? "รอคิวสร้างเสียง" : "กำลังสร้างเสียง..."}</span>
      </span>`;
    }
    if (status === "error") {
      const errTip = escapeHtml(p.audio_error || "เกิดข้อผิดพลาดในการสร้างไฟล์เสียง");
      const errLabel = isAudio ? "ไม่พบไฟล์เสียง" : "สร้างเสียงไม่สำเร็จ";
      const retryBtn = isAudio ? "" : `<button type="button" class="btn-preset-retry" onclick="regeneratePresetAudio(${p.id}, event)">ลองใหม่</button>`;
      return `<span class="preset-audio-badge is-error" title="${errTip}">
        <svg class="icon icon-xs" style="width:12px; height:12px; stroke:currentColor;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>
        <span>${errLabel}</span>
        ${retryBtn}
      </span>`;
    }
    return `<span class="preset-audio-badge is-pending" title="อยู่ในคิวรอสร้างไฟล์เสียง">
      <svg class="icon icon-xs" style="width:12px; height:12px; stroke:currentColor;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline></svg>
      <span>รอสร้างเสียง</span>
    </span>`;
  }

  function updatePresetAudioStatusDom(payload) {
    if (!payload || !payload.preset_id) return;
    const pid = payload.preset_id;
    const p = (appState.presets || []).find(x => x.id === pid);
    if (p) {
      p.audio_status = payload.audio_status;
      p.duration = payload.duration ?? p.duration;
      p.audio_error = payload.audio_error ?? null;
      p.audio_revision = payload.audio_revision ?? p.audio_revision;
    }
    const badgeHost = document.getElementById(`presetAudioStatusBadge_${pid}`);
    if (badgeHost) {
      badgeHost.innerHTML = renderPresetAudioStatusBadge(p || payload);
    }
  }

  async function regeneratePresetAudio(presetId, event) {
    if (event) event.stopPropagation();
    try {
      const res = await fetch(`/api/presets/${presetId}/regenerate`, { method: "POST" });
      if (res.ok) {
        const updated = await res.json();
        updatePresetAudioStatusDom({
          preset_id: presetId,
          audio_status: updated.audio_status || "pending",
          duration: updated.duration || 0,
          audio_error: null,
          audio_revision: updated.audio_revision
        });
        showToast("ส่งคำสั่งสร้างไฟล์เสียงใหม่แล้ว", "info");
      } else {
        showToast("ไม่สามารถสั่งสร้างไฟล์เสียงใหม่ได้", "error");
      }
    } catch (e) {
      showToast("เกิดข้อผิดพลาดในการเชื่อมต่อ", "error");
    }
  }

  function _resetPresetPreviewBtnUI(presetId) {
    const lbl = document.getElementById(`lblPreviewPreset_${presetId}`);
    const btn = document.getElementById(`btnPreviewPreset_${presetId}`);
    if (lbl) lbl.textContent = "ฟังในเครื่อง";
    if (btn) {
      btn.disabled = false;
      btn.style.opacity = "1";
      btn.style.cursor = "pointer";
      btn.style.background = "#F8FAFC";
      btn.style.color = "#0F172A";
      btn.style.borderColor = "#CBD5E1";
    }
  }

  function _stopAllPresetBrowserAudio() {
    if (window._presetPreviewAbortController) {
      try { window._presetPreviewAbortController.abort(); } catch (_) {}
      window._presetPreviewAbortController = null;
    }
    window._presetPreviewLoadingId = null;
    if (window._activePresetAudioPlayer) {
      try { window._activePresetAudioPlayer.pause(); } catch (_) {}
      window._activePresetAudioPlayer = null;
    }
    if (window._activePresetAudioId !== null && window._activePresetAudioId !== undefined) {
      _resetPresetPreviewBtnUI(window._activePresetAudioId);
      window._activePresetAudioId = null;
    }
    if (window._activePresetAudioBlobUrl) {
      try { URL.revokeObjectURL(window._activePresetAudioBlobUrl); } catch (_) {}
      window._activePresetAudioBlobUrl = null;
    }
    document.querySelectorAll(".btn-preset-preview").forEach(b => {
      const m = b.id && b.id.match(/^btnPreviewPreset_(\d+)$/);
      if (m) _resetPresetPreviewBtnUI(Number(m[1]));
    });
  }

  function updatePlaybackBusyUI(rawState) {
    const busy = (rawState === "WARMING_UP" || rawState === "BROADCASTING" || rawState === "COOLDOWN");
    appState.isBoardBroadcasting = busy;
    const busyMsg = rawState === "WARMING_UP"
      ? "กำลังเตรียมระบบเสียง..."
      : (rawState === "COOLDOWN" ? "กำลังปิดระบบเสียง..." : "กำลังออกอากาศ...");

    document.querySelectorAll(".btn-preset-test-pa").forEach(b => {
      if (busy) {
        b.disabled = true;
        b.style.opacity = "0.55";
        b.style.cursor = "not-allowed";
        b.title = `${busyMsg} กรุณารอให้จบรายการก่อน`;
        const span = b.querySelector("span");
        if (span) span.textContent = "กำลังออกอากาศ";
      } else {
        b.disabled = false;
        b.style.opacity = "1";
        b.style.cursor = "pointer";
        b.title = "ส่งออกอากาศผ่านบอร์ด PA ทันที";
        const span = b.querySelector("span");
        if (span) span.textContent = "เสียงตามสาย";
      }
    });

    const btnInstant = document.getElementById("btnInstantBroadcast");
    if (btnInstant) {
      if (busy) {
        btnInstant.disabled = true;
        btnInstant.title = `${busyMsg} กรุณารอให้จบรายการก่อน`;
        const sp = btnInstant.querySelector("span");
        if (sp) sp.textContent = busyMsg;
      } else {
        const txt = (document.getElementById("studioTextMessage")?.value || "").trim();
        btnInstant.disabled = !txt && !(window.studioState && window.studioState.isAudioFileMode);
        btnInstant.title = "";
        const sp = btnInstant.querySelector("span");
        if (sp) sp.textContent = "สั่งประกาศทันที";
      }
    }
  }

  async function playPresetInBrowser(presetId, event) {
    if (event) event.stopPropagation();
    const btn = document.getElementById(`btnPreviewPreset_${presetId}`);
    const lbl = document.getElementById(`lblPreviewPreset_${presetId}`);

    // Single-flight rapid-click guard (prevents double clicks & multi-row spam from overloading board)
    const nowClick = Date.now();
    if (window._presetPreviewLastClickTs && (nowClick - window._presetPreviewLastClickTs) < 280) {
      return;
    }
    window._presetPreviewLastClickTs = nowClick;

    if (window._presetPreviewLoadingId === presetId) {
      return;
    }

    // If currently playing this same preset, toggle to stop
    if (window._activePresetAudioPlayer && window._activePresetAudioId === presetId) {
      _stopAllPresetBrowserAudio();
      setTopProgressBar(false);
      return;
    }

    // Stop any previous preview player and abort any slow in-flight fetch so audio never overlaps
    _stopAllPresetBrowserAudio();

    const p = (appState.presets || []).find(x => x.id === presetId);
    const isAudio = p && (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
    if (isAudio && p.audio_status === "error") {
      showToast(p.audio_error || "ไม่พบไฟล์เสียงต้นฉบับในระบบจัดเก็บ", "error");
      return;
    }
    const rev = (p && p.audio_revision) ? p.audio_revision : 1;
    const isReadyStream = Boolean(isAudio || (p && p.audio_status === "ready"));
    const isGenerating = p && !p.is_audio_file && (p.audio_status === "generating" || p.audio_status === "pending");

    window._presetPreviewRequestSeq = (window._presetPreviewRequestSeq || 0) + 1;
    const mySeq = window._presetPreviewRequestSeq;
    window._presetPreviewLoadingId = presetId;
    setTopProgressBar(true);

    if (btn) {
      btn.disabled = true;
      btn.style.opacity = "0.75";
      btn.style.cursor = "wait";
    }
    if (lbl) lbl.textContent = isGenerating ? "กำลังสร้างเสียง..." : "กำลังโหลด...";

    let audioUrl = "";
    if (isReadyStream) {
      // Direct HTTP Range Streaming (206 Partial Content): plays 4-5 min WAV/MP3 in <0.3s without downloading whole file into RAM!
      audioUrl = `/api/presets/${presetId}/audio?v=${rev}`;
      if (window._presetPreviewLoadingId === presetId) {
        window._presetPreviewLoadingId = null;
      }
    } else {
      const controller = new AbortController();
      window._presetPreviewAbortController = controller;
      try {
        const audioRes = await fetch(`/api/presets/${presetId}/audio?v=${rev}&t=${Date.now()}`, {
          signal: controller.signal
        });
        if (mySeq !== window._presetPreviewRequestSeq) { setTopProgressBar(false); return; }
        if (!audioRes.ok) {
          const err = await audioRes.json().catch(() => ({}));
          showToast(extractErrorMessage(err, "ไม่สามารถโหลดไฟล์เสียงได้"), "error");
          _resetPresetPreviewBtnUI(presetId);
          setTopProgressBar(false);
          return;
        }
        const blob = await audioRes.blob();
        if (mySeq !== window._presetPreviewRequestSeq) { setTopProgressBar(false); return; }
        if (!blob || blob.size <= 500) {
          showToast("ไฟล์เสียงไม่สมบูรณ์หรือมีขนาดเล็กเกินไป", "error");
          _resetPresetPreviewBtnUI(presetId);
          setTopProgressBar(false);
          return;
        }
        audioUrl = URL.createObjectURL(blob);
        window._activePresetAudioBlobUrl = audioUrl;
      } catch (err) {
        setTopProgressBar(false);
        if (err && err.name === "AbortError") {
          _resetPresetPreviewBtnUI(presetId);
          return;
        }
        showToast("เกิดข้อผิดพลาดในการโหลดไฟล์เสียง", "error");
        _resetPresetPreviewBtnUI(presetId);
        return;
      } finally {
        if (window._presetPreviewLoadingId === presetId) {
          window._presetPreviewLoadingId = null;
        }
        if (window._presetPreviewAbortController === controller) {
          window._presetPreviewAbortController = null;
        }
      }
    }

    if (mySeq !== window._presetPreviewRequestSeq) {
      if (window._activePresetAudioBlobUrl) {
        try { URL.revokeObjectURL(window._activePresetAudioBlobUrl); } catch (_) {}
        window._activePresetAudioBlobUrl = null;
      }
      _resetPresetPreviewBtnUI(presetId);
      setTopProgressBar(false);
      return;
    }

    const audio = new Audio();
    audio.preload = "auto";
    audio.src = audioUrl;
    window._activePresetAudioPlayer = audio;
    window._activePresetAudioId = presetId;

    const resetUI = () => {
      setTopProgressBar(false);
      if (window._activePresetAudioId === presetId) {
        window._activePresetAudioPlayer = null;
        window._activePresetAudioId = null;
      }
      if (window._activePresetAudioBlobUrl) {
        try { URL.revokeObjectURL(window._activePresetAudioBlobUrl); } catch (_) {}
        window._activePresetAudioBlobUrl = null;
      }
      _resetPresetPreviewBtnUI(presetId);
    };

    audio.addEventListener("playing", () => {
      setTopProgressBar(false);
      if (btn) {
        btn.disabled = false;
        btn.style.opacity = "1";
        btn.style.cursor = "pointer";
        btn.style.background = "#FEE2E2";
        btn.style.color = "#DC2626";
        btn.style.borderColor = "#FECACA";
      }
      if (lbl) lbl.textContent = "หยุดฟัง";
    });
    audio.addEventListener("ended", resetUI);
    audio.addEventListener("error", () => {
      showToast("ไม่สามารถเล่นไฟล์เสียงได้", "error");
      resetUI();
    });

    audio.play().catch(err => {
      console.warn("Audio playback prevented:", err);
      resetUI();
    });
  }

  function togglePresetAudioPreview(presetId, event) {
    return playPresetInBrowser(presetId, event);
  }

  function testPresetOnPA(id, title) {
    if (window._paTestInFlight || appState.isBoardBroadcasting || isSystemLocked) {
      showToast("ระบบกำลังเตรียมหรือออกอากาศอยู่ กรุณารอให้จบรายการปัจจุบันก่อน", "warning");
      return;
    }
    const { pinName } = getRelayPinMeta();
    showSystemModal({
      type: "warning",
      title: "ยืนยันการส่งออกอากาศเสียงตามสาย",
      message: `คุณต้องการส่งออกอากาศเสียงตามสาย (เปิดรีเลย์ ${pinName}) สำหรับรายการ "${title}" ทันทีใช่หรือไม่?`,
      confirmText: "ออกอากาศทันที",
      cancelText: "ยกเลิก",
      onConfirm: async () => {
        if (window._paTestInFlight) return;
        window._paTestInFlight = true;
        try {
          await runWithLock("กำลังส่งสัญญาณเสียงออกอากาศตามสาย...", async () => {
            try {
              const res = await fetch("/api/broadcast/test-pa", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ preset_id: id })
              });
              if (res.ok) {
                showToast("ส่งออกอากาศผ่านบอร์ด PA สำเร็จ", "success");
              } else {
                const err = await res.json().catch(() => ({}));
                showToast(extractErrorMessage(err, "ไม่สามารถส่งออกอากาศได้"), "error");
              }
            } catch(e) {
              showToast("เกิดข้อผิดพลาดในการส่งออกอากาศ", "error");
            }
          });
        } finally {
          window._paTestInFlight = false;
        }
      }
    });
  }



  function handlePresetSearchInput() {

    filterPresetsList();

  }

  function clearPresetSearch() {

    const input = document.getElementById("presetSearchInput");

    if (input) {

      input.value = "";

    }

    filterPresetsList();

  }

  function filterPresetsList() {

    const input = document.getElementById("presetSearchInput");

    const rawVal = input ? input.value : "";

    const query = (rawVal || "").trim().toLowerCase();

    const clearBtn = document.getElementById("btnClearPresetSearch");

    if (clearBtn) {

      clearBtn.style.display = rawVal.length > 0 ? "inline-flex" : "none";

    }

    appState.presetVisibleLimit = PRESET_PAGE_STEP;
    renderPresetsList(appState.presets);

  }

  function openPresetModal(presetId = null) {
    const editIdInput = document.getElementById("presetEditId");
    const titleInput = document.getElementById("presetFormTitle");
    const textInput = document.getElementById("presetFormText");
    const voiceSelect = document.getElementById("presetFormVoice");
    const speedSelect = document.getElementById("presetFormSpeed");
    const chimeSelect = document.getElementById("presetFormChime");
    const repeatsSelect = document.getElementById("presetFormRepeats");
    const modalTitle = document.getElementById("presetModalTitleText");
    const orderBadge = document.getElementById("presetModalOrderBadge");
    const ttsFields = document.getElementById("presetModalTtsFields");
    const audioFileInfo = document.getElementById("presetModalAudioFileInfo");

    if (presetId) {
      const pIndex = (appState.presets || []).findIndex(x => x.id === presetId);
      const p = pIndex >= 0 ? (appState.presets || [])[pIndex] : (appState.presets || []).find(x => x.id === presetId);
      if (!p) return;
      const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");

      editIdInput.value = p.id;
      titleInput.value = p.title || "";
      textInput.value = p.text || "";
      voiceSelect.value = voiceKey(p.voice);
      if (speedSelect) speedSelect.value = speedKey(p.speed);
      chimeSelect.value = p.use_chime ? "1" : "0";
      repeatsSelect.value = String(p.repeats || 1);
      const outroSelect = document.getElementById("presetFormOutro");
      if (outroSelect) outroSelect.value = (p.use_outro !== 0 && p.use_outro !== false) ? "1" : "0";

      if (isAudio) {
        modalTitle.innerText = "แก้ไขชื่อไฟล์เสียงสำเร็จรูป";
        if (ttsFields) ttsFields.style.display = "none";
        if (audioFileInfo) audioFileInfo.style.display = "block";
      } else {
        modalTitle.innerText = "แก้ไขข้อความสำเร็จรูป";
        if (ttsFields) ttsFields.style.display = "flex";
        if (audioFileInfo) audioFileInfo.style.display = "none";
      }

      if (orderBadge) {
        const displayOrder = pIndex >= 0 ? (pIndex + 1) : p.id;
        orderBadge.style.display = "inline-flex";
        orderBadge.innerText = `ลำดับที่ #${displayOrder} • ID: ${p.id}`;
      }
    } else {
      editIdInput.value = "";
      titleInput.value = "";
      textInput.value = "";
      voiceSelect.value = voiceKey(lastSavedSystemSettings?.default_voice);
      if (speedSelect) speedSelect.value = lastSavedSystemSettings?.default_speed || "1.00x";
      chimeSelect.value = "1";
      repeatsSelect.value = "1";
      const outroSelectNew = document.getElementById("presetFormOutro");
      if (outroSelectNew) outroSelectNew.value = "1";

      modalTitle.innerText = "เพิ่มข้อความสำเร็จรูป";
      if (ttsFields) ttsFields.style.display = "flex";
      if (audioFileInfo) audioFileInfo.style.display = "none";

      if (orderBadge) {
        const nextOrder = (appState.presets || []).length + 1;
        orderBadge.style.display = "inline-flex";
        orderBadge.innerText = `รายการใหม่ ลำดับที่ #${nextOrder}`;
      }
    }

    document.getElementById("presetModalOverlay").classList.add("active");
  }

  function closePresetModal() {
    document.getElementById("presetModalOverlay").classList.remove("active");
    const orderBadge = document.getElementById("presetModalOrderBadge");
    if (orderBadge) orderBadge.style.display = "none";
  }

  async function submitPresetForm() {
    const editId = document.getElementById("presetEditId").value;
    const title = document.getElementById("presetFormTitle").value.trim();

    if (!title) {
      showToast("กรุณากรอกชื่อหัวข้อให้เรียบร้อย", "amber");
      return;
    }

    const p = editId ? (appState.presets || []).find(x => x.id === parseInt(editId, 10)) : null;
    const isAudio = p && (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");

    let payload = {};
    if (isAudio) {
      payload = { title: title };
    } else {
      const text = document.getElementById("presetFormText").value.trim();
      if (!text) {
        showToast("กรุณากรอกข้อความประกาศให้ครบถ้วน", "amber");
        return;
      }
      const voice = document.getElementById("presetFormVoice").value;
      const speed = document.getElementById("presetFormSpeed") ? document.getElementById("presetFormSpeed").value : "1.00x";
      const useChime = document.getElementById("presetFormChime").value === "1";
      const useOutro = document.getElementById("presetFormOutro") ? (document.getElementById("presetFormOutro").value === "1") : true;
      const repeats = parseInt(document.getElementById("presetFormRepeats").value, 10) || 1;

      payload = {
        title: title,
        text: text,
        voice: voice,
        speed: speed,
        use_chime: useChime,
        repeats: repeats,
        use_outro: useOutro
      };
    }

    await runWithLock("กำลังบันทึกข้อความสำเร็จรูป...", async () => {
      try {
        const url = editId ? `/api/presets/${editId}` : "/api/presets";
        const method = editId ? "PUT" : "POST";
        const res = await fetch(url, {
          method: method,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });

        if (res.ok) {
          closePresetModal();
          showToast(editId ? "แก้ไขข้อความสำเร็จรูปเรียบร้อยแล้ว" : "เพิ่มข้อความสำเร็จรูปเรียบร้อยแล้ว", "success");
          await loadPresetsList();
          renderStudioPresetChips();
        } else {
          const err = await res.json().catch(() => ({}));
          showToast(extractErrorMessage(err, "ไม่สามารถบันทึกข้อความสำเร็จรูปได้"), "error");
        }
      } catch (e) {
        showToast("เกิดข้อผิดพลาดในการบันทึกข้อความ", "error");
      }
    });
  }

  function confirmDeletePreset(presetId, title) {

    showSystemModal({

      type: "danger",

      title: "ยืนยันการลบข้อความสำเร็จรูป",

      message: `คุณต้องการลบข้อความสำเร็จรูป "${title}" ออกจากคลังใช่หรือไม่?`,

      confirmText: "ลบข้อความ",

      cancelText: "ยกเลิก",

      onConfirm: async () => {

        await runWithLock("กำลังลบข้อความสำเร็จรูป...", async () => {

          try {

            const res = await fetch(`/api/presets/${presetId}`, { method: "DELETE" });

            if (res.ok) {

              showToast("ลบข้อความสำเร็จรูปเรียบร้อยแล้ว", "success");

              await loadPresetsList();

              await loadStudioPresetChips();

            } else {

              const err = await res.json().catch(() => ({}));
              const msg = extractErrorMessage(err, "ไม่สามารถลบข้อความสำเร็จรูปได้");
              showSystemModal({
                type: "warning",
                title: "ไม่สามารถลบรายการได้",
                message: msg,
                confirmText: "เข้าใจแล้ว"
              });
              showToast(msg, "warning");

            }

          } catch (e) {

            showToast("ไม่สามารถลบข้อความสำเร็จรูปได้", "error");

          }

        });

      }

    });

  }

  function cancelStudioAudioMode(silent = false) {
    studioState.isAudioFileMode = false;
    studioState.activeAudioPresetId = null;
    const banner = document.getElementById("studioAudioFileBanner");
    const player = document.getElementById("studioAudioPlayer");
    const txtArea = document.getElementById("studioTextMessage");

    if (banner) banner.style.display = "none";
    if (player) {
      player.pause();
      player.removeAttribute("src");
    }
    if (txtArea) {
      txtArea.disabled = false;
      txtArea.placeholder = "";
      txtArea.style.background = "";
      txtArea.style.color = "";
    }
    onStudioTextInput();
    if (!silent) {
      showToast("ยกเลิกไฟล์เสียงแล้ว สลับกลับสู่โหมดพิมพ์ข้อความสังเคราะห์", "info");
    }
  }

  async function applyPresetToStudio(presetId) {
    const p = (appState.presets || []).find(x => x.id === presetId);
    if (!p) return;

    await switchMainTab("studio");

    document.getElementById("schedTitleInput").value = p.title || "";

    const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
    if (isAudio) {
      studioState.isAudioFileMode = true;
      studioState.activeAudioPresetId = p.id;
      const banner = document.getElementById("studioAudioFileBanner");
      const nameEl = document.getElementById("studioAudioFileName");
      const durBadge = document.getElementById("studioAudioDurationBadge");
      const player = document.getElementById("studioAudioPlayer");
      const txtArea = document.getElementById("studioTextMessage");
      const txtStats = document.getElementById("studioTextStats");

      const durMin = Math.floor((p.duration || 0) / 60);
      const durSec = Math.floor((p.duration || 0) % 60);
      const durStr = `${String(durMin).padStart(2, '0')}:${String(durSec).padStart(2, '0')}`;

      if (banner) banner.style.display = "block";
      if (nameEl) nameEl.textContent = `ชื่อไฟล์: ${p.title}`;
      if (durBadge) durBadge.textContent = `ความยาว: ${durStr} นาที (${(p.duration || 0).toFixed(1)}s)`;
      if (player) {
        player.src = `/api/presets/${p.id}/audio?t=${Date.now()}`;
        player.load();
      }
      if (txtArea) {
        txtArea.value = "";
        txtArea.placeholder = `[กำลังใช้งานไฟล์เสียงสำเร็จรูป: ${p.title}] กดปุ่ม 'ยกเลิกไฟล์เสียง' ด้านบนหากต้องการกลับมาพิมพ์ข้อความสังเคราะห์เสียง`;
        txtArea.disabled = true;
        txtArea.style.background = "#F1F5F9";
        txtArea.style.color = "#64748B";
      }
      if (txtStats) {
        txtStats.textContent = `ไฟล์เสียงพร้อมใช้งาน | ความยาว ${durStr} นาที (${(p.duration || 0).toFixed(1)}s)`;
      }
    } else {
      cancelStudioAudioMode(true);
      document.getElementById("studioTextMessage").value = p.text || "";
    }

    setStudioVoice(p.voice || "female");
    setStudioSpeed(speedKey(p.speed));
    setStudioChime(p.use_chime !== false);
    setStudioRepeats(p.repeats || 1);
    setStudioOutro(p.use_outro !== false && p.use_outro !== 0);

    const curH = document.getElementById("schedHourSelect") ? document.getElementById("schedHourSelect").value : "08";
    const curM = document.getElementById("schedMinuteSelect") ? document.getElementById("schedMinuteSelect").value : "00";
    const { hour, minute } = parseTimeParts(p.time || p.scheduled_time || `${curH}:${curM}`);

    const hEl = document.getElementById("schedHourSelect");
    const mEl = document.getElementById("schedMinuteSelect");
    if (hEl) hEl.value = hour;
    if (mEl) mEl.value = minute;

    onStudioTextInput();
    onTimeSelectChange();
    updatePreSaveSummary();
    showToast(`โหลด${isAudio ? 'ไฟล์เสียง' : 'ข้อความ'} "${p.title}" เข้าสตูดิโอเรียบร้อยแล้ว`, "success");
  }
  const STUDIO_RECENT_KEY = "ptc_studio_recent_presets";
  const STUDIO_QUICK_LIMIT = 7;

  function getRecentPresetIds() {
    try {
      const raw = localStorage.getItem(STUDIO_RECENT_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
      return [];
    }
  }

  function recordRecentPresetId(presetId) {
    try {
      const idNum = Number(presetId);
      const list = getRecentPresetIds().filter(x => Number(x) !== idNum);
      list.unshift(idNum);
      localStorage.setItem(STUDIO_RECENT_KEY, JSON.stringify(list.slice(0, 12)));
    } catch (e) {}
  }

  function getActiveStudioPresets() {
    return (appState.presets || []).filter(p =>
      p.is_enabled === 1 || p.is_enabled === true || p.is_enabled === "1" || p.is_enabled === undefined || p.is_enabled === null
    );
  }

  function getStudioQuickPresets(activePresets) {
    if (activePresets.length <= STUDIO_QUICK_LIMIT) return activePresets;
    const recentIds = getRecentPresetIds();
    const byId = new Map(activePresets.map(p => [Number(p.id), p]));
    const picked = [];
    const seen = new Set();
    recentIds.forEach(rid => {
      const item = byId.get(Number(rid));
      if (item && !seen.has(item.id) && picked.length < STUDIO_QUICK_LIMIT) {
        picked.push(item);
        seen.add(item.id);
      }
    });
    for (const p of activePresets) {
      if (picked.length >= STUDIO_QUICK_LIMIT) break;
      if (!seen.has(p.id)) {
        picked.push(p);
        seen.add(p.id);
      }
    }
    return picked;
  }

  function ensureStudioPickerBackdrop() {
    let bd = document.getElementById("studioPickerBackdrop");
    if (!bd) {
      bd = document.createElement("div");
      bd.id = "studioPickerBackdrop";
      bd.className = "studio-picker-backdrop";
      bd.onclick = () => toggleStudioPresetPicker(false);
      document.body.appendChild(bd);
    }
    return bd;
  }

  function renderStudioPickerItems() {
    const listEl = document.getElementById("studioPickerList");
    if (!listEl) return;

    const activePresets = getActiveStudioPresets();
    const typeFilter = appState.studioPickerType || "all";
    const q = (appState.studioPickerQuery || "").trim().toLowerCase();

    const filtered = activePresets.filter(p => {
      const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
      if (typeFilter === "audio" && !isAudio) return false;
      if (typeFilter === "tts" && isAudio) return false;
      if (q) {
        const cleanQ = q.startsWith("#") ? q.slice(1) : q;
        const hit = (p.title && p.title.toLowerCase().includes(q))
          || (p.text && p.text.toLowerCase().includes(q))
          || (cleanQ && String(p.id).includes(cleanQ));
        if (!hit) return false;
      }
      return true;
    });

    if (filtered.length === 0) {
      listEl.innerHTML = `<div style="text-align:center; padding:24px 12px; font-size:12.5px; color:var(--text-muted);">ไม่พบรายการที่ตรงกับคำค้นหา</div>`;
      return;
    }

    listEl.innerHTML = filtered.map(p => {
      const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
      const iconBg = isAudio ? "#EFF6FF" : "#FDF2F4";
      const iconColor = isAudio ? "#1D4ED8" : "#800020";
      const iconSvg = isAudio
        ? `<svg class="icon icon-xs" style="width:13px; height:13px;" viewBox="0 0 24 24"><path d="M9 18V5l12-2v13"></path><circle cx="6" cy="18" r="3"></circle><circle cx="18" cy="16" r="3"></circle></svg>`
        : `<svg class="icon icon-xs" style="width:13px; height:13px;" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>`;
      const sub = isAudio ? `ไฟล์เสียง (${(p.duration || 0).toFixed(1)}s)` : (p.text || "");
      return `
        <button type="button" class="studio-picker-item" onclick="selectPresetFromPicker(${p.id})">
          <span class="studio-picker-item-icon" style="background:${iconBg}; color:${iconColor};">${iconSvg}</span>
          <span class="studio-picker-item-body">
            <div class="studio-picker-item-title"><span class="tabular-nums" style="display:inline-block; font-size:10.5px; font-weight:700; color:#800020; background:#FDF2F4; border:1px solid #FECDD3; border-radius:4px; padding:0 5px; margin-right:6px; vertical-align:middle;">#${p.id}</span>${escapeHtml(p.title)}</div>
            <div class="studio-picker-item-sub">${escapeHtml(sub)}</div>
          </span>
        </button>
      `;
    }).join("");
  }

  function setStudioPickerTypeFilter(type) {
    appState.studioPickerType = type || "all";
    ["all", "tts", "audio"].forEach(k => {
      const btn = document.getElementById(`studioPickerTab_${k}`);
      if (btn) btn.classList.toggle("active", k === appState.studioPickerType);
    });
    renderStudioPickerItems();
  }

  function filterStudioPresetPicker() {
    const inp = document.getElementById("studioPickerSearchInput");
    appState.studioPickerQuery = inp ? inp.value : "";
    renderStudioPickerItems();
  }

  function toggleStudioPresetPicker(forceState) {
    const pop = document.getElementById("studioPresetPickerPopover");
    if (!pop) return;
    const nextOpen = (typeof forceState === "boolean") ? forceState : !appState.studioPickerOpen;
    appState.studioPickerOpen = nextOpen;
    pop.classList.toggle("open", nextOpen);
    const bd = ensureStudioPickerBackdrop();
    bd.classList.toggle("open", nextOpen && window.innerWidth <= 767);
    if (nextOpen) {
      renderStudioPickerItems();
      const inp = document.getElementById("studioPickerSearchInput");
      if (inp) setTimeout(() => inp.focus(), 30);
    }
  }

  function selectPresetFromPicker(presetId) {
    toggleStudioPresetPicker(false);
    recordRecentPresetId(presetId);
    applyPresetToStudio(presetId);
    renderStudioPresetChips();
  }

  function renderStudioPresetChips() {
    const container = document.getElementById("studioPresetChipsContainer");
    if (!container) return;

    const activePresets = getActiveStudioPresets();
    let html = `<span style="font-size:11.5px; font-weight:600; color:var(--text-muted); margin-right:2px; white-space:nowrap; flex-shrink:0;">สำเร็จรูป:</span>`;

    if (activePresets.length === 0) {
      html += ` <span style="font-size:11.5px; color:var(--text-muted); font-style:italic;">(ไม่มีรายการที่เปิดใช้งาน)</span>`;
    } else {
      const quickPresets = getStudioQuickPresets(activePresets);
      html += `<div class="studio-quick-scroll">`;
      quickPresets.forEach(p => {
        const isAudio = (p.is_audio_file === 1 || p.is_audio_file === true || p.is_audio_file === "1");
        if (isAudio) {
          html += `<button type="button" class="btn btn-secondary btn-sm studio-chip" onclick="selectPresetFromPicker(${p.id})" style="border-color:#93C5FD; background:#EFF6FF; color:#1D4ED8; font-weight:600; display:inline-flex; align-items:center; gap:4px;"><svg class="icon icon-xs" style="width:11px; height:11px;" viewBox="0 0 24 24"><path d="M9 18V5l12-2v13"></path><circle cx="6" cy="18" r="3"></circle><circle cx="18" cy="16" r="3"></circle></svg>${escapeHtml(p.title)}</button>`;
        } else {
          html += `<button type="button" class="btn btn-secondary btn-sm studio-chip" onclick="selectPresetFromPicker(${p.id})">${escapeHtml(p.title)}</button>`;
        }
      });
      html += `</div>`;

      if (activePresets.length > STUDIO_QUICK_LIMIT) {
        html += `
          <div class="studio-picker-wrap">
            <button type="button" class="studio-picker-trigger" id="btnOpenStudioPresetPicker" onclick="toggleStudioPresetPicker()">เลือกจากคลัง (${activePresets.length})</button>
            <div class="studio-picker-popover" id="studioPresetPickerPopover">
              <div class="studio-picker-head">
                <div style="display:flex; justify-content:space-between; align-items:center;">
                  <span style="font-size:12.5px; font-weight:700; color:var(--text-primary);">คลังข้อความ/เสียงสำเร็จรูป (${activePresets.length})</span>
                  <button type="button" onclick="toggleStudioPresetPicker(false)" style="border:none; background:transparent; color:#64748B; cursor:pointer; font-size:16px; line-height:1;">&times;</button>
                </div>
                <div class="studio-picker-search-row">
                  <svg class="icon" style="position:absolute; left:9px; width:14px; height:14px; color:#94A3B8; pointer-events:none;" viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>
                  <input type="text" id="studioPickerSearchInput" placeholder="ค้นหาชื่อหรือข้อความ..." value="${escapeHtml(appState.studioPickerQuery || "")}" oninput="filterStudioPresetPicker()">
                </div>
                <div class="studio-picker-tabs">
                  <button type="button" class="studio-picker-tab ${(appState.studioPickerType || "all") === "all" ? "active" : ""}" id="studioPickerTab_all" onclick="setStudioPickerTypeFilter('all')">ทั้งหมด</button>
                  <button type="button" class="studio-picker-tab ${appState.studioPickerType === "tts" ? "active" : ""}" id="studioPickerTab_tts" onclick="setStudioPickerTypeFilter('tts')">ข้อความ TTS</button>
                  <button type="button" class="studio-picker-tab ${appState.studioPickerType === "audio" ? "active" : ""}" id="studioPickerTab_audio" onclick="setStudioPickerTypeFilter('audio')">ไฟล์เสียง</button>
                </div>
              </div>
              <div class="studio-picker-list" id="studioPickerList"></div>
            </div>
          </div>
        `;
      }
    }

    container.innerHTML = html;
    if (appState.studioPickerOpen) {
      const pop = document.getElementById("studioPresetPickerPopover");
      if (pop) {
        pop.classList.add("open");
        renderStudioPickerItems();
      }
    }
  }

  document.addEventListener("click", (e) => {
    if (!appState.studioPickerOpen) return;
    const wrap = e.target.closest(".studio-picker-wrap");
    if (!wrap) toggleStudioPresetPicker(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && appState.studioPickerOpen) toggleStudioPresetPicker(false);
  });

  async function loadStudioPresetChips() {
    try {
      const res = await fetch("/api/presets");
      if (!res.ok) return;
      appState.presets = await res.json();
      renderStudioPresetChips();
    } catch (e) {}
  }

  function saveCurrentTextAsPreset() {

    const text = (document.getElementById("studioTextMessage").value || "").trim();

    if (!text) {

      showToast("กรุณาพิมพ์ข้อความประกาศในสตูดิโอก่อนบันทึกเข้าคลัง", "amber");

      return;

    }

    const title = (document.getElementById("schedTitleInput").value || "").trim();

    openPresetModal();

    document.getElementById("presetFormTitle").value = title;

    document.getElementById("presetFormText").value = text;

    document.getElementById("presetFormVoice").value = voiceKey(studioState.voice);
    const speedInput = document.getElementById("presetFormSpeed");
    if (speedInput) speedInput.value = studioState.speed || "1.00x";
    document.getElementById("presetFormChime").value = studioState.useChime ? "1" : "0";

    document.getElementById("presetFormRepeats").value = String(studioState.repeats || 1);

  }

