  // --- Tab 2: Studio & Broadcast System Controller ---

  
  function resetStudioPreviewAudio() {
    const player = document.getElementById("audioPreviewPlayer");
    if (player) {
      player.pause();
      player.currentTime = 0;
      player.removeAttribute("src");
      player.load();
      player.style.display = "none";
    }
    if (window._previewAudioSource) {
      try { window._previewAudioSource.stop(); } catch (_) {}
    }
    if (appState.previewAudioUrl) {
      try {
        URL.revokeObjectURL(appState.previewAudioUrl);
      } catch (_) {}
      appState.previewAudioUrl = null;
    }
    const statusLbl = document.getElementById("previewStatusLabel");
    if (statusLbl) statusLbl.innerText = "ยังไม่ได้ทดสอบฟังเสียง (กดปุ่มด้านล่างเพื่อสร้างเสียงตัวอย่าง)";
  }

  function selectVoice(voice) {
    const isMale = (voice === "male" || voice === "man" || voice === "ชาย" || voice === "th-TH-NiwatNeural");
    const normalizedVoice = isMale ? "th-TH-NiwatNeural" : "th-TH-PremwadeeNeural";
    studioState.voice = normalizedVoice;
    const vEl = document.getElementById("studioVoiceSelect");
    if (vEl) vEl.value = normalizedVoice;
    const cf = document.getElementById("voiceCardFemale");
    const cm = document.getElementById("voiceCardMale");
    if (cf) cf.classList.toggle("active", !isMale);
    if (cm) cm.classList.toggle("active", isMale);

    resetStudioPreviewAudio();
  }

  function selectSpeed(speed) {
    const valid = ["0.92x", "1.00x", "1.20x"];
    const chosen = valid.includes(String(speed || "")) ? String(speed) : (studioState.speed || "1.00x");
    studioState.speed = chosen;
    const sEl = document.getElementById("studioSpeedSelect");
    if (sEl) sEl.value = chosen;
    resetStudioPreviewAudio();
    onStudioTextInput();
  }

  // --- Studio UI Setter Helpers ---

  function setStudioVoice(voice) {

    selectVoice(voice);

  }

  function setStudioSpeed(speed) {

    selectSpeed(speed);

  }

  function setStudioChime(useChime) {

    const chk = document.getElementById("studioChimeToggle");

    if (chk) {

      chk.checked = !!useChime;

      onChimeToggleChange();

    }

  }

  function setStudioRepeats(repeats) {

    selectRepeats(parseInt(repeats, 10) || 1);

  }

  function setStudioPattern(pat) {

    selectPattern(pat);

  }

  function setStudioRetention(val) {
    if (!window.studioState) window.studioState = {};
    window.studioState.retention = val;
    const btnNone = document.getElementById("btnRetNone");
    const btnWeek = document.getElementById("btnRetWeek");
    const btnMonth = document.getElementById("btnRetMonth");
    [btnNone, btnWeek, btnMonth].forEach(b => {
      if (!b) return;
      b.classList.remove("active");
      b.style.background = "#F8FAFC";
      b.style.color = "#0F172A";
      b.style.borderColor = "#CBD5E1";
    });
    const target = val === "1_week" ? btnWeek : (val === "1_month" ? btnMonth : btnNone);
    if (target) {
      target.classList.add("active");
      target.style.background = "#8B0016";
      target.style.color = "#FFF";
      target.style.borderColor = "#740717";
    }
  }

  async function testStudioBroadcastPA() {
    if (appState.isBoardBroadcasting || isSystemLocked) {
      showToast("ระบบกำลังเตรียมหรือออกอากาศอยู่ กรุณารอให้จบรายการปัจจุบันก่อน", "warning");
      return;
    }
    const text = (document.getElementById("studioTextMessage")?.value || "").trim();
    if (!text && !studioState.isAudioFileMode) {
      showToast("กรุณากรอกข้อความประกาศก่อนทดสอบออกอากาศ", "amber");
      return;
    }
    const { pinName } = getRelayPinMeta();
    showSystemModal({
      type: "warning",
      title: "ยืนยันการทดสอบออกเสียงตามสาย",
      message: `คุณต้องการเปิดรีเลย์ ${pinName} และส่งสัญญาณเสียงออกอากาศตามสายจริงใช่หรือไม่?`,
      confirmText: "ทดสอบออกอากาศ",
      cancelText: "ยกเลิก",
      onConfirm: async () => {
        await runWithLock(`กำลังทดสอบออกเสียงตามสาย (รีเลย์ ${pinName} ทำงาน)...`, async () => {
          try {
            const payload = {
              text: studioState.isAudioFileMode ? "" : text,
              preset_id: studioState.isAudioFileMode ? studioState.activeAudioPresetId : null,
              voice: studioState.voice || "female",
              speed: studioState.speed || "1.00x",
              use_chime: studioState.useChime !== false,
              repeats: studioState.repeats || 1,
              use_outro: (studioState.useOutro !== false)
            };
            const res = await fetch("/api/broadcast/test-pa", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload)
            });
            if (res.ok) {
              showToast(`ทดสอบเสียงตามสาย PA สำเร็จ (รีเลย์ ${pinName} ตัดกลับสถานะปกติ)`, "success");
            } else {
              const err = await res.json().catch(() => ({}));
              showToast(extractErrorMessage(err, "ไม่สามารถทดสอบเสียงตามสายได้"), "error");
            }
          } catch(e) {
            showToast("เกิดข้อผิดพลาดในการทดสอบเสียงตามสาย", "error");
          }
        });
      }
    });
  }

  function cancelEditSchedule() {

    studioState.editingScheduleId = null;

    const banner = document.getElementById("studioEditingBanner");

    if (banner) banner.style.display = "none";

    // ล้างโหมดไฟล์เสียง (ถ้ามีการแนบไฟล์เสียงไว้)
    if (typeof cancelStudioAudioMode === "function") {
      try { cancelStudioAudioMode(); } catch (_) {}
    }

    // ล้างข้อความประกาศและชื่อหัวข้อประกาศ
    const textEl = document.getElementById("studioTextMessage");
    if (textEl) textEl.value = "";
    const titleEl = document.getElementById("schedTitleInput");
    if (titleEl) titleEl.value = "";

    // รีเซ็ตเวลา รูปแบบทำซ้ำ วันที่ และจำนวนรอบกลับค่าเริ่มต้น
    const hSel = document.getElementById("schedHourSelect");
    const mSel = document.getElementById("schedMinuteSelect");
    const tInp = document.getElementById("schedTimeInput");
    if (hSel) hSel.value = "08";
    if (mSel) mSel.value = "00";
    if (tInp) tInp.value = "08:00";

    const dateInp = document.getElementById("schedSpecificDateInput");
    if (dateInp) dateInp.value = "";
    if (typeof selectPattern === "function") selectPattern("daily");
    if (typeof selectRepeats === "function") selectRepeats(1);
    if (typeof resetStudioPreviewAudio === "function") resetStudioPreviewAudio();

    const saveBtn = document.getElementById("btnSaveSchedule");

    if (saveBtn) {

      saveBtn.innerHTML = `

        <svg class="icon icon-sm" viewBox="0 0 24 24"><line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line></svg>

        <span>บันทึกลงตารางประกาศ</span>

      `;

    }

    setScheduleAutoDisableDays(7);
    const profSel = document.getElementById("schedProfileSelect");
    if (profSel) profSel.value = window.__activeScheduleProfile || "ตารางเรียนปกติ";
    if (typeof setSelectedScheduleTargetNodes === "function") setSelectedScheduleTargetNodes(null);
    if (typeof updateStudioTextStats === "function") updateStudioTextStats();
    updatePreSaveSummary();
    if (typeof showToast === "function") {
      showToast("ยกเลิกการแก้ไขและล้างข้อมูลเรียบร้อยแล้ว", "info");
    }

  }

  function onChimeToggleChange() {
    const chk = document.getElementById("studioChimeToggle");
    const isChecked = chk ? chk.checked : true;
    studioState.useChime = isChecked;
    const cEl = document.getElementById("studioChimeSelect");
    if (cEl) cEl.value = String(isChecked);
    const titleEl = document.getElementById("chimeStatusTitle");
    if (titleEl) titleEl.innerText = isChecked ? "เปิดเสียงกริ่งนำ" : "ปิดเสียงกริ่งนำ";
    resetStudioPreviewAudio();
    updateStudioTextStats();
  }

  function onOutroToggleChange() {
    const chk = document.getElementById("studioOutroToggle");
    const isChecked = chk ? chk.checked : true;
    studioState.useOutro = isChecked;
    const titleEl = document.getElementById("outroStatusTitle");
    if (titleEl) titleEl.innerText = isChecked ? "เปิดเสียงกริ่งปิดท้าย" : "ปิดเสียงกริ่งปิดท้าย";
    resetStudioPreviewAudio();
    updateStudioTextStats();
  }

  function setStudioOutro(useOutro) {
    const chk = document.getElementById("studioOutroToggle");
    if (chk) {
      chk.checked = !!useOutro;
      onOutroToggleChange();
    }
  }

  function selectRepeats(num) {
    studioState.repeats = num;
    const rEl = document.getElementById("studioRepeatsSelect");
    if (rEl) rEl.value = String(num);
    const r1 = document.getElementById("repeatBtn-1");
    const r2 = document.getElementById("repeatBtn-2");
    const r3 = document.getElementById("repeatBtn-3");
    if (r1) r1.classList.toggle("active", num === 1);
    if (r2) r2.classList.toggle("active", num === 2);
    if (r3) r3.classList.toggle("active", num === 3);
    resetStudioPreviewAudio();
    updateStudioTextStats();
  }

  function selectPattern(pat) {

    studioState.repeatPattern = pat;

    const pEl = document.getElementById("schedPatternSelect");

    if (pEl) pEl.value = pat;

    const ids = ["daily", "weekdays", "weekends", "once"];

    ids.forEach(id => {

      const el = document.getElementById("chipPattern-" + id);

      if (el) el.classList.toggle("active", id === pat);

    });

    const dateGroup = document.getElementById("schedSpecificDateGroup");

    if (dateGroup) {

      if (pat === "once") {

        dateGroup.style.display = "flex";

        const dateInput = document.getElementById("schedSpecificDateInput");

        const _nd = new Date();
        const todayStr = `${_nd.getFullYear()}-${String(_nd.getMonth() + 1).padStart(2, "0")}-${String(_nd.getDate()).padStart(2, "0")}`;

        if (dateInput) {

          dateInput.min = todayStr;

          if (!dateInput.value || dateInput.value < todayStr) {

            dateInput.value = todayStr;

          }

        }

      } else {

        dateGroup.style.display = "none";

      }

    }

    updatePreSaveSummary();

  }

  function onTimeSelectChange() {

    const hEl = document.getElementById("schedHourSelect");

    const mEl = document.getElementById("schedMinuteSelect");

    const rawH = hEl ? hEl.value : "08";

    const rawM = mEl ? mEl.value : "00";

    const { hour, minute } = parseTimeParts(`${rawH}:${rawM}`);

    if (hEl && hEl.value !== hour) hEl.value = hour;

    if (mEl && mEl.value !== minute) mEl.value = minute;

    const tEl = document.getElementById("schedTimeInput");

    if (tEl) tEl.value = `${hour}:${minute}`;

    updatePreSaveSummary();

  }

  let _studioHasGuardError = false;

  function applySuggestedTime(timeStr) {

    const { hour, minute } = parseTimeParts(timeStr);

    const hEl = document.getElementById("schedHourSelect");

    const mEl = document.getElementById("schedMinuteSelect");

    if (hEl) hEl.value = hour;

    if (mEl) mEl.value = minute;

    onTimeSelectChange();

    showToast(`ขยับเวลาเป็น ${hour}:${minute} น. เรียบร้อยแล้ว`, "success");

  }

  function updatePreSaveSummary() {

    const boxEl = document.getElementById("preSaveSummaryBox");

    const hEl = document.getElementById("schedHourSelect");

    const mEl = document.getElementById("schedMinuteSelect");

    const btnSave = document.getElementById("btnSaveSchedule");

    if (!boxEl || !hEl || !mEl) return;

    const rawHStr = hEl.value;

    const rawMStr = mEl.value;

    const parsed = parseTimeParts(`${rawHStr}:${rawMStr}`);

    let rawH = parseInt(parsed.hour, 10);

    let rawM = parseInt(parsed.minute, 10);

    if (Number.isNaN(rawH) || rawH < 0 || rawH > 23) rawH = 0;

    if (Number.isNaN(rawM) || rawM < 0 || rawM > 59) rawM = 0;

    const h = rawH;

    const m = rawM;

    const pad = n => String(Number.isNaN(n) ? "00" : n).padStart(2, "0");

    let prewarmM = m - 1;

    let prewarmH = h;

    if (prewarmM < 0) {

      prewarmM = 59;

      prewarmH = (h - 1 + 24) % 24;

    }

    const pat = studioState.repeatPattern;

    const now = new Date();

    const todayTarget = new Date(now.getFullYear(), now.getMonth(), now.getDate(), h, m, 0);

    const isPastToday = todayTarget <= now;

    _studioHasGuardError = false;

    // 1. Past-Time Guard Check

    if (pat === "once") {

      const dateInput = document.getElementById("schedSpecificDateInput");

      const dateVal = dateInput ? dateInput.value : "";

      if (!dateVal) {

        boxEl.className = "pre-save-box warning";

        boxEl.innerHTML = `

          <svg class="icon icon-sm" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>

          <div class="pre-save-box-text" style="font-weight:600;">กรุณาระบุวันที่ต้องการประกาศ</div>

        `;

        _studioHasGuardError = true;

        if (btnSave) {

          btnSave.disabled = true;

          btnSave.style.opacity = "0.55";

          btnSave.style.cursor = "not-allowed";

        }

        return;

      }

      const [y, mon, d] = dateVal.split("-").map(v => parseInt(v, 10));

      const targetDt = new Date(y, mon - 1, d, h, m, 0);

      if (targetDt.getTime() < now.getTime() + 120000) {

        boxEl.className = "pre-save-box warning";

        boxEl.innerHTML = `

          <svg class="icon icon-sm" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>

          <div class="pre-save-box-text" style="font-weight:600;">ไม่สามารถตั้งเวลาในอดีตได้ (เวลาที่เลือกผ่านไปแล้ว)</div>

        `;

        _studioHasGuardError = true;

        if (btnSave) {

          btnSave.disabled = true;

          btnSave.style.opacity = "0.55";

          btnSave.style.cursor = "not-allowed";

        }

        return;

      }

    }

    // 2. Chaining / Conflict Check against appState.allSchedules
    let patDesc = "ทุกวัน";
    if (pat === "daily") {
      patDesc = isPastToday ? "เริ่มรอบถัดไปวันพรุ่งนี้" : "ทุกวัน";
    } else if (pat === "weekdays") {
      patDesc = isPastToday ? "เริ่มรอบถัดไปวันพรุ่งนี้" : "จันทร์ - ศุกร์";
    } else if (pat === "weekends") {
      patDesc = isPastToday ? "เริ่มรอบถัดไปวันพรุ่งนี้" : "เสาร์ - อาทิตย์";
    } else if (pat === "once") {
      const dateInput = document.getElementById("schedSpecificDateInput");
      const dateVal = dateInput ? dateInput.value : "";
      if (dateVal) {
        const thaiMonthsShort = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."];
        const [y, mon, d] = dateVal.split("-").map(v => parseInt(v, 10));
        patDesc = `${d} ${thaiMonthsShort[mon - 1] || ""} ${y + 543}`;
      } else {
        patDesc = "ระบุวันที่";
      }
    }

    const schedules = appState.allSchedules || [];
    const editingId = studioState.editingScheduleId;
    const curTotalMins = h * 60 + m;
    let slotSchedules = [];

    for (const s of schedules) {
      if (editingId && s.id === editingId) continue;
      if (s.is_enabled === 0) continue;
      let sH = null, sM = null;
      if (s.scheduled_time) {
        const sParsed = parseTimeParts(s.scheduled_time);
        sH = parseInt(sParsed.hour, 10);
        sM = parseInt(sParsed.minute, 10);
      }
      if (sH === null || Number.isNaN(sH) || sM === null || Number.isNaN(sM)) continue;
      const sPat = s.repeat_pattern || s.recurrence || "daily";
      let dayOverlaps = false;
      if (pat === "daily" || sPat === "daily") {
        dayOverlaps = true;
      } else if (pat === "weekdays" && sPat === "weekdays") {
        dayOverlaps = true;
      } else if (pat === "weekends" && sPat === "weekends") {
        dayOverlaps = true;
      } else if (pat === "once" && sPat === "once") {
        const d1 = document.getElementById("schedSpecificDateInput") ? document.getElementById("schedSpecificDateInput").value : "";
        const d2 = s.specific_date || s.target_date || (s.scheduled_time ? s.scheduled_time.split("T")[0] : "");
        dayOverlaps = (d1 && d2 && d1 === d2);
      } else if (pat === "once") {
        const d1 = document.getElementById("schedSpecificDateInput") ? document.getElementById("schedSpecificDateInput").value : "";
        if (d1) {
          const dayOfWeek = new Date(d1 + "T00:00:00").getDay();
          if (sPat === "weekdays") dayOverlaps = (dayOfWeek >= 1 && dayOfWeek <= 5);
          else if (sPat === "weekends") dayOverlaps = (dayOfWeek === 0 || dayOfWeek === 6);
        }
      } else if (sPat === "once") {
        const d2 = s.specific_date || s.target_date || (s.scheduled_time ? s.scheduled_time.split("T")[0] : "");
        if (d2) {
          const dayOfWeek = new Date(d2 + "T00:00:00").getDay();
          if (pat === "weekdays") dayOverlaps = (dayOfWeek >= 1 && dayOfWeek <= 5);
          else if (pat === "weekends") dayOverlaps = (dayOfWeek === 0 || dayOfWeek === 6);
        }
      }
      if (!dayOverlaps) continue;

      const sTotalMins = sH * 60 + sM;
      if (Math.abs(curTotalMins - sTotalMins) < 2) {
        slotSchedules.push({ ...s, sH, sM, sTotalMins });
      }
    }

    if (slotSchedules.length > 0) {
      slotSchedules.sort((a, b) => {
        const qA = a.queue_order || 1;
        const qB = b.queue_order || 1;
        if (qA !== qB) return qA - qB;
        return (a.id || 0) - (b.id || 0);
      });

      const firstItem = slotSchedules[0];
      const conflictTotalMins = firstItem.sTotalMins;
      const cTitle = firstItem.title || "รายการประกาศ";
      const cH = Math.floor(conflictTotalMins / 60) % 24;
      const cM = conflictTotalMins % 60;
      const confTimeStr = `${pad(cH)}:${pad(cM)}`;
      const confDurSec = Math.round(parseFloat(firstItem.audio_duration || firstItem.duration_sec || 15));

      // Prewarm lamp time based on the first item in the queue
      let firstPrewarmM = cM - 1;
      let firstPrewarmH = cH;
      if (firstPrewarmM < 0) {
        firstPrewarmM = 59;
        firstPrewarmH = (cH - 1 + 24) % 24;
      }
      const firstPrewarmTimeStr = `${pad(firstPrewarmH)}:${pad(firstPrewarmM)}`;

      // Calculate estimated actual start time for this chained announcement
      let cumulativeSec = cH * 3600 + cM * 60;
      slotSchedules.forEach((item) => {
        const itemDur = Math.round(parseFloat(item.audio_duration || item.duration_sec || 15));
        cumulativeSec += itemDur + 2.0; // 2.0s transition gap
      });
      cumulativeSec = ((Math.round(cumulativeSec) % 86400) + 86400) % 86400;
      const estH = Math.floor(cumulativeSec / 3600);
      const estM = Math.floor((cumulativeSec % 3600) / 60);
      const estS = cumulativeSec % 60;
      const estStartStr = `${pad(estH)}:${pad(estM)}:${pad(estS)}`;
      const nextQueueNum = slotSchedules.length + 1;

      boxEl.className = "pre-save-box chaining";
      boxEl.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:6px; width:100%; text-align:left;">
          <div style="display:flex; align-items:flex-start; gap:8px;">
            <svg class="icon icon-sm" style="color:#059669; flex-shrink:0; margin-top:2px;" viewBox="0 0 24 24"><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"></path><rect x="8" y="2" width="8" height="4" rx="1" ry="1"></rect><path d="M9 14l2 2 4-4"></path></svg>
            <div style="font-weight:600; line-height:1.45; color:#065f46; font-size:12.5px;">
              จัดคิวพูดต่อเนื่องอัตโนมัติ: มีรายการ "${escapeHtml(cTitle)}" เวลา ${confTimeStr} น. (ยาว ~${confDurSec} วิ) ระบบจะให้ประกาศนี้พูดต่อทันทีหลังจบรายการแรก (เริ่มประมาณ ${estStartStr} น.) โดยเปิดไฟลำโพงต่อเนื่อง
            </div>
          </div>
          <div style="display:flex; align-items:center; gap:8px; font-size:11.5px; color:#047857; padding-left:22px; flex-wrap:wrap;">
            <span>เปิดไฟลำโพง: <strong class="tabular-nums" style="color:#065f46;">${firstPrewarmTimeStr} น.</strong> (ตามรายการแรกในคิว)</span>
            <span>•</span>
            <span>คิวที่ ${nextQueueNum}</span>
            <span>•</span>
            <span>(${patDesc})</span>
          </div>
        </div>
      `;

      _studioHasGuardError = false;
      validateStudioReadiness();
      return;
    }

    // 3. Normal 1-Line Summary
    boxEl.className = "pre-save-box";
    boxEl.innerHTML = `
      <svg class="icon icon-sm" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline></svg>
      <div class="pre-save-box-text" id="preSaveSummaryText">
        เปิดไฟลำโพง <strong class="tabular-nums">${pad(prewarmH)}:${pad(prewarmM)} น.</strong> • เริ่มประกาศ <strong class="tabular-nums">${pad(h)}:${pad(m)} น.</strong> (${patDesc})
      </div>
    `;

    validateStudioReadiness();

  }

  function onStudioTextInput() {
    if (appState.previewAudioUrl) {
      resetStudioPreviewAudio();
    }
    updateStudioTextStats();
    validateStudioReadiness();
  }

  function updateStudioTextStats() {
    const ta = document.getElementById("studioTextMessage");
    if (!ta) return;
    const text = ta.value;
    const textOnlyLen = text.replace(/[\s]/g, "").length;
    let pauseSec = 0;
    const spaceGroups = text.match(/ +/g) || [];
    spaceGroups.forEach(g => {
      if (g.length >= 2) pauseSec += 0.20;
    });
    const newlineGroups = text.match(/[\r\n]+/g) || [];
    pauseSec += newlineGroups.length * 0.35;
    const singleSpeechSec = textOnlyLen * 0.12 + pauseSec;
    const chimeIntroDur = (studioState.useChime !== false) ? 3.0 : 0.0;
    const chimeOutroDur = (studioState.useOutro !== false) ? 3.0 : 0.0;
    const numRepeats = Math.max(1, parseInt(studioState.repeats, 10) || 1);
    const interRoundPause = Math.max(0, numRepeats - 1) * 1.5;
    const totalSec = (chimeIntroDur + (singleSpeechSec * numRepeats) + interRoundPause + chimeOutroDur).toFixed(1);
    const totalSpaces = (text.match(/ /g) || []).length;
    const statsEl = document.getElementById("studioTextStats");
    if (statsEl) {
      statsEl.innerText = `ความยาว ${text.length} ตัวอักษร (เว้นวรรค ${totalSpaces} จุด) | เวลาออกอากาศรวมประมาณ ${totalSec} วินาที (กริ่ง+พูด ${numRepeats} รอบ)`;
    }
  }

  

  function validateStudioReadiness() {
    const ta = document.getElementById("studioTextMessage");
    const text = ta ? ta.value.trim() : "";
    const hasText = text.length > 0;
    const isAudioMode = !!studioState.isAudioFileMode;
    const isReady = hasText || isAudioMode;

    const container = document.getElementById("studioReadinessContainer");
    const btnInstant = document.getElementById("btnInstantBroadcast");
    const btnSave = document.getElementById("btnSaveSchedule");

    if (container) {
      if (isAudioMode) {
        container.innerHTML = `
          <span class="badge-readiness badge-ready" id="studioReadinessBadge">
            <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"></path><polyline points="22 4 12 14.01 9 11.01"></polyline></svg>
            <span>ไฟล์เสียงพร้อมใช้งานทันที</span>
          </span>
        `;
      } else if (hasText) {
        container.innerHTML = `
          <span class="badge-readiness badge-ready" id="studioReadinessBadge">
            <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"></path><polyline points="22 4 12 14.01 9 11.01"></polyline></svg>
            <span>พร้อมสำหรับกระจายเสียง</span>
          </span>
        `;
      } else {
        container.innerHTML = `
          <span class="badge-readiness badge-warning" id="studioReadinessBadge">
            <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path><line x1="12" y1="9" x2="12" y2="13"></line><line x1="12" y1="17" x2="12.01" y2="17"></line></svg>
            <span>กรุณาพิมพ์ข้อความประกาศก่อนสั่งงาน</span>
          </span>
        `;
      }
    }

    if (btnInstant) {
      btnInstant.disabled = !isReady;
      btnInstant.style.opacity = isReady ? "1" : "0.55";
      btnInstant.style.cursor = isReady ? "pointer" : "not-allowed";
    }

    if (btnSave) {
      const canSave = isReady && !_studioHasGuardError;
      btnSave.disabled = !canSave;
      btnSave.style.opacity = canSave ? "1" : "0.55";
      btnSave.style.cursor = canSave ? "pointer" : "not-allowed";
    }
  }

  function clearStudioText() {

    if (typeof studioState !== "undefined" && studioState.isAudioFileMode && typeof cancelStudioAudioMode === "function") {

      cancelStudioAudioMode();

    }

    const titleEl = document.getElementById("schedTitleInput");

    if (titleEl) {

      titleEl.value = "";

    }

    const ta = document.getElementById("studioTextMessage");

    if (ta) {

      ta.value = "";

      ta.focus();

    }

    onStudioTextInput();

    showToast("ล้างข้อมูลและหัวข้อประกาศเรียบร้อยแล้ว", "info");

  }

  

  

  async function previewStudioAudio() {

    const textEl = document.getElementById("studioTextMessage");

    const text = textEl ? textEl.value.trim() : "";

    if (!text) {

      showToast("กรุณากรอกข้อความก่อนทดสอบฟังเสียง", "amber");

      return;

    }

    // 1. หยุดและล้าง Object URL / AudioBuffer เดิมทันที ป้องกันการเล่นเสียงตกค้าง
    if (appState.previewAudioUrl) {
      try { URL.revokeObjectURL(appState.previewAudioUrl); } catch (_) {}
      appState.previewAudioUrl = null;
    }
    const player = document.getElementById("audioPreviewPlayer");
    if (player) {
      player.pause();
      player.removeAttribute("src");
      player.load();
    }
    if (window._previewAudioSource) {
      try { window._previewAudioSource.stop(); } catch (_) {}
      window._previewAudioSource = null;
    }

    const btn = document.getElementById("btnAudioPreview");

    if (isSystemLocked) return;
    isSystemLocked = true;
    _setGlobalBusyUI(true, "กำลังสังเคราะห์เสียงประกาศ กรุณารอสักครู่...");
    try {
      if (btn) {
        btn.disabled = true;
        btn.innerText = "กำลังสร้างเสียง...";
      }

      const payload = {
        text: text,
        message: text,
        voice: studioState.voice || "th-TH-PremwadeeNeural",
        speaker_gender: studioState.voice || "th-TH-PremwadeeNeural",
        speed: "1.00x",
        use_chime: (studioState.useChime !== false),
        repeats: Number(studioState.repeats) || 1,
        use_outro: (studioState.useOutro !== false)
      };

      const res = await fetch(`/api/tts/preview?t=${Date.now()}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        const errMsg = extractErrorMessage(errData, "ไม่สามารถสร้างเสียงตัวอย่างได้ ระบบขัดข้อง");
        showToast(errMsg, "error");
        const statusLbl = document.getElementById("previewStatusLabel");
        if (statusLbl) statusLbl.innerText = "เกิดข้อผิดพลาด: " + errMsg;
        return;
      }

      const blob = await res.blob();
      if (!blob || blob.size <= 500) {
        const sz = blob ? blob.size : 0;
        showToast(`ไฟล์เสียงไม่สมบูรณ์หรือมีขนาดเล็กเกินไป (${sz} ไบต์)`, "error");
        const statusLbl = document.getElementById("previewStatusLabel");
        if (statusLbl) statusLbl.innerText = "สร้างเสียงไม่สำเร็จ: ขนาดไฟล์ต่ำกว่าเกณฑ์มาตรฐาน";
        return;
      }

      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onloadend = () => resolve(reader.result);
        reader.onerror = () => reject(new Error("FileReader error"));
        reader.readAsDataURL(blob);
      });
      const oldUrl = appState.previewAudioUrl;
      appState.previewAudioUrl = dataUrl;

      if (player) {
        player.pause();
        player.src = dataUrl;
        player.style.display = "block";
      }

      if (oldUrl && oldUrl.startsWith("blob:")) {
        try {
          URL.revokeObjectURL(oldUrl);
        } catch (_) {}
      }

      const statusLbl = document.getElementById("previewStatusLabel");
      if (statusLbl) statusLbl.innerText = `สร้างเสียงสังเคราะห์เรียบร้อยแล้ว (${Math.round(blob.size / 1024)} KB) - กดปุ่มเล่น (▶) เพื่อฟังเสียง`;
      showToast("สร้างไฟล์เสียงตัวอย่างเรียบร้อยแล้ว กดปุ่มเล่น (▶) เพื่อฟัง", "success");

    } catch (e) {

      showToast("เกิดข้อผิดพลาดในการเชื่อมต่อเพื่อสร้างเสียง", "error");

      const statusLbl = document.getElementById("previewStatusLabel");

      if (statusLbl) statusLbl.innerText = "เกิดข้อผิดพลาดในการเชื่อมต่อเครือข่าย";

    } finally {

      // รับประกันปิดหน้าต่าง Loading ทันทีทั้งกรณีสำเร็จและกรณีเกิดข้อผิดพลาด 100%

      _setGlobalBusyUI(false);
      isSystemLocked = false;

      if (btn) {

        btn.disabled = false;

        btn.innerText = "ฟังตัวอย่างเสียง";

      }

    }

  }

  const playAudioPreview = previewStudioAudio;

  window.previewStudioAudio = previewStudioAudio;

  window.playAudioPreview = previewStudioAudio;

  // --- Instant Broadcast Modal Handlers ---

  function openInstantBroadcastModal() {
    if (appState.isBoardBroadcasting || isSystemLocked) {
      showToast("ระบบกำลังเตรียมหรือออกอากาศอยู่ กรุณารอให้จบรายการปัจจุบันก่อน", "warning");
      return;
    }

    const text = document.getElementById("studioTextMessage").value.trim();

    if (!text && !studioState.isAudioFileMode) {

      showToast("กรุณากรอกข้อความประกาศก่อนสั่งงาน", "amber");

      return;

    }

    const previewLabel = studioState.isAudioFileMode
      ? (`[ไฟล์เสียง] ${(document.getElementById("schedTitleInput")?.value || "").trim() || "เสียงสำเร็จรูป"}`)
      : text;
    document.getElementById("confirmInstantTextPreview").innerText = previewLabel;

    document.getElementById("confirmInstantVoice").innerText = voiceDisplayName(studioState.voice);

    const instantSpeedEl = document.getElementById("confirmInstantSpeed");
    if (instantSpeedEl) instantSpeedEl.innerText = 'พอดีธรรมชาติ (ล็อกอัตโนมัติ)';

    document.getElementById("confirmInstantChime").innerText = studioState.useChime ? 'เปิดเสียงกริ่งนำ' : 'ปิดเสียงกริ่งนำ';

    document.getElementById("confirmInstantRepeats").innerText = `${studioState.repeats} รอบ`;
    const outroEl = document.getElementById("confirmInstantOutro");
    if (outroEl) outroEl.innerText = (studioState.useOutro !== false) ? "เปิดเสียงกริ่งปิดท้าย" : "ปิดเสียงกริ่งปิดท้าย";
    const prewarmEl = document.getElementById("confirmInstantPrewarm");
    if (prewarmEl) prewarmEl.innerText = '10 วินาที (ล็อกอัตโนมัติ)';

    document.getElementById("instantBroadcastModalOverlay").classList.add("active");

  }

  function closeInstantBroadcastModal() {

    document.getElementById("instantBroadcastModalOverlay").classList.remove("active");

  }

  async function confirmInstantBroadcast() {

    closeInstantBroadcastModal();

    await triggerInstantFromStudio();

  }

  async function skipPrewarmBroadcast() {
    const btn = document.getElementById("btnSkipPrewarm");
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = `<span>กำลังข้ามการรอ...</span>`;
    }
    try {
      const res = await fetch("/api/broadcast/skip-prewarm", { method: "POST" });
      if (res.ok) {
        const data = await res.json();
        if (data.success) {
          showToast("ข้ามการรอเรียบร้อย เริ่มประกาศทันที", "success");
        }
      } else {
        showToast("ไม่สามารถข้ามการรอได้", "error");
      }
    } catch (e) {
      console.error("skipPrewarmBroadcast error:", e);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = `
          <svg class="icon icon-xs" viewBox="0 0 24 24"><polygon points="5 4 15 12 5 20 5 4"></polygon><line x1="19" y1="5" x2="19" y2="19"></line></svg>
          <span>ข้ามการรอ (พูดเลย)</span>
        `;
      }
    }
  }

  async function triggerInstantFromStudio() {

    const text = document.getElementById("studioTextMessage").value.trim();

    if (!text && !studioState.isAudioFileMode) {

      showToast("กรุณากรอกข้อความประกาศก่อนสั่งงาน", "amber");

      return;

    }

    await runWithLock("กำลังสร้างเสียงแล้วประกาศให้เอง ข้อความยาวอาจใช้ 1 ถึง 3 นาที ไม่ต้องกดซ้ำ", async () => {
      const titleInput = document.getElementById("schedTitleInput");
      const titleVal = titleInput && titleInput.value.trim() ? titleInput.value.trim() : (text.slice(0, 30) || "ประกาศด่วน");
      const retVal = (studioState && studioState.retention) ? studioState.retention : "none";
      const payload = {
        text: studioState.isAudioFileMode ? "" : text,
        preset_id: studioState.isAudioFileMode ? studioState.activeAudioPresetId : null,
        voice: studioState.voice,
        speed: studioState.speed || "1.00x",
        use_chime: studioState.useChime,
        repeats: studioState.repeats,
        use_outro: (studioState.useOutro !== false),
        prewarm_seconds: 10.0,
        retention: retVal,
        title: titleVal,
        target_nodes: typeof getSelectedStudioTargetNodes === "function" ? getSelectedStudioTargetNodes() : null
      };

      try {

        const res = await fetch("/api/broadcast/now", {

          method: "POST",

          headers: { "Content-Type": "application/json" },

          body: JSON.stringify(payload)

        });

        if (res.ok) {

          document.getElementById("instantStatusBox").style.display = "block";

          document.getElementById("instantStageLabel").innerText = "ส่งคำสั่งสำเร็จ ระบบกำลังเตรียมระบบเสียง...";

          const sent = await res.json().catch(() => ({}));
          if (sent.no_speaker) {
            document.getElementById("instantStageLabel").innerText = "ไม่มีบอร์ดลำโพงต่ออยู่ ประกาศนี้จึงไม่มีเสียงออก";
            showToast("ไม่มีบอร์ดลำโพงต่ออยู่ ประกาศนี้จึงไม่มีเสียงออก", "error");
          } else if (sent.stand_in_voice) {
            showToast("กำลังประกาศด้วยเสียงสำรอง เพราะบริการเสียงหลักไม่ตอบ", "warning");
          } else {
            showToast("ส่งคำสั่งประกาศทันทีสำเร็จ ระบบเริ่มเตรียมเสียง", "success");
          }

          if (retVal !== "none" && typeof loadPresetsList === "function") {
            setTimeout(() => { loadPresetsList(); }, 800);
          }

        } else {

          const err = await res.json().catch(() => ({}));

          showToast(extractErrorMessage(err, "ไม่สามารถส่งคำสั่งประกาศทันทีได้"), "error");

        }

      } catch (e) {

        showToast("เกิดข้อผิดพลาดในการสั่งประกาศ", "error");

      }

    });

  }

  async function saveScheduleFromStudio() {
    const title = document.getElementById("schedTitleInput").value.trim();
    const msg = document.getElementById("studioTextMessage").value.trim();
    const h = document.getElementById("schedHourSelect").value;
    const m = document.getElementById("schedMinuteSelect").value;
    const isAudioMode = !!studioState.isAudioFileMode;

    if (!title || (!msg && !isAudioMode)) {
      showSystemModal({
        type: "warning",
        title: "กรอกข้อมูลไม่ครบถ้วน",
        message: isAudioMode ? "กรุณากรอกชื่อรายการก่อนบันทึก" : "กรุณากรอกชื่อรายการและข้อความประกาศให้ครบถ้วนก่อนบันทึก",
        confirmText: "ตกลง"
      });
      return;
    }

    const isEditing = !!studioState.editingScheduleId;

    const editId = studioState.editingScheduleId;

    const loadingMsg = isEditing ? "กำลังบันทึกการแก้ไข..." : "กำลังบันทึกตารางเวลา...";
    let savedSuccessfully = false;

    await runWithLock(loadingMsg, async () => {

      // Safely extract hour and minute

      const { hour, minute } = parseTimeParts(`${h}:${m}`);

      const intH = parseInt(hour, 10);

      const intM = parseInt(minute, 10);

      // Handle specific date with local timezone (Asia/Bangkok safe, avoids UTC yesterday bug 00:00-06:59)

      const _nowLoc = (typeof getMasterClockDate === "function") ? getMasterClockDate() : new Date();
      const todayStr = `${_nowLoc.getFullYear()}-${String(_nowLoc.getMonth() + 1).padStart(2, "0")}-${String(_nowLoc.getDate()).padStart(2, "0")}`;

      const dateInput = document.getElementById("schedSpecificDateInput");

      let specificDateVal = (studioState.repeatPattern === "once") ? (dateInput ? dateInput.value.trim() : "") : null;

      if (studioState.repeatPattern === "once" && !specificDateVal) {

        specificDateVal = todayStr;

        if (dateInput) dateInput.value = todayStr;

      }

      // Safe Date construction

      const targetDate = new Date();

      if (specificDateVal) {

        const [sy, smon, sday] = specificDateVal.split("-").map(v => parseInt(v, 10));

        if (!Number.isNaN(sy) && !Number.isNaN(smon) && !Number.isNaN(sday)) {

          targetDate.setFullYear(sy, smon - 1, sday);

        }

      }

      targetDate.setHours(intH, intM, 0, 0);

      // Guard against RangeError: Invalid time value before calling .toISOString()

      let isoScheduledTime = "";

      if (Number.isNaN(targetDate.getTime())) {

        const safeNow = new Date();

        safeNow.setHours(intH, intM, 0, 0);

        isoScheduledTime = safeNow.toISOString();

      } else {

        isoScheduledTime = targetDate.toISOString();

      }

      const autoDisableDaysRaw = parseInt(document.getElementById("schedAutoDisableDays")?.value || "7", 10);
      const autoDisableDays = [0, 7, 30].includes(autoDisableDaysRaw) ? autoDisableDaysRaw : 7;
      const autoDisableWeekly = autoDisableDays === 7 ? 1 : 0;

      const payload = {
        title: title,
        message: msg || title,
        text: msg || title,
        preset_id: isAudioMode ? studioState.activeAudioPresetId : null,
        scheduled_time: isoScheduledTime,
        voice: studioState.voice,
        speaker_gender: studioState.voice,
        speed: studioState.speed || "1.00x",

        use_chime: studioState.useChime,

        repeats: studioState.repeats,

        repeat_pattern: studioState.repeatPattern,

        recurrence: studioState.repeatPattern,

        specific_date: (studioState.repeatPattern === "once") ? specificDateVal : null,

        target_date: (studioState.repeatPattern === "once") ? specificDateVal : null,

        auto_disable_weekly: autoDisableWeekly,

        auto_disable_days: autoDisableDays,

        profile_name: (document.getElementById("schedProfileSelect") && document.getElementById("schedProfileSelect").value) || window.__activeScheduleProfile || "ตารางเรียนปกติ",

        target_nodes: typeof getSelectedScheduleTargetNodes === "function" ? getSelectedScheduleTargetNodes() : null

      };

      try {

        const url = isEditing ? `/api/schedules/${editId}` : "/api/schedules";

        const method = isEditing ? "PUT" : "POST";

        const res = await fetch(url, {

          method: method,

          headers: { "Content-Type": "application/json" },

          body: JSON.stringify(payload)

        });

        if (!res.ok) {

          const err = await res.json().catch(() => ({}));

          const conflictData = (res.status === 409 || (err.detail && err.detail.conflict_title)) ? (err.detail || err) : null;

          if (conflictData && conflictData.conflict_title) {

            const cTitle = conflictData.conflict_title;

            const cTime = conflictData.conflict_time || "";

            const sTime = conflictData.suggested_time || "";

            let modalMsg = `พบเวลาทับซ้อนกับรายการ '${escapeHtml(cTitle)}'${cTime ? ` (เวลา ${cTime} น.)` : ""}`;

            if (sTime) {

              modalMsg += `\nระบบแนะนำให้ขยับเวลาเป็น ${sTime} น. (เวลาว่างถัดไป)`;

            }

            showSystemModal({

              type: "warning",

              title: "เวลาประกาศทับซ้อนกัน",

              message: modalMsg,

              confirmText: sTime ? `ใช้เวลาว่างที่แนะนำ (${sTime} น.)` : "ตกลง",

              cancelText: sTime ? "เลือกเวลาเอง" : null,

              onConfirm: () => {

                if (sTime) {

                  applySuggestedTime(sTime);

                }

              }

            });

            return;

          }

          const errMsg = extractErrorMessage(err, "ไม่สามารถบันทึกลงตารางประกาศได้");

          if (errMsg.includes("ช่วงเวลา") || errMsg.includes("กระชั้นชิด") || errMsg.includes("ชนกับ") || errMsg.includes("Guard") || errMsg.includes("ทับซ้อน")) {

            showSystemModal({

              type: "warning",

              title: "เวลาประกาศซ้อนทับกัน",

              message: errMsg,

              confirmText: "ตกลง"

            });

          } else {

            showToast(errMsg, "error");

          }

          return;

        }

        savedSuccessfully = true;
      } catch (e) {

        showToast("เกิดข้อผิดพลาดในการบันทึกรายการประกาศ", "error");

      }

    });

    if (savedSuccessfully) {
      cancelEditSchedule();
      showToast(isEditing ? "แก้ไขรายการประกาศเรียบร้อยแล้ว" : "บันทึกรายการประกาศลงตารางเรียบร้อยแล้ว", "success");
      await switchMainTab("calendar");
      await loadCalendarEvents();
    }

  }

