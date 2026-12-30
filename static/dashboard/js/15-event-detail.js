  // --- Event Detail Modal Controller ---

  

  function closeEventModal() {

    document.getElementById("eventModalOverlay").classList.remove("active");

  }

  async function toggleScheduleFromModal(schedId) {

    await runWithLock("กำลังปรับปรุงสถานะรายการ...", async () => {

      try {

        await fetch(`/api/schedules/${schedId}/toggle`, { method: "PATCH" });

        closeEventModal();

        showToast("ปรับปรุงสถานะรายการประกาศเรียบร้อยแล้ว", "success");

        loadCalendarEvents();

      } catch (e) {

        showToast("ไม่สามารถเปลี่ยนสถานะได้", "error");

      }

    });

  }

  async function deleteScheduleFromModal(schedId) {

    showSystemModal({

      type: "danger",

      title: "ยืนยันการลบรายการประกาศ",

      message: "คุณต้องการลบรายการประกาศนี้ใช่หรือไม่?",

      confirmText: "ลบรายการ",

      cancelText: "ยกเลิก",

      onConfirm: async () => {

        await runWithLock("กำลังลบรายการประกาศ...", async () => {

          try {

            await fetch(`/api/schedules/${schedId}`, { method: "DELETE" });

            closeEventModal();

            showToast("ลบรายการประกาศเรียบร้อยแล้ว", "success");

            loadCalendarEvents();

          } catch (e) {

            showToast("ไม่สามารถลบรายการได้", "error");

          }

        });

      }

    });

  }

  // ==========================================================================

  // CONTROLLERS: DAILY DETAIL PANEL, PRESETS, HOLIDAYS & MASTER PAUSE

  // ==========================================================================

    // --- Daily Detail Panel Controller ---

  
  /* Interactive Draggable Resizer for Calendar Side Panel */
  function getDefaultPanelWidth() {
    return (window.innerWidth >= 1280) ? 365 : 340;
  }

  

  function initCalendarResizer() {
    const handle = document.getElementById('calendarResizerHandle');
    const wrapper = document.querySelector('.calendar-layout-wrapper');
    if (!handle || !wrapper) return;

    if (handle.dataset.resizerInitialized === 'true') return;
    handle.dataset.resizerInitialized = 'true';

    // Restore saved width from localStorage or fallback to default
    let savedWidth = null;
    try {
      const stored = localStorage.getItem('ptc_daily_panel_width');
      if (stored) {
        const val = parseInt(stored, 10);
        if (!isNaN(val) && val >= 300 && val <= 560) {
          savedWidth = val;
        }
      }
    } catch (e) {}

    const initialWidth = savedWidth !== null ? savedWidth : getDefaultPanelWidth();
    wrapper.style.setProperty('--daily-panel-width', initialWidth + 'px');

    let isDragging = false;
    let startX = 0;
    let startPanelWidth = initialWidth;

    function onPointerDown(e) {
      if (window.innerWidth < 1024) return; // Only active on desktop/laptop
      if (wrapper.classList.contains('panel-collapsed')) return;
      isDragging = true;
      startX = e.clientX || (e.touches && e.touches[0] ? e.touches[0].clientX : 0);

      // Get current rendered panel width
      const panel = document.getElementById('calendarDetailPane');
      startPanelWidth = panel ? panel.offsetWidth : (parseInt(wrapper.style.getPropertyValue('--daily-panel-width'), 10) || getDefaultPanelWidth());

      handle.classList.add('is-dragging');
      document.body.style.cursor = 'col-resize';
      document.body.style.userSelect = 'none';

      window.addEventListener('mousemove', onPointerMove, { passive: false });
      window.addEventListener('touchmove', onPointerMove, { passive: false });
      window.addEventListener('mouseup', onPointerUp);
      window.addEventListener('touchend', onPointerUp);
      window.addEventListener('touchcancel', onPointerUp);
    }

    function onPointerMove(e) {
      if (!isDragging) return;
      if (e.cancelable && e.type === 'touchmove') e.preventDefault();

      const currentX = e.clientX || (e.touches && e.touches[0] ? e.touches[0].clientX : 0);
      const deltaX = startX - currentX; // Drag left -> panel gets wider
      const targetWidth = startPanelWidth + deltaX;

      // Restrict bounds: min 300px, max clamp(560px, workspace * 0.48)
      const workspace = wrapper.parentElement ? wrapper.parentElement.clientWidth : window.innerWidth;
      const maxAllowed = Math.min(560, Math.floor(workspace * 0.48));
      const clampedWidth = Math.max(300, Math.min(maxAllowed, targetWidth));

      wrapper.style.setProperty('--daily-panel-width', clampedWidth + 'px');
    }

    function onPointerUp(e) {
      if (!isDragging) return;
      isDragging = false;
      handle.classList.remove('is-dragging');
      document.body.style.cursor = '';
      document.body.style.userSelect = '';

      window.removeEventListener('mousemove', onPointerMove);
      window.removeEventListener('touchmove', onPointerMove);
      window.removeEventListener('mouseup', onPointerUp);
      window.removeEventListener('touchend', onPointerUp);
      window.removeEventListener('touchcancel', onPointerUp);

      // Persist to localStorage
      const curVal = parseInt(wrapper.style.getPropertyValue('--daily-panel-width'), 10);
      if (!isNaN(curVal)) {
        try {
          localStorage.setItem('ptc_daily_panel_width', String(curVal));
        } catch (err) {}
      }
    }

    handle.addEventListener('mousedown', onPointerDown);
    handle.addEventListener('touchstart', onPointerDown, { passive: true });

    // Double-click resets to default width (365px on >=1280px or 340px)
    handle.addEventListener('dblclick', function() {
      const defW = getDefaultPanelWidth();
      wrapper.style.setProperty('--daily-panel-width', defW + 'px');
      try {
        localStorage.removeItem('ptc_daily_panel_width');
      } catch (e) {}
    });
  }

  function toggleCalendarSidePanel(forceState) {
    const wrapper = document.querySelector(".calendar-layout-wrapper");
    if (!wrapper) return;
    const isCurrentlyCollapsed = wrapper.classList.contains("panel-collapsed");
    const nextCollapsed = (forceState !== undefined) ? forceState : !isCurrentlyCollapsed;
    if (nextCollapsed) {
      wrapper.classList.add("panel-collapsed");
      const showBtn = document.getElementById("btnShowSidePanel");
      if (showBtn) showBtn.style.display = "inline-flex";
    } else {
      wrapper.classList.remove("panel-collapsed");
      const showBtn = document.getElementById("btnShowSidePanel");
      if (showBtn) showBtn.style.display = "none";
    }
  }

    function renderDailyDetailPanel() {
    const panel = document.getElementById("dailyDetailPanel");
    if (!panel) return;
    const d = appState.calendarDate;
    const now = new Date();
    const pad = n => String(n).padStart(2, "0");
    const curDateStr = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const todayDateStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    const rawDayEvents = (appState.calendarEvents || []).filter(e => e.date === curDateStr);
    const dayQueueMap = computeDayQueueMap(rawDayEvents);
    const dayEvents = rawDayEvents.filter(e => matchesCalendarFilter(e, dayQueueMap, now, curDateStr, todayDateStr));
    const dateTitle = `${THAI_DAYS_FULL[d.getDay()]}ที่ ${d.getDate()} ${THAI_MONTHS_FULL[d.getMonth()]} ${d.getFullYear() + 543}`;
    const isCompact = (appState.dailyDetailCompact !== false);

    let html = `
      <div class="daily-detail-header" style="display:flex; flex-direction:column; width:100%; padding-bottom:8px; border-bottom:1px solid var(--border-subtle);">
        <div class="daily-detail-header-row-1" style="display:flex; justify-content:space-between; align-items:center; gap:8px; width:100%; min-width:0;">
          <div style="display:flex; align-items:center; gap:8px; min-width:0; flex:1; overflow:hidden;">
            <div class="daily-detail-title-text" style="font-size:14px; font-weight:700; color:var(--text-primary); white-space:nowrap; letter-spacing:-0.2px; overflow:hidden; text-overflow:ellipsis;">รายการประกาศประจำวัน</div>
            <span class="badge-pill tabular-nums" style="background:#FDF2F4; color:#8B0016; border:1px solid #FECDD3; font-weight:600; font-size:11px; padding:2px 8px; border-radius:12px; white-space:nowrap; flex-shrink:0;">${dayEvents.length} รายการ</span>
          </div>
          <div style="display:flex; align-items:center; gap:4px; flex-shrink:0;">
            <button type="button" class="btn btn-secondary btn-sm" id="btnHideSidePanel" onclick="toggleCalendarSidePanel()" title="ซ่อนแผงรายการประกาศ" style="font-size:11.5px; padding:2px 9px; border-radius:7px; border:1px solid #CBD5E1; color:#475569; background:#FFFFFF; height:26px; cursor:pointer; white-space:nowrap;">ซ่อน</button>
          </div>
        </div>
      </div>

      <!-- แถบคำอธิบายสัญลักษณ์สีแบบกระชับ 1 บรรทัด (สะอาดตา ไม่มี bullet ซ้ำ) -->
      <div class="daily-detail-legend" style="font-size:11px; color:#64748B; display:flex; align-items:center; justify-content:space-between; gap:4px; margin-top:6px; padding:4px 8px; background:#F8FAFC; border-radius:8px; border:1px solid var(--border-subtle); white-space:nowrap; overflow:hidden; min-width:0;">
        <span style="display:inline-flex; align-items:center; gap:3px;"><span style="width:6px; height:6px; border-radius:99px; background:#10B981; display:inline-block; flex-shrink:0;"></span>รอดำเนินการ</span>
        <span style="display:inline-flex; align-items:center; gap:3px;"><span style="width:6px; height:6px; border-radius:99px; background:#F59E0B; display:inline-block; flex-shrink:0;"></span>กำลังเตรียมตัว</span>
        <span style="display:inline-flex; align-items:center; gap:3px;"><span style="width:6px; height:6px; border-radius:99px; background:#2563EB; display:inline-block; flex-shrink:0;"></span>คิวต่อเนื่อง</span>
        <span style="display:inline-flex; align-items:center; gap:3px;"><span style="width:6px; height:6px; border-radius:99px; background:#CBD5E1; display:inline-block; flex-shrink:0;"></span>ผ่านไปแล้ว</span>
      </div>

      <div class="daily-detail-cards-list" style="margin-top:6px; display:flex; flex-direction:column; gap:6px;">
    `;

    if (dayEvents.length === 0) {
      html += `
        <div style="text-align:center; padding:24px 14px; color:var(--text-muted); font-size:12.5px; background:#FFFFFF; border-radius:12px; border:1px dashed var(--border-subtle); margin-top:8px;">
          <div style="font-weight:600; color:var(--text-primary); font-size:13px;">${appState.calSearchQuery || appState.calStatusFilter !== 'all' ? 'ไม่พบรายการที่ตรงกับเงื่อนไขค้นหา' : 'ไม่มีรายการประกาศสำหรับวันนี้'}</div>
          <div style="font-size:11.5px; margin-top:3px; color:var(--text-secondary);">${appState.calSearchQuery || appState.calStatusFilter !== 'all' ? 'ลองล้างช่องค้นหาหรือเปลี่ยนตัวกรองสถานะ' : 'สามารถเพิ่มรายการใหม่ได้จากหน้าสตูดิโอ'}</div>
        </div>
      `;
    } else {
      // Group events by Time Buckets (text-only, no emojis)
      const buckets = [
        { key: "morning", label: "ช่วงเช้า 06:00–11:59", minH: 6, maxH: 11, events: [] },
        { key: "afternoon", label: "ช่วงบ่าย 12:00–16:59", minH: 12, maxH: 16, events: [] },
        { key: "evening", label: "ช่วงเย็น/ค่ำ 17:00–23:59", minH: 17, maxH: 23, events: [] },
        { key: "dawn", label: "เช้ามืด 00:00–05:59", minH: 0, maxH: 5, events: [] },
      ];

      dayEvents.forEach(ev => {
        const h = parseInt((ev.start_time || "00:00").split(":")[0], 10);
        let placed = false;
        for (const b of buckets) {
          if (h >= b.minH && h <= b.maxH) {
            b.events.push(ev);
            placed = true;
            break;
          }
        }
        if (!placed) buckets[0].events.push(ev);
      });

      buckets.forEach(bucket => {
        if (bucket.events.length === 0) return;

        html += `
          <div class="time-bucket-header">
            <span>${bucket.label}</span>
            <span class="badge-pill tabular-nums" style="font-size:10.5px; padding:1px 6px; background:#FDF2F4; color:#8B0016; border-radius:10px; font-weight:600;">${bucket.events.length} รายการ</span>
          </div>
        `;

        bucket.events.forEach(ev => {
          const isSusp = !!ev.is_suspended;
          const isPaused = (ev.enabled === 0 || ev.enabled === false);
          const durationSec = parseFloat(ev.duration_sec || ev.audio_duration || 10);
          const [sH, sM, sS] = (ev.start_time || "00:00:00").split(":").map(Number);
          const evStartDate = new Date(d.getFullYear(), d.getMonth(), d.getDate(), sH, sM, sS || 0);
          const [pH, pM, pS] = (ev.prewarm_time || ev.start_time || "00:00:00").split(":").map(Number);
          const evPrewarmDate = new Date(d.getFullYear(), d.getMonth(), d.getDate(), pH, pM, pS || 0);
          const evEndDate = new Date(evStartDate.getTime() + (durationSec * 1000));

          const qInfo = dayQueueMap.get(ev.id) || dayQueueMap.get(ev.schedule_id);
          const detailBadgeHtml = (qInfo && qInfo.detailBadgeHtml) ? qInfo.detailBadgeHtml : "";
          const startTimeStr = (ev.start_time || "00:00").substring(0, 5);
          const prewarmTimeStr = (ev.prewarm_time || ev.start_time || "00:00").substring(0, 5);
          const effectivePrewarmTime = (qInfo && qInfo.firstPrewarmTimeStr) ? qInfo.firstPrewarmTimeStr : prewarmTimeStr;
          const durationDisplay = `${parseFloat(durationSec)} วิ`;

          let pillColor = '#10B981';
          let cardBg = '#FFFFFF';
          let cardOpacity = '1';
          let statusBadgeHtml = '';

          if (isPaused) {
            pillColor = '#94A3B8';
            cardBg = '#F8FAFC';
            cardOpacity = '0.85';
            statusBadgeHtml = `<span class="badge-pill" style="background:#F1F5F9; color:#64748B; font-size:10px; padding:1px 6px; white-space:nowrap; flex-shrink:0;">ปิดชั่วคราว</span>`;
          } else if (isSusp) {
            pillColor = '#94A3B8';
            cardBg = '#F8FAFC';
            cardOpacity = '0.85';
            statusBadgeHtml = `<span class="badge-pill" style="background:#FEF3C7; color:#B45309; font-size:10px; padding:1px 6px; white-space:nowrap; flex-shrink:0;" title="${escapeHtml(ev.suspension_reason || '')}">งดวันหยุด</span>`;
          } else {
            const isPast = (curDateStr < todayDateStr) || (curDateStr === todayDateStr && now > evEndDate);
            const isPreparing = (curDateStr === todayDateStr && now >= evPrewarmDate && now < evStartDate);
            const isBroadcasting = (curDateStr === todayDateStr && now >= evStartDate && now <= evEndDate);

            if (isPast) {
              pillColor = '#CBD5E1';
              cardBg = '#F8FAFC';
              cardOpacity = '0.78';
              statusBadgeHtml = `<span class="badge-pill" style="background:#F1F5F9; color:#64748B; font-size:10px; padding:1px 6px; white-space:nowrap; flex-shrink:0;">ผ่านไปแล้ว</span>`;
            } else if (isBroadcasting) {
              pillColor = '#F59E0B';
              cardBg = '#FFFBEB';
              statusBadgeHtml = `<span class="badge-pill" style="background:#FEF3C7; color:#B45309; font-size:10px; padding:1px 6px; white-space:nowrap; flex-shrink:0;">กำลังประกาศ</span>`;
            } else if (isPreparing) {
              pillColor = '#F59E0B';
              cardBg = '#FFFBEB';
              statusBadgeHtml = `<span class="badge-pill" style="background:#FEF3C7; color:#B45309; font-size:10px; padding:1px 6px; white-space:nowrap; flex-shrink:0;">กำลังเตรียมตัว</span>`;
            } else if (qInfo && (qInfo.isChained || qInfo.isChainedGroup)) {
              pillColor = '#2563EB';
              cardBg = '#EFF6FF';
              statusBadgeHtml = `<span class="badge-pill" style="background:#DBEAFE; color:#1D4ED8; font-size:10px; padding:1px 6px; white-space:nowrap; flex-shrink:0;">คิวต่อเนื่อง</span>`;
            } else {
              pillColor = '#10B981';
              cardBg = '#FFFFFF';
              statusBadgeHtml = `<span class="badge-pill" style="background:#DCFCE7; color:#15803D; font-size:10px; padding:1px 6px; white-space:nowrap; flex-shrink:0;">รอดำเนินการ</span>`;
            }
          }

          const voiceShort = voiceDisplayName(ev.voice);
          const chimeLabel = (ev.use_chime === true || ev.use_chime === 1 || ev.use_chime === "true") ? 'มีกริ่ง' : 'ไม่มีกริ่ง';
          const repeatsLabel = `${ev.repeats || 1} รอบ`;
          const voiceMetaText = `${voiceShort} • ${chimeLabel} • ${repeatsLabel}`;

          const toggleBtnHtml = isPaused
            ? `<button type="button" class="btn detail-action-btn" onclick="toggleScheduleFromDetail(${ev.schedule_id})" style="background:#DCFCE7; color:#15803D; border:1px solid #86EFAC;">เปิด</button>`
            : `<button type="button" class="btn btn-secondary detail-action-btn" onclick="toggleScheduleFromDetail(${ev.schedule_id})" style="border:1px solid var(--border-card); color:var(--text-secondary);">ปิด</button>`;

          if (qInfo && qInfo.isFirstInChain) {
            html += `
              <div class="chained-queue-group-header">
                <div style="display:flex; align-items:center; gap:5px;">
                  <svg class="icon icon-sm" style="width:12px; height:12px; color:#059669; flex-shrink:0;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path></svg>
                  <span style="letter-spacing:-0.1px;">ชุดประกาศต่อเนื่อง เวลา ${escapeHtml(qInfo.chainStartTime)} น.</span>
                </div>
                <span class="badge-pill tabular-nums" style="background:#DCFCE7; color:#15803D; border:1px solid #86EFAC; font-size:10px; padding:1px 6px; border-radius:8px; font-weight:700;">${qInfo.chainTotalCount} รายการ</span>
              </div>
            `;
          }

          if (isCompact) {
            // Compact 2-Line Mode: fits 8-10 items per page
            html += `
              <div class="announcement-detail-card compact-mode" id="daily-detail-card-${ev.schedule_id}" style="position:relative; background:${cardBg}; border:1px solid #E2E8F0; border-radius:10px; padding:7px 11px 7px 20px; display:flex; flex-direction:column; gap:3px; box-shadow:0 1px 2px rgba(15,23,42,0.03); opacity:${cardOpacity}; transition:all 0.12s ease; min-width:0; overflow:hidden;">
                <span class="status-inset-pill" style="position:absolute; left:5px; top:7px; bottom:7px; width:4px; border-radius:99px; background:${pillColor}; pointer-events:none;"></span>
                <div class="card-top-row" style="display:flex; justify-content:space-between; align-items:flex-start; gap:6px; min-width:0; width:100%;">
                  <div class="card-top-title-wrap" style="display:flex; flex-direction:column; gap:2px; min-width:0; flex:1; overflow:hidden;">
                    <div style="display:flex; align-items:center; gap:6px;">
                      <span class="tabular-nums" style="font-weight:800; font-size:12px; color:#92400E; white-space:nowrap; flex-shrink:0;">${startTimeStr} น.</span>
                      <span class="card-duration-badge tabular-nums" style="font-size:10.5px; font-weight:600; color:#475569; background:#F1F5F9; padding:1px 6px; border-radius:4px; white-space:nowrap; flex-shrink:0;">${durationDisplay}</span>
                    </div>
                    <span class="detail-card-title-clamp" onclick="openScheduleQuickView(${ev.schedule_id})" title="คลิกเพื่ออ่านข้อความเต็ม: ${escapeHtml(ev.title)}">${escapeHtml(ev.title)}</span>
                  </div>
                </div>
                ${detailBadgeHtml ? `<div class="card-queue-subrow" style="display:flex; align-items:center; gap:4px; flex-wrap:wrap; max-width:100%; min-width:0;">${detailBadgeHtml}</div>` : ''}
                <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; font-size:11px; color:#64748B; margin-top:2px;">
                  <div style="min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; flex:1;" title="เปิดไฟ ${effectivePrewarmTime} น. • ${voiceMetaText}">
                    ${voiceMetaText}
                  </div>
                  <div style="display:flex; align-items:center; gap:4px; flex-shrink:0;">
                    <button type="button" class="btn btn-secondary detail-action-btn" onclick="openScheduleQuickView(${ev.schedule_id})" title="อ่านข้อความเต็ม">อ่าน</button>
                    ${toggleBtnHtml}
                    <button type="button" class="btn btn-action-edit detail-action-btn" onclick="editScheduleInStudio(${ev.schedule_id})" title="แก้ไขในสตูดิโอ">แก้ไข</button>
                    <button type="button" class="btn btn-action-delete detail-action-btn" onclick="deleteScheduleFromDetail(${ev.schedule_id})" title="ลบรายการ">ลบ</button>
                  </div>
                </div>
              </div>
            `;
          } else {
            // Detailed 4-Line Mode
            html += `
              <div class="announcement-detail-card" id="daily-detail-card-${ev.schedule_id}" style="position:relative; background:${cardBg}; border:1px solid #E2E8F0; border-radius:10px; padding:10px 12px 10px 20px; display:flex; flex-direction:column; gap:5px; box-shadow:0 1px 3px rgba(15,23,42,0.03); opacity:${cardOpacity}; transition:all 0.15s ease;">
                <span class="status-inset-pill" style="position:absolute; left:5px; top:7px; bottom:7px; width:4px; border-radius:99px; background:${pillColor}; pointer-events:none;"></span>
                <!-- บรรทัดที่ 1: ป้ายเวลาเริ่ม + ป้ายคิว + เวลาเปิดไฟ ชิดซ้าย, ป้ายสถานะ ชิดขวา -->
                <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                  <div style="display:flex; align-items:center; gap:6px; min-width:0; flex-wrap:wrap;">
                    <span class="tabular-nums" style="background:#FEF3C7; color:#D97706; padding:2px 6px; border-radius:5px; font-weight:700; font-size:11.5px; display:inline-flex; align-items:center; gap:3px; white-space:nowrap; flex-shrink:0;">
                      <svg class="icon icon-sm" style="width:11px; height:11px;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline></svg>
                      <span>${startTimeStr} น.</span>
                    </span>
                    ${detailBadgeHtml}
                    <span class="tabular-nums" style="font-size:11px; color:#64748B; white-space:nowrap; flex-shrink:0;">เปิดไฟ ${effectivePrewarmTime} น.${(qInfo && qInfo.isChained) ? ' (ต่อเนื่อง)' : ''}</span>
                  </div>
                  <div style="flex-shrink:0; display:inline-flex; align-items:center;">
                    ${statusBadgeHtml}
                  </div>
                </div>

                <!-- บรรทัดที่ 2: ชื่อหัวข้อประกาศ ชิดซ้าย, ป้ายความยาวเสียง ชิดขวา -->
                <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                  <div style="font-size:13.5px; font-weight:600; color:#0F172A; line-height:1.3; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; min-width:0; flex:1;" title="${escapeHtml(ev.title)}">
                    ${escapeHtml(ev.title)}
                  </div>
                  <span class="tabular-nums" style="font-size:11px; color:#64748B; white-space:nowrap; flex-shrink:0;">${durationDisplay}</span>
                </div>

                <!-- บรรทัดที่ 3: ข้อความประกาศย่อ 1 บรรทัด -->
                <div style="font-size:12px; color:#64748B; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; min-width:0;" title="${escapeHtml(ev.text || ev.message || '-')}">
                  ${escapeHtml(ev.text || ev.message || '-')}
                </div>

                <!-- บรรทัดที่ 4: รายละเอียดสั้นๆ คู่กับปุ่มจัดการ -->
                <div style="border-top:1px solid #F1F5F9; padding-top:6px; margin-top:2px; display:flex; justify-content:space-between; align-items:center; gap:6px;">
                  <div style="font-size:11px; color:#64748B; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; min-width:0; flex:1;" title="${voiceMetaText}">
                    ${voiceMetaText}
                  </div>
                  <div style="display:flex; align-items:center; gap:4px; flex-shrink:0;">
                    ${toggleBtnHtml}
                    <button type="button" class="btn btn-action-edit" onclick="editScheduleInStudio(${ev.schedule_id})" title="แก้ไขรายการ" style="padding:2px 8px; height:24px; font-size:11px; font-weight:600;">แก้ไข</button>
                    <button type="button" class="btn btn-action-delete" onclick="deleteScheduleFromDetail(${ev.schedule_id})" title="ลบรายการประกาศ" style="padding:2px 8px; height:24px; width:auto; font-size:11px; font-weight:600;">ลบ</button>
                  </div>
                </div>
              </div>
            `;
          }
        });
      });
    }

    html += `</div>`;
    panel.innerHTML = html;
  }

  async function editScheduleInStudio(schedId) {

    let s = (appState.allSchedules || []).find(x => x.id === schedId);

    if (!s) {

      try {

        const res = await fetch("/api/schedules");

        if (res.ok) {

          appState.allSchedules = await res.json();

          s = appState.allSchedules.find(x => x.id === schedId);

        }

      } catch (e) {}

    }

    if (!s) {

      showSystemModal({

        type: "danger",

        title: "ไม่พบข้อมูล",

        message: "ไม่พบข้อมูลรายการประกาศที่ต้องการแก้ไข",

        confirmText: "ตกลง"

      });

      return;

    }

    // Switch to studio tab and ensure Schedule dispatch mode is active

    await switchMainTab("studio");
    if (typeof selectStudioDispatchMode === "function") {
      selectStudioDispatchMode("schedule");
    }

    // Populate Studio fields

    document.getElementById("schedTitleInput").value = s.title || "";

    const linkedPreset = (s.preset_id && Array.isArray(appState.presets))
      ? appState.presets.find(p => Number(p.id) === Number(s.preset_id))
      : null;
    if (linkedPreset && linkedPreset.is_audio_file) {
      studioState.isAudioFileMode = true;
      studioState.activeAudioPresetId = Number(linkedPreset.id);
      document.getElementById("studioTextMessage").value = "";
    } else {
      studioState.isAudioFileMode = false;
      studioState.activeAudioPresetId = null;
      document.getElementById("studioTextMessage").value = s.message || s.text || "";
    }

    // Voice

    const voiceVal = s.speaker_gender || s.voice || "female";

    setStudioVoice(voiceVal);

    // Speed

    let spVal = s.speed ? String(s.speed) : "1.20";

    if (!spVal.endsWith("x")) spVal = `${spVal}x`;

    if (spVal !== "1.20x" && spVal !== "1.00x" && spVal !== "0.92x") {

      spVal = "1.20x";

    }

    setStudioSpeed(spVal);

    // Chime & Repeats

    const useChime = (s.chime_rounds === undefined || s.chime_rounds === null) ? true : (s.chime_rounds > 0);

    setStudioChime(useChime);

    const repeatsVal = s.chime_rounds || s.repeats || 1;

    setStudioRepeats(repeatsVal);
    const useOutro = (s.use_outro === undefined || s.use_outro === null) ? true : (s.use_outro === 1 || s.use_outro === true);
    setStudioOutro(useOutro);

    // Parse time safely

    const { hour, minute } = parseTimeParts(s.scheduled_time || s.time || "08:00");

    const hEl = document.getElementById("schedHourSelect");

    const mEl = document.getElementById("schedMinuteSelect");

    if (hEl) hEl.value = hour;

    if (mEl) mEl.value = minute;

    // Pattern

    const pat = s.repeat_pattern || "daily";

    setStudioPattern(pat);

    if (pat === "once" && s.specific_date) {

      const spDateEl = document.getElementById("schedSpecificDateInput");

      if (spDateEl) spDateEl.value = s.specific_date;

    }

    const resolvedDays = (s.auto_disable_days !== undefined && s.auto_disable_days !== null)
      ? Number(s.auto_disable_days)
      : (s.auto_disable_weekly === 1 ? 7 : 0);
    setScheduleAutoDisableDays(resolvedDays);

    // Profile name
    const profSel = document.getElementById("schedProfileSelect");
    if (profSel) {
      const profVal = s.profile_name || "ตารางเรียนปกติ";
      if (!Array.from(profSel.options).some(opt => opt.value === profVal)) {
        const opt = document.createElement("option");
        opt.value = profVal;
        opt.textContent = profVal;
        profSel.appendChild(opt);
      }
      profSel.value = profVal;
    }

    // Multi-zone target nodes
    if (typeof setSelectedScheduleTargetNodes === "function") {
      setSelectedScheduleTargetNodes(s.target_nodes);
    }

    // Set editing state

    studioState.editingScheduleId = schedId;

    // Show editing banner with title

    const banner = document.getElementById("studioEditingBanner");

    const titleSpan = document.getElementById("studioEditingTitleText");

    if (banner) banner.style.display = "flex";

    if (titleSpan) titleSpan.innerText = s.title || "รายการประกาศ";

    // Update save button text

    const saveBtn = document.getElementById("btnSaveSchedule");

    if (saveBtn) {

      saveBtn.innerHTML = `

        <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"></path><polyline points="17 21 17 13 7 13 7 21"></polyline><polyline points="7 3 7 8 15 8"></polyline></svg>

        <span>บันทึกการแก้ไข</span>

      `;

    }

    onStudioTextInput();

    updatePreSaveSummary();

    window.scrollTo({ top: 0, behavior: "smooth" });

    showToast(`กำลังแก้ไขรายการ "${s.title}"`, "info");

  }

  async function toggleScheduleFromDetail(schedId) {

    await runWithLock("กำลังปรับปรุงสถานะรายการ...", async () => {

      try {

        const res = await fetch(`/api/schedules/${schedId}/toggle`, { method: "PATCH" });

        if (res.ok) {

          showToast("ปรับปรุงสถานะรายการประกาศเรียบร้อยแล้ว", "success");

          await loadCalendarEvents();

        } else {

          showToast("ไม่สามารถเปลี่ยนสถานะได้", "error");

        }

      } catch (e) {

        showToast("ไม่สามารถเปลี่ยนสถานะได้", "error");

      }

    });

  }

  async function deleteScheduleFromDetail(schedId) {

    showSystemModal({

      type: "danger",

      title: "ยืนยันการลบรายการประกาศ",

      message: "คุณต้องการลบรายการประกาศนี้ออกจากตารางเวลาใช่หรือไม่?",

      confirmText: "ลบรายการ",

      cancelText: "ยกเลิก",

      onConfirm: async () => {

        await runWithLock("กำลังลบรายการประกาศ...", async () => {

          try {

            const res = await fetch(`/api/schedules/${schedId}`, { method: "DELETE" });

            if (res.ok) {

              showToast("ลบรายการประกาศเรียบร้อยแล้ว", "success");

              await loadCalendarEvents();

            } else {

              showToast("ไม่สามารถลบรายการได้", "error");

            }

          } catch (e) {

            showToast("ไม่สามารถลบรายการได้", "error");

          }

        });

      }

    });

  }

