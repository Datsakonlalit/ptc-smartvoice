  // --- Tab 1: Calendar Controller ---

  async function setCalendarViewMode(mode, targetDate = null) {
    if (window.innerWidth <= 768) {
      mode = "list";
    }
    appState.calendarViewMode = mode;

    ["btnModeList", "btnModeDay", "btnModeWeek", "btnModeMonth"].forEach(id => {

      const el = document.getElementById(id);

      if (el) el.classList.remove("active");

    });

    const modeBtnMap = {
      list: "btnModeList",
      day: "btnModeDay",
      week: "btnModeWeek",
      month: "btnModeMonth",
    };
    const activeBtn = document.getElementById(modeBtnMap[mode] || "btnModeList");
    if (activeBtn) activeBtn.classList.add("active");
    if (targetDate) {
      appState.calendarDate = new Date(targetDate);
    }

    await loadCalendarEvents();

    if (mode === "day") {

      setTimeout(() => scrollToRedLine(true), 50);

    }

  }

  function scrollToRedLine(smooth = true) {

    const wrap = document.getElementById("dayTimelineWrapper");

    if (!wrap || appState.calendarViewMode !== "day") return;

    const now = new Date();

    const pad = n => String(n).padStart(2, "0");

    const d = appState.calendarDate;

    const curDateStr = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

    const todayDateStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;

    // เลื่อนเฉพาะเมื่ออยู่ในมุมมองของวันนี้เท่านั้น

    if (curDateStr !== todayDateStr) {
      wrap.scrollTop = 448; // เวลา 07:00 น. สำหรับวันอื่น
      return;
    }

    const marker = document.getElementById("currentTimelineMarker");
    let redLineTop = 0;
    if (marker && marker.offsetTop > 0) {
      redLineTop = marker.offsetTop;
    } else {
      const curHour = now.getHours();
      const curMin = now.getMinutes() + (now.getSeconds() / 60);
      const hourSlot = document.getElementById("timeline-hour-" + curHour);
      if (hourSlot) {
        redLineTop = Math.round(hourSlot.offsetTop + (curMin / 60) * hourSlot.offsetHeight);
      } else {
        const minutesPassed = curHour * 60 + curMin;
        redLineTop = Math.round((minutesPassed / 60) * 62);
      }
    }

    // เลื่อนให้เส้นแดงอยู่กึ่งกลางหน้าจอพอดี: Container.scrollTop = redLineTop - (Container.clientHeight / 2)
    const targetScroll = Math.max(0, Math.round(redLineTop - (wrap.clientHeight / 2)));
    if (smooth) {
      wrap.scrollTo({ top: targetScroll, behavior: "smooth" });
    } else {
      wrap.scrollTop = targetScroll;
    }
  }

  async function goToTodayCalendar() {

    appState.calendarDate = new Date();

    await loadCalendarEvents();

    if (appState.calendarViewMode === "day") {

      setTimeout(() => scrollToRedLine(true), 80);

    }

  }

  function calendarNavigate(delta) {

    const d = new Date(appState.calendarDate);

    if (appState.calendarViewMode === "day" || appState.calendarViewMode === "list") {

      d.setDate(d.getDate() + delta);

    } else if (appState.calendarViewMode === "week") {

      d.setDate(d.getDate() + (delta * 7));

    } else if (appState.calendarViewMode === "month") {

      d.setMonth(d.getMonth() + delta);

    }

    appState.calendarDate = d;

    loadCalendarEvents();

  }

  async function loadCalendarEvents() {

    const d = appState.calendarDate;

    const pad = n => String(n).padStart(2, "0");

    let sDate, eDate;

    if (appState.calendarViewMode === "day" || appState.calendarViewMode === "list") {

      const dateStr = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

      sDate = dateStr;

      eDate = dateStr;

    } else if (appState.calendarViewMode === "week") {

      const sw = new Date(d);

      sw.setDate(sw.getDate() - sw.getDay());

      const ew = new Date(sw);

      ew.setDate(ew.getDate() + 6);

      sDate = `${sw.getFullYear()}-${pad(sw.getMonth() + 1)}-${pad(sw.getDate())}`;

      eDate = `${ew.getFullYear()}-${pad(ew.getMonth() + 1)}-${pad(ew.getDate())}`;

    } else {

      const first = new Date(d.getFullYear(), d.getMonth(), 1);

      const last = new Date(d.getFullYear(), d.getMonth() + 1, 0);

      const startPad = new Date(first);

      startPad.setDate(startPad.getDate() - startPad.getDay());

      const endPad = new Date(last);

      endPad.setDate(endPad.getDate() + (6 - endPad.getDay()));

      sDate = `${startPad.getFullYear()}-${pad(startPad.getMonth() + 1)}-${pad(startPad.getDate())}`;

      eDate = `${endPad.getFullYear()}-${pad(endPad.getMonth() + 1)}-${pad(endPad.getDate())}`;

    }

    const reqSeq = (appState._calFetchSeq = (appState._calFetchSeq || 0) + 1);
    try {
      const [res, rawRes, holRes, pauseRes] = await Promise.all([
        fetch(`/api/schedules/calendar?start_date=${sDate}&end_date=${eDate}`),
        fetch("/api/schedules"),
        fetch("/api/holidays"),
        fetch("/api/system/pause"),
      ]);
      if (reqSeq !== appState._calFetchSeq) return;
      const [calData, rawData, holData, pData] = await Promise.all([
        res.ok ? res.json() : Promise.resolve(null),
        rawRes.ok ? rawRes.json() : Promise.resolve(null),
        holRes.ok ? holRes.json() : Promise.resolve(null),
        pauseRes.ok ? pauseRes.json() : Promise.resolve(null),
      ]);
      if (reqSeq !== appState._calFetchSeq) return;
      if (calData) appState.calendarEvents = calData;
      if (rawData) appState.allSchedules = rawData;
      if (holData) {
        appState.holidays = holData;
        updateHolidayButtonsBadge();
      }
      if (pData) {
        appState.isMasterPaused = !!pData.paused;
      }
    } catch (e) {}

    renderCalendar();

  }

  function updateCalendarSummaryStrip() {
    const d = appState.calendarDate;
    const now = new Date();
    const pad = n => String(n).padStart(2, "0");
    const curDateStr = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const todayDateStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    const dayEvents = (appState.calendarEvents || []).filter(e => e.date === curDateStr && (!window.__activeScheduleProfile || resolveEventProfileName(e) === window.__activeScheduleProfile));

    const totalEl = document.getElementById("calSummaryTotal");
    const totalSubEl = document.getElementById("calSummaryTotalSub");
    const pendEl = document.getElementById("calSummaryPending");
    const pendSubEl = document.getElementById("calSummaryPendingSub");
    const nextEl = document.getElementById("calSummaryNext");
    const nextSubEl = document.getElementById("calSummaryNextSub");

    const enabledEvents = dayEvents.filter(e => e.enabled !== 0 && e.enabled !== false && !e.is_suspended);
    const upcomingEvents = enabledEvents.filter(ev => {
      if (curDateStr > todayDateStr) return true;
      if (curDateStr < todayDateStr) return false;
      const [sH, sM, sS] = (ev.start_time || "00:00:00").split(":").map(Number);
      const evStart = new Date(d.getFullYear(), d.getMonth(), d.getDate(), sH, sM, sS || 0);
      return evStart >= now;
    }).sort((a, b) => String(a.start_time || "").localeCompare(String(b.start_time || "")));

    if (totalEl) totalEl.innerText = `${dayEvents.length} รายการ`;
    if (totalSubEl) totalSubEl.innerText = curDateStr === todayDateStr ? "รายการทั้งหมดในวันนี้" : `รายการทั้งหมดในวันที่เลือก`;
    if (pendEl) pendEl.innerText = `${upcomingEvents.length} รายการ`;
    if (pendSubEl) pendSubEl.innerText = enabledEvents.length > 0 ? `เปิดใช้งาน ${enabledEvents.length} จาก ${dayEvents.length} รายการ` : "ไม่มีรายการที่เปิดใช้งาน";

    if (upcomingEvents.length > 0) {
      const nxt = upcomingEvents[0];
      const nxtTime = (nxt.start_time || "00:00").substring(0, 5);
      if (nextEl) nextEl.innerText = `${nxtTime} น.`;
      if (nextSubEl) nextSubEl.innerText = nxt.title || "ประกาศเสียงตามสาย";
    } else {
      if (nextEl) nextEl.innerText = "ไม่มีรอบถัดไป";
      if (nextSubEl) nextSubEl.innerText = dayEvents.length > 0 ? "ดำเนินการครบทุกรอบแล้ว" : "ยังไม่มีรายการประกาศ";
    }
  }

  function renderListView() {
    const container = document.getElementById("calendarContainer");
    if (!container) return;
    const d = appState.calendarDate;
    const now = new Date();
    const pad = n => String(n).padStart(2, "0");
    const curDateStr = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const todayDateStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    const rawDayEvents = (appState.calendarEvents || []).filter(e => e.date === curDateStr);
    const dayQueueMap = computeDayQueueMap(rawDayEvents);
    const dayEvents = rawDayEvents
      .filter(e => matchesCalendarFilter(e, dayQueueMap, now, curDateStr, todayDateStr))
      .sort((a, b) => String(a.start_time || "").localeCompare(String(b.start_time || "")));

    if (dayEvents.length === 0) {
      container.innerHTML = `
        <div class="cal-list-view">
          <div class="cal-empty-card">
            <div class="cal-empty-title">ไม่มีรายการประกาศสำหรับวันที่เลือก</div>
            <div class="cal-empty-sub">คุณสามารถสร้างและตั้งเวลาประกาศใหม่ได้ทันทีจากหน้าสตูดิโอ</div>
            <button type="button" class="cal-text-btn primary" onclick="switchMainTab('studio')">ไปหน้าสตูดิโอเพื่อเพิ่มประกาศ</button>
          </div>
        </div>
      `;
      return;
    }

    const buckets = [
      { key: "morning", label: "ช่วงเช้า (06:00 - 11:59 น.)", minH: 6, maxH: 11, events: [] },
      { key: "afternoon", label: "ช่วงบ่าย (12:00 - 16:59 น.)", minH: 12, maxH: 16, events: [] },
      { key: "evening", label: "ช่วงเย็น/ค่ำ (17:00 - 23:59 น.)", minH: 17, maxH: 23, events: [] },
      { key: "dawn", label: "เช้ามืด (00:00 - 05:59 น.)", minH: 0, maxH: 5, events: [] },
    ];

    dayEvents.forEach(ev => {
      const h = parseInt((ev.start_time || "00:00").split(":")[0], 10);
      const target = buckets.find(b => h >= b.minH && h <= b.maxH) || buckets[0];
      target.events.push(ev);
    });

    let html = `<div class="cal-list-view">`;
    buckets.forEach(bucket => {
      if (bucket.events.length === 0) return;
      html += `
        <div class="cal-list-bucket">
          <div class="cal-list-bucket-head">
            <span>${bucket.label}</span>
            <span class="tabular-nums">${bucket.events.length} รายการ</span>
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
        const startTimeStr = (ev.start_time || "00:00").substring(0, 5);
        const prewarmTimeStr = (ev.prewarm_time || ev.start_time || "00:00").substring(0, 5);

        let borderColor = "#10B981";
        let statusText = "รอดำเนินการ";
        let statusBg = "#DCFCE7";
        let statusFg = "#166534";

        if (isPaused) {
          borderColor = "#94A3B8"; statusText = "ปิดชั่วคราว"; statusBg = "#F1F5F9"; statusFg = "#64748B";
        } else if (isSusp) {
          borderColor = "#D97706"; statusText = "งดวันหยุด"; statusBg = "#FEF3C7"; statusFg = "#B45309";
        } else {
          const isPast = (curDateStr < todayDateStr) || (curDateStr === todayDateStr && now > evEndDate);
          const isPreparing = (curDateStr === todayDateStr && now >= evPrewarmDate && now < evStartDate);
          const isBroadcasting = (curDateStr === todayDateStr && now >= evStartDate && now <= evEndDate);
          if (isPast) {
            borderColor = "#CBD5E1"; statusText = "ผ่านไปแล้ว"; statusBg = "#F1F5F9"; statusFg = "#64748B";
          } else if (isBroadcasting) {
            borderColor = "#DC2626"; statusText = "กำลังประกาศ"; statusBg = "#FEE2E2"; statusFg = "#B91C1C";
          } else if (isPreparing) {
            borderColor = "#F59E0B"; statusText = "กำลังเตรียมตัว"; statusBg = "#FEF3C7"; statusFg = "#B45309";
          }
        }

        const voiceShort = voiceDisplayName(ev.voice);
        const chimeLabel = (ev.use_chime === true || ev.use_chime === 1 || ev.use_chime === "true") ? "มีกริ่ง" : "ไม่มีกริ่ง";
        const repeatsLabel = `${ev.repeats || 1} รอบ`;
        const durLabel = `${Math.round(durationSec)} วินาที`;

        const toggleBtn = isPaused
          ? `<button type="button" class="cal-text-btn enable" onclick="toggleScheduleFromDetail(${ev.schedule_id})">เปิดใช้งาน</button>`
          : `<button type="button" class="cal-text-btn" onclick="toggleScheduleFromDetail(${ev.schedule_id})">ปิดชั่วคราว</button>`;

        const msgText = String(ev.message || ev.text || "").trim();
        const previewHtml = msgText ? `<div class="cal-list-preview">${escapeHtml(msgText)}</div>` : "";

        html += `
          <div class="cal-list-row" style="border-left-color:${borderColor};">
            <div class="cal-list-time-col">
              <div class="cal-list-time-main tabular-nums">${escapeHtml(startTimeStr)} น.</div>
              <div class="cal-list-time-sub tabular-nums">เปิดไฟ ${escapeHtml(prewarmTimeStr)} น.</div>
            </div>
            <div class="cal-list-info-col">
              <div class="cal-list-title-row">
                <span class="cal-list-title" style="cursor:pointer;" onclick="openScheduleQuickView(${ev.schedule_id})">${escapeHtml(ev.title || "ประกาศเสียงตามสาย")}</span>
                <span class="badge-pill" style="background:${statusBg}; color:${statusFg}; font-size:11px; padding:2px 9px; font-weight:700;">${statusText}</span>
              </div>
              ${previewHtml}
              <div class="cal-list-meta">${voiceShort} • ${chimeLabel} • ${repeatsLabel} • ความยาวประมาณ ${durLabel}</div>
            </div>
            <div class="cal-list-actions">
              <button type="button" class="cal-text-btn" onclick="openScheduleQuickView(${ev.schedule_id})">ดูรายละเอียด</button>
              ${toggleBtn}
              <button type="button" class="cal-text-btn" onclick="editScheduleInStudio(${ev.schedule_id})">แก้ไข</button>
              <button type="button" class="cal-text-btn danger" onclick="deleteScheduleFromDetail(${ev.schedule_id}, '${escapeHtml(String(ev.title || '').replace(/'/g, ''))}')">ลบ</button>
            </div>
          </div>
        `;
      });
      html += `</div>`;
    });
    html += `</div>`;
    container.innerHTML = html;
  }

  function openScheduleQuickView(schedId) {
    const modal = document.getElementById("scheduleQuickViewModal");
    if (!modal) return;
    const ev = (appState.calendarEvents || []).find(x => Number(x.schedule_id) === Number(schedId) || Number(x.id) === Number(schedId));
    const full = (appState.allSchedules || []).find(x => Number(x.id) === Number(schedId));
    const item = ev || full;
    if (!item) {
      editScheduleInStudio(schedId);
      return;
    }

    const title = item.title || "ประกาศเสียงตามสาย";
    const startTime = (item.start_time || (item.scheduled_time ? String(item.scheduled_time).split("T")[1] : "00:00") || "00:00").substring(0, 5);
    const prewarmTime = (item.prewarm_time || startTime).substring(0, 5);
    const durSec = Math.round(parseFloat(item.duration_sec || item.audio_duration || 10));
    const voiceText = voiceDisplayName(item.voice || item.speaker_gender);
    const chimeText = (item.use_chime === false || item.use_chime === 0 || item.use_chime === "false") ? "ไม่มีกริ่ง" : "มีกริ่ง";
    const repeatsText = `${item.repeats || 1} รอบ`;
    const isPaused = (item.enabled === 0 || item.enabled === false || item.is_enabled === 0);
    const statusText = item.is_suspended ? "งดวันหยุด" : (isPaused ? "ปิดชั่วคราว" : "เปิดใช้งาน");
    const msg = String((full && (full.message || full.text)) || item.message || item.text || "(ไม่มีข้อความ — เป็นไฟล์เสียงที่แนบไว้)").trim();

    document.getElementById("schedQvTitle").innerText = title;
    document.getElementById("schedQvMessage").innerText = msg;
    document.getElementById("schedQvMetaGrid").innerHTML = `
      <div class="sched-qv-meta-item"><span class="sched-qv-meta-label">เวลาเริ่มประกาศ</span><span class="sched-qv-meta-val tabular-nums">${escapeHtml(startTime)} น.</span></div>
      <div class="sched-qv-meta-item"><span class="sched-qv-meta-label">เปิดไฟลำโพง</span><span class="sched-qv-meta-val tabular-nums">${escapeHtml(prewarmTime)} น.</span></div>
      <div class="sched-qv-meta-item"><span class="sched-qv-meta-label">รูปแบบเสียง</span><span class="sched-qv-meta-val">${voiceText} • ${chimeText}</span></div>
      <div class="sched-qv-meta-item"><span class="sched-qv-meta-label">จำนวนรอบ / ความยาว</span><span class="sched-qv-meta-val tabular-nums">${repeatsText} • ${durSec} วิ</span></div>
      <div class="sched-qv-meta-item"><span class="sched-qv-meta-label">สถานะปัจจุบัน</span><span class="sched-qv-meta-val">${statusText}</span></div>
    `;
    const sid = Number(item.schedule_id || item.id);
    const toggleLabel = isPaused ? "เปิดใช้งาน" : "ปิดชั่วคราว";
    const toggleCls = isPaused ? "cal-text-btn enable" : "cal-text-btn";
    document.getElementById("schedQvFooter").innerHTML = `
      <button type="button" class="cal-text-btn" onclick="closeScheduleQuickView()">ปิดหน้าต่าง</button>
      <button type="button" class="${toggleCls}" onclick="closeScheduleQuickView(); toggleScheduleFromDetail(${sid});">${toggleLabel}</button>
      <button type="button" class="cal-text-btn primary" onclick="closeScheduleQuickView(); editScheduleInStudio(${sid});">แก้ไขในสตูดิโอ</button>
      <button type="button" class="cal-text-btn danger" onclick="closeScheduleQuickView(); deleteScheduleFromDetail(${sid});">ลบรายการ</button>
    `;
    modal.classList.add("active");
  }

  function closeScheduleQuickView() {
    const modal = document.getElementById("scheduleQuickViewModal");
    if (modal) modal.classList.remove("active");
  }
  window.openScheduleQuickView = openScheduleQuickView;
  window.closeScheduleQuickView = closeScheduleQuickView;

  let _calResizeTimer = null;
  window.addEventListener("resize", () => {
    if (_calResizeTimer) clearTimeout(_calResizeTimer);
    _calResizeTimer = setTimeout(() => {
      if (window.innerWidth <= 768 && appState && appState.calendarViewMode !== "list") {
        setCalendarViewMode("list");
      }
    }, 120);
  });

  function renderCalendar() {
    if (window.innerWidth <= 768 && appState.calendarViewMode !== "list") {
      appState.calendarViewMode = "list";
      ["btnModeList", "btnModeDay", "btnModeWeek", "btnModeMonth"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.classList.toggle("active", id === "btnModeList");
      });
    }
    const d = appState.calendarDate;
    const now = new Date();
    const todayIndicator = document.getElementById("todaySystemIndicator");
    if (todayIndicator) {
      todayIndicator.innerText = `วันนี้: ${THAI_DAYS_FULL[now.getDay()]}ที่ ${now.getDate()} ${THAI_MONTHS_SHORT[now.getMonth()]}`;
    }

    const layoutWrap = document.getElementById("calendarLayoutWrapper");
    const showSideBtn = document.getElementById("btnShowSidePanel");
    const summaryStrip = document.getElementById("calendarSummaryStrip");
    if (layoutWrap) {
      layoutWrap.classList.toggle("mode-list", appState.calendarViewMode === "list");
    }
    if (summaryStrip) {
      summaryStrip.classList.toggle("compact-strip", appState.calendarViewMode !== "list");
    }
    if (showSideBtn && appState.calendarViewMode === "list") {
      showSideBtn.style.display = "none";
    }

    const headerTitle = document.getElementById("calendarDateHeader");

    if (appState.calendarViewMode === "list") {
      headerTitle.innerText = `${THAI_DAYS_FULL[d.getDay()]}ที่ ${d.getDate()} ${THAI_MONTHS_FULL[d.getMonth()]} ${d.getFullYear() + 543}`;
      renderListView();
    } else if (appState.calendarViewMode === "day") {

      headerTitle.innerText = `${THAI_DAYS_FULL[d.getDay()]}ที่ ${d.getDate()} ${THAI_MONTHS_FULL[d.getMonth()]} ${d.getFullYear() + 543}`;

      renderDayView();

    } else if (appState.calendarViewMode === "week") {

      const sw = new Date(d);

      sw.setDate(sw.getDate() - sw.getDay());

      const ew = new Date(sw);

      ew.setDate(ew.getDate() + 6);

      headerTitle.innerText = `สัปดาห์: ${sw.getDate()} ${THAI_MONTHS_FULL[sw.getMonth()]} - ${ew.getDate()} ${THAI_MONTHS_FULL[ew.getMonth()]} ${ew.getFullYear() + 543}`;

      renderWeekView(sw);

    } else if (appState.calendarViewMode === "month") {

      headerTitle.innerText = `เดือน${THAI_MONTHS_FULL[d.getMonth()]} ${d.getFullYear() + 543}`;

      renderMonthView();

    }

    // Always update summary strip, holiday warning banner and daily detail panel

    updateCalendarSummaryStrip();

    updateCalendarHolidayBanner();

    renderDailyDetailPanel();

  }

  // --- Sequential Queue Computation for Calendar & Panels ---
  function computeDayQueueMap(dayEvents) {
    if (!dayEvents || dayEvents.length === 0) return new Map();
    const timeToSec = (timeStr) => {
      if (!timeStr) return 0;
      const parts = String(timeStr).split(":").map(Number);
      return (parts[0] || 0) * 3600 + (parts[1] || 0) * 60 + (parts[2] || 0);
    };
    const secToHHMMSS = (sec) => {
      sec = ((Math.round(sec) % 86400) + 86400) % 86400;
      const h = Math.floor(sec / 3600);
      const m = Math.floor((sec % 3600) / 60);
      const s = sec % 60;
      const pad = n => String(n).padStart(2, "0");
      return `${pad(h)}:${pad(m)}:${pad(s)}`;
    };

    const sorted = [...dayEvents].sort((a, b) => {
      const tA = timeToSec(a.start_time);
      const tB = timeToSec(b.start_time);
      if (tA !== tB) return tA - tB;
      const qA = a.queue_order || 1;
      const qB = b.queue_order || 1;
      if (qA !== qB) return qA - qB;
      return (a.schedule_id || a.id || 0) - (b.schedule_id || b.id || 0);
    });

    const resultMap = new Map();

    const processChain = (chain) => {
      if (chain.length === 0) return;
      if (chain.length === 1 && (!chain[0].queue_order || chain[0].queue_order <= 1)) {
        const ev = chain[0];
        const info = {
          queueNumber: 1,
          isChained: false,
          badgeText: null,
          actualStartTimeStr: (ev.start_time || "00:00:00").substring(0, 8),
          firstPrewarmTimeStr: (ev.prewarm_time || ev.start_time || "00:00").substring(0, 5),
          badgeHtml: "",
          detailBadgeHtml: ""
        };
        if (ev.id) resultMap.set(ev.id, info);
        if (ev.schedule_id) resultMap.set(ev.schedule_id, info);
        return;
      }

      const firstEv = chain[0];
      const firstStartSec = timeToSec(firstEv.start_time);
      const firstPrewarmStr = (firstEv.prewarm_time || firstEv.start_time || "00:00").substring(0, 5);
      let currentActualSec = firstStartSec;

      chain.forEach((ev, idx) => {
        const qNum = (ev.queue_order && ev.queue_order > 1) ? ev.queue_order : (idx + 1);
        const isChained = idx > 0 || (ev.queue_order && ev.queue_order > 1) || !!ev.is_chained;
        const isChainedGroup = chain.length > 1;
        const dur = parseFloat(ev.duration_sec || 0);
        let actualStartTimeStr;
        let badgeText;
        let badgeClass = "queue-chained";
        let badgeBg = "#ECFDF5";
        let badgeColor = "#047857";
        let badgeBorder = "#A7F3D0";
        let badgeSvg = `<polyline points="13 17 18 12 13 7"></polyline><polyline points="6 17 11 12 6 7"></polyline>`;

        if (!isChainedGroup) {
          actualStartTimeStr = ev.estimated_actual_start_time || (ev.start_time || "00:00:00").substring(0, 8);
          badgeText = "คิว 1";
          currentActualSec += dur;
        } else if (idx === 0) {
          actualStartTimeStr = ev.estimated_actual_start_time || (ev.start_time || "00:00:00").substring(0, 8);
          badgeText = "คิว 1";
          badgeClass = "queue-first";
          badgeBg = "#E0F2FE";
          badgeColor = "#0369A1";
          badgeBorder = "#BAE6FD";
          badgeSvg = `<circle cx="12" cy="12" r="9"></circle><polygon points="10 8 16 12 10 16 10 8" fill="#0369A1"></polygon>`;
          currentActualSec += dur;
        } else if (idx === chain.length - 1) {
          currentActualSec += 2.0; // 2.0s transition gap
          actualStartTimeStr = ev.estimated_actual_start_time || secToHHMMSS(currentActualSec);
          badgeText = `คิว ${qNum}`;
          badgeClass = "queue-last";
          badgeBg = "#FEF3C7";
          badgeColor = "#B45309";
          badgeBorder = "#FDE68A";
          badgeSvg = `<circle cx="12" cy="12" r="9"></circle><rect x="9" y="9" width="6" height="6" fill="#B45309"></rect>`;
          currentActualSec += dur;
        } else {
          currentActualSec += 2.0; // 2.0s transition gap
          actualStartTimeStr = ev.estimated_actual_start_time || secToHHMMSS(currentActualSec);
          badgeText = `คิว ${qNum}`;
          badgeClass = "queue-chained";
          badgeBg = "#ECFDF5";
          badgeColor = "#047857";
          badgeBorder = "#A7F3D0";
          badgeSvg = `<polyline points="13 17 18 12 13 7"></polyline><polyline points="6 17 11 12 6 7"></polyline>`;
          currentActualSec += dur;
        }

        const badgeHtml = !isChainedGroup
          ? `<span class="badge-queue queue-1 tabular-nums" style="font-size:10px; padding:1px 5px; border-radius:4px; font-weight:700; background:#E0F2FE; color:#0369A1; border:1px solid #BAE6FD; white-space:nowrap; flex-shrink:0;">คิว 1</span>`
          : `<span class="badge-queue ${badgeClass} tabular-nums" style="font-size:10px; padding:1px 5px; border-radius:4px; font-weight:700; background:${badgeBg}; color:${badgeColor}; border:1px solid ${badgeBorder}; white-space:nowrap; flex-shrink:0;">${escapeHtml(badgeText)}</span>`;

        const detailBadgeHtml = !isChainedGroup
          ? `<span class="badge-queue queue-1 tabular-nums" style="background:#E0F2FE; color:#0369A1; border:1px solid #BAE6FD; padding:2px 6px; border-radius:5px; font-weight:700; font-size:11px; display:inline-flex; align-items:center; gap:3px; white-space:nowrap; flex-shrink:0;">คิว 1</span>`
          : `<span class="badge-queue ${badgeClass} tabular-nums" style="background:${badgeBg}; color:${badgeColor}; border:1px solid ${badgeBorder}; padding:2px 6px; border-radius:5px; font-weight:700; font-size:11px; display:inline-flex; align-items:center; gap:3px; white-space:nowrap; flex-shrink:0;"><svg class="icon icon-sm" style="width:11px; height:11px;" viewBox="0 0 24 24">${badgeSvg}</svg>${escapeHtml(badgeText)}</span>`;

        const info = {
          queueNumber: qNum,
          isChained: isChained,
          isChainedGroup: isChainedGroup,
          chainId: `chain_${(firstEv.start_time || "00:00").substring(0, 5).replace(':', '')}`,
          isFirstInChain: (idx === 0 && isChainedGroup),
          isLastInChain: (idx === chain.length - 1 && isChainedGroup),
          chainIndex: idx,
          chainTotalCount: chain.length,
          chainStartTime: (firstEv.start_time || "00:00").substring(0, 5),
          badgeText: badgeText,
          actualStartTimeStr: actualStartTimeStr,
          firstPrewarmTimeStr: firstPrewarmStr,
          badgeHtml: badgeHtml,
          detailBadgeHtml: detailBadgeHtml
        };
        if (ev.id) resultMap.set(ev.id, info);
        if (ev.schedule_id) resultMap.set(ev.schedule_id, info);
      });
    };

    let currentChain = [];
    for (let i = 0; i < sorted.length; i++) {
      const ev = sorted[i];
      if (currentChain.length === 0) {
        currentChain.push(ev);
      } else {
        const prev = currentChain[currentChain.length - 1];
        const prevStartSec = timeToSec(prev.start_time);
        const currStartSec = timeToSec(ev.start_time);
        const prevDur = parseFloat(prev.duration_sec || 0);
        const sameSlot = Math.floor(prevStartSec / 60) === Math.floor(currStartSec / 60);
        const overlaps = currStartSec < (prevStartSec + prevDur + 60);
        const isChainedOrder = (ev.queue_order && ev.queue_order > 1);
        if (sameSlot || (overlaps && isChainedOrder) || (sameSlot && isChainedOrder)) {
          currentChain.push(ev);
        } else {
          processChain(currentChain);
          currentChain = [ev];
        }
      }
    }
    processChain(currentChain);
    return resultMap;
  }

  function renderDayView() {
    const container = document.getElementById("calendarContainer");
    const d = appState.calendarDate;
    const now = new Date();
    const pad = n => String(n).padStart(2, "0");
    const dateStr = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const todayDateStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    const isToday = (dateStr === todayDateStr);
    const currentHourNow = now.getHours();

    const rawDayEvents = (appState.calendarEvents || []).filter(e => e.date === dateStr);
    const dayQueueMap = computeDayQueueMap(rawDayEvents);
    const dayEvents = rawDayEvents.filter(e => matchesCalendarFilter(e, dayQueueMap, now, dateStr, todayDateStr));

    updateHideEmptyHoursButton();

    let html = `<div class="timeline-wrap" id="dayTimelineWrapper">`;

    // Helper to safely extract event start time string
    const getEvStartTime = (ev) => {
      if (!ev) return "00:00:00";
      if (typeof ev.start_time === "string" && ev.start_time) return ev.start_time;
      if (typeof ev.scheduled_time === "string" && ev.scheduled_time) {
        return ev.scheduled_time.includes("T") ? (ev.scheduled_time.split("T")[1] || "00:00:00") : ev.scheduled_time;
      }
      if (typeof ev.time === "string" && ev.time) return ev.time;
      return "00:00:00";
    };

    // 24 Hour Rows (00:00 - 23:00) with dynamic height & Peak-Hour Cluster
    for (let h = 0; h < 24; h++) {
      const hStr = `${pad(h)}:00 น.`;
      const evsInHour = dayEvents.filter(ev => {
        const st = getEvStartTime(ev);
        return parseInt((st || "00:00:00").split(":")[0] || "0", 10) === h;
      });
      evsInHour.sort((a, b) => {
        const stA = getEvStartTime(a);
        const stB = getEvStartTime(b);
        const tCmp = stA.localeCompare(stB);
        if (tCmp !== 0) return tCmp;
        const qA = a.queue_order || 1;
        const qB = b.queue_order || 1;
        if (qA !== qB) return qA - qB;
        return (a.schedule_id || a.id || 0) - (b.schedule_id || b.id || 0);
      });

      // Hide empty hour logic: if hideEmptyHours is ON and hour has 0 events and not current live hour of today
      const isCurLiveHour = (isToday && h === currentHourNow);
      if (appState.hideEmptyHours && evsInHour.length === 0 && !isCurLiveHour) {
        continue;
      }

      html += `
        <div class="timeline-hour-slot" id="timeline-hour-${h}" onclick="openStudioWithSlot('${dateStr}', ${h}, 0)" title="+ คลิกเพื่อตั้งประกาศเวลา ${pad(h)}:00 น.">
          <div class="hour-label tabular-nums">${hStr}</div>
          <div class="hour-lane" id="hour-lane-${h}">
      `;

      if (evsInHour.length === 0) {
        html += `<div class="hour-slot-hint">+ คลิกเพื่อตั้งประกาศเวลา ${pad(h)}:00 น.</div>`;
      } else {
        const totalEvs = evsInHour.length;
        const isExpanded = !!(appState.expandedHours && appState.expandedHours[h]);

        const renderSingleCard = (ev) => {
          const isSusp = ev.is_suspended;
          const isDisabled = !ev.enabled;
          const durationSec = parseFloat(ev.duration_sec || ev.audio_duration || 10);
          const [sH, sM, sS] = (ev.start_time || "00:00:00").split(":").map(Number);
          const evStartDate = new Date(d.getFullYear(), d.getMonth(), d.getDate(), sH, sM, sS || 0);
          const [pH, pM, pS] = (ev.prewarm_time || ev.start_time || "00:00:00").split(":").map(Number);
          const evPrewarmDate = new Date(d.getFullYear(), d.getMonth(), d.getDate(), pH, pM, pS || 0);
          const evEndDate = new Date(evStartDate.getTime() + (durationSec * 1000));

          const isPast = (dateStr < todayDateStr) || (dateStr === todayDateStr && now > evEndDate);
          const isPreparing = (dateStr === todayDateStr && now >= evPrewarmDate && now < evStartDate);
          const isBroadcasting = (dateStr === todayDateStr && now >= evStartDate && now <= evEndDate);
          const qInfo = dayQueueMap.get(ev.id) || dayQueueMap.get(ev.schedule_id);
          const isChained = !!(qInfo && (qInfo.isChained || qInfo.isChainedGroup));

          let pillColor = '#10B981';
          let cardBg = '#FFFFFF';
          let cardOpacity = '1';

          if (isDisabled || isSusp) {
            pillColor = '#94A3B8';
            cardBg = '#F8FAFC';
            cardOpacity = '0.85';
          } else if (isPast) {
            pillColor = '#CBD5E1';
            cardBg = '#F8FAFC';
            cardOpacity = '0.78';
          } else if (isBroadcasting || isPreparing) {
            pillColor = '#F59E0B';
            cardBg = '#FFFBEB';
          } else if (isChained) {
            pillColor = '#2563EB';
            cardBg = '#EFF6FF';
          }

          let cardClass = "timeline-event-card";
          if (isSusp) cardClass += " suspended";
          else if (isDisabled) cardClass += " disabled";

          const voiceLabel = voiceDisplayName(ev.voice || ev.speaker_gender);
          const durationText = (ev.duration_sec ? parseFloat(ev.duration_sec).toFixed(0) : "0") + " วิ";
          const queueBadgeHtml = (qInfo && qInfo.badgeHtml) ? qInfo.badgeHtml : "";
          const cardTitleTip = escapeHtml(ev.title) + ((qInfo && qInfo.badgeText) ? ` (${qInfo.badgeText})` : "");

          return `
            <div class="${cardClass} tl-v2-card" onclick="event.stopPropagation(); openScheduleQuickView(${ev.schedule_id})" style="position:relative; background:${cardBg}; opacity:${cardOpacity};" title="คลิกเพื่ออ่านรายละเอียดทั้งหมด: ${cardTitleTip}">
              <span class="status-inset-pill" style="position:absolute; left:5px; top:7px; bottom:7px; width:4px; border-radius:99px; background:${pillColor}; pointer-events:none;"></span>
              <div class="tl-v2-head">
                <div style="display:flex; align-items:center; gap:6px; min-width:0; flex-wrap:wrap;">
                  <span class="card-time tabular-nums" style="color:#B45309; font-weight:800; font-size:12.5px;">${(ev.start_time || "00:00").substring(0, 5)} น.</span>
                  ${queueBadgeHtml}
                </div>
                <span class="tl-v2-meta-pill tabular-nums">${voiceLabel} • ${durationText}</span>
              </div>
              <div class="tl-v2-title">${escapeHtml(ev.title)}</div>
            </div>
          `;
        };

        if (totalEvs <= 3) {
          const gridClass = totalEvs === 1 ? "items-1" : (totalEvs === 2 ? "items-2" : "items-3");
          html += `<div class="timeline-multi-grid ${gridClass}">`;
          evsInHour.forEach(ev => {
            html += renderSingleCard(ev);
          });
          html += `</div>`;
        } else {
          if (!isExpanded) {
            html += `<div class="timeline-multi-grid cluster-grid">`;
            html += renderSingleCard(evsInHour[0]);
            html += renderSingleCard(evsInHour[1]);
            html += `
              <div class="timeline-event-card tl-v2-card peak-hour-cluster-card" onclick="event.stopPropagation(); toggleHourExpanded(${h})" style="background:#FFF1F2; border-color:#FECDD3 !important; justify-content:center;" title="คลิกเพื่อขยายดูทั้งหมด ${totalEvs} รายการในชั่วโมงนี้">
                <div style="font-size:13px; font-weight:800; color:#8B0016;">มีเพิ่มเติมอีก ${totalEvs - 2} รายการในชั่วโมงนี้</div>
                <div style="font-size:11.5px; color:#9F1239; font-weight:600;">คลิกเพื่อขยายดูทั้งหมด (รวม ${totalEvs} รายการ)</div>
              </div>
            `;
            html += `</div>`;
          } else {
            html += `<div class="timeline-multi-grid cluster-grid">`;
            evsInHour.forEach(ev => {
              html += renderSingleCard(ev);
            });
            html += `</div>`;
            html += `
              <div style="display:flex; justify-content:flex-start; margin-top:6px;">
                <button type="button" class="cal-text-btn" onclick="event.stopPropagation(); toggleHourExpanded(${h})">ย่อรายการในชั่วโมงนี้ (แสดง 2 รายการแรก)</button>
              </div>
            `;
          }
        }
      }

      html += `</div></div>`;
    }

    html += `</div>`;
    container.innerHTML = html;

    // Red Line Indicator
    updateCurrentTimeLine();
    setTimeout(() => scrollToRedLine(false), 50);
  }

  function onTimelineCardClicked(schedId) {
    toggleCalendarSidePanel(false);
    const detailCard = document.getElementById("daily-detail-card-" + schedId);
    if (detailCard && detailCard.offsetParent !== null) {
      detailCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
      detailCard.style.transition = "box-shadow 0.25s ease, border-color 0.25s ease";
      detailCard.style.boxShadow = "0 0 0 3px rgba(139, 0, 22, 0.35)";
      detailCard.style.borderColor = "#8B0016";
      setTimeout(() => {
        detailCard.style.boxShadow = "";
        detailCard.style.borderColor = "";
      }, 1600);
    } else {
      editScheduleInStudio(schedId);
    }
  }

  function toggleHourExpanded(h) {
    if (!appState.expandedHours) appState.expandedHours = {};
    appState.expandedHours[h] = !appState.expandedHours[h];
    renderDayView();
  }

  function updateCurrentTimeLine() {
    if (appState.calendarViewMode !== "day") return;
    const wrap = document.getElementById("dayTimelineWrapper");
    if (!wrap) return;

    // Check if viewing today (using synchronized master clock)
    const pad = n => String(n).padStart(2, "0");
    const d = appState.calendarDate;
    const now = getMasterClockDate();
    const curDateStr = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const todayDateStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;

    let lineEl = document.getElementById("currentTimelineMarker");
    if (curDateStr !== todayDateStr) {
      if (lineEl) lineEl.remove();
      return;
    }

    const curHour = now.getHours();
    const curMin = now.getMinutes() + (now.getSeconds() / 60);
    const hourSlot = document.getElementById("timeline-hour-" + curHour);

    let topPx = 0;
    if (hourSlot && hourSlot.offsetHeight > 0) {
      topPx = Math.round(hourSlot.offsetTop + (curMin / 60) * hourSlot.offsetHeight);
    } else {
      const minutesPassed = curHour * 60 + curMin;
      topPx = Math.round((minutesPassed / 60) * 62);
    }

    const curTimeFormatted = `${pad(now.getHours())}:${pad(now.getMinutes())} น.`;

    if (!lineEl) {
      lineEl = document.createElement("div");
      lineEl.id = "currentTimelineMarker";
      lineEl.className = "current-time-marker";
      wrap.appendChild(lineEl);
    }
    lineEl.style.top = `${topPx}px`;
    lineEl.innerHTML = `<span class="current-time-tag"><svg class="icon icon-sm" style="width:12px; height:12px; stroke:#FFFFFF;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline></svg>ขณะนี้ ${curTimeFormatted}</span>`;
  }

  function renderWeekView(startOfWeek) {
    const container = document.getElementById("calendarContainer");
    const pad = n => String(n).padStart(2, "0");
    const now = new Date();
    const todayDateStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    const selectedDate = appState.calendarDate;
    const selectedDateStr = `${selectedDate.getFullYear()}-${pad(selectedDate.getMonth() + 1)}-${pad(selectedDate.getDate())}`;

    let headerHtml = `<div class="month-day-headers week-day-headers" style="height:40px; max-height:48px;">`;
    for (let i = 0; i < 7; i++) {
      const cur = new Date(startOfWeek);
      cur.setDate(cur.getDate() + i);
      const curDateStr = `${cur.getFullYear()}-${pad(cur.getMonth() + 1)}-${pad(cur.getDate())}`;
      const isToday = (curDateStr === todayDateStr);
      const isSelected = (curDateStr === selectedDateStr);

      let headerStyle = "cursor:pointer; display:flex; flex-direction:row; align-items:center; justify-content:center; gap:6px; height:40px; max-height:48px; padding:6px 8px; transition:all 0.15s ease; position:relative; box-sizing:border-box; white-space:nowrap; overflow:hidden;";
      let todayBadge = "";

      if (isToday) {
        headerStyle += "background:#9B1C1C; color:#FFFFFF; border-top:3px solid #740717; border-radius:6px 6px 0 0; font-weight:700;";
        todayBadge = `<span class="badge-pill week-today-badge" style="background:#FFFFFF; color:#9B1C1C; font-size:10px; padding:1px 5px; border-radius:99px; font-weight:700; line-height:13px; flex-shrink:0;">วันนี้</span>`;
      } else if (isSelected) {
        headerStyle += "background:#FEF2F2; color:#9B1C1C; border-top:3px solid #9B1C1C; font-weight:700;";
      }

      headerHtml += `
        <div class="week-header-cell ${isToday ? 'current-today' : ''}" style="${headerStyle}" onclick="onDateCellDirectClicked('${cur.toISOString()}')" title="คลิกเพื่อดูรายละเอียดวันที่ ${cur.getDate()}">
          <span style="font-size:12.5px; font-weight:600; ${isToday ? 'color:#FFFFFF;' : ''}">${THAI_DAYS_SHORT[cur.getDay()]} ${cur.getDate()}</span>
          ${todayBadge}
        </div>
      `;
    }
    headerHtml += `</div>`;

    let bodyHtml = `<div class="week-cells-grid" style="display:grid; grid-template-columns:repeat(7, minmax(0, 1fr)); width:100%; flex:1; min-height:460px; overflow-y:auto; box-sizing:border-box;">`;
    for (let i = 0; i < 7; i++) {
      const cur = new Date(startOfWeek);
      cur.setDate(cur.getDate() + i);
      const curDateStr = `${cur.getFullYear()}-${pad(cur.getMonth() + 1)}-${pad(cur.getDate())}`;
      const isToday = (curDateStr === todayDateStr);
      const isSelected = (curDateStr === selectedDateStr);

      const rawSlotEvents = (appState.calendarEvents || []).filter(e => e.date === curDateStr);
      const slotQueueMap = computeDayQueueMap(rawSlotEvents);
      const slotEvents = rawSlotEvents.filter(e => matchesCalendarFilter(e, slotQueueMap, now, curDateStr, todayDateStr));

      let cellStyle = "cursor:pointer; display:flex; flex-direction:column; gap:4px; padding:6px; min-height:420px; height:auto; box-sizing:border-box; transition:background 0.12s ease; position:relative;";
      if (isToday) {
        cellStyle += "background:#FFFBFB; border:1px solid #FECDD3; border-top:none;";
        if (isSelected) {
          cellStyle += "outline:2px solid #9B1C1C; outline-offset:-2px;";
        }
      } else if (isSelected) {
        cellStyle += "background:#FFFFFF; border:2px solid #9B1C1C; border-top:none;";
      } else {
        cellStyle += "background:#FFFFFF; border:1px solid var(--border-subtle); border-top:none;";
      }

      bodyHtml += `
        <div class="month-cell week-cell ${isToday ? 'current-today' : ''}" style="${cellStyle}" onclick="onDateCellDirectClicked('${cur.toISOString()}')" title="คลิกเพื่อดูรายละเอียดวันที่ ${cur.getDate()}">
          <div style="display:flex; flex-direction:column; gap:4px; width:100%;">
            ${slotEvents.map(ev => {
              const qInfo = slotQueueMap.get(ev.id) || slotQueueMap.get(ev.schedule_id);
              const durationSec = parseFloat(ev.duration_sec || ev.audio_duration || 10);
              const [sH, sM, sS] = (ev.start_time || "00:00:00").split(":").map(Number);
              const evStartDate = new Date(cur.getFullYear(), cur.getMonth(), cur.getDate(), sH, sM, sS || 0);
              const [pH, pM, pS] = (ev.prewarm_time || ev.start_time || "00:00:00").split(":").map(Number);
              const evPrewarmDate = new Date(cur.getFullYear(), cur.getMonth(), cur.getDate(), pH, pM, pS || 0);
              const evEndDate = new Date(evStartDate.getTime() + (durationSec * 1000));

              const isPaused = (ev.enabled === 0 || ev.enabled === false);
              const isSusp = !!ev.is_suspended;
              const isPast = (curDateStr < todayDateStr) || (curDateStr === todayDateStr && now > evEndDate);
              const isPreparing = (curDateStr === todayDateStr && now >= evPrewarmDate && now < evStartDate);
              const isBroadcasting = (curDateStr === todayDateStr && now >= evStartDate && now <= evEndDate);
              const isChained = !!(qInfo && qInfo.isChained);

              let pillColor = '#10B981';
              let evBg = '#FFFFFF';
              let evOpacity = '1';

              if (isPaused || isSusp) {
                pillColor = '#94A3B8';
                evBg = '#F8FAFC';
                evOpacity = '0.85';
              } else if (isPast) {
                pillColor = '#CBD5E1';
                evBg = '#F8FAFC';
                evOpacity = '0.78';
              } else if (isBroadcasting || isPreparing) {
                pillColor = '#F59E0B';
                evBg = '#FFFBEB';
              } else if (isChained) {
                pillColor = '#2563EB';
                evBg = '#EFF6FF';
              }

              return `
                <div class="month-event-item" onclick="event.stopPropagation(); onDateCellDirectClicked('${cur.toISOString()}')" style="position:relative; padding:3px 6px 3px 15px; border:1px solid #E2E8F0; border-radius:6px; background:${evBg}; opacity:${evOpacity}; display:flex; align-items:center; gap:6px; min-width:0;" title="คลิกเพื่อดูรายละเอียด: ${escapeHtml(ev.title)}">
                  <span class="status-inset-pill" style="position:absolute; left:4px; top:3px; bottom:3px; width:3px; border-radius:99px; background:${pillColor}; pointer-events:none;"></span>
                  <span class="tabular-nums" style="font-weight:700; color:#475569; font-size:10.5px; flex-shrink:0;">${(ev.start_time || "00:00").substring(0, 5)}</span>
                  <span class="event-title-text" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap; flex:1; min-width:0; font-weight:500; color:var(--text-primary);">${escapeHtml(ev.title)}</span>
                </div>
              `;
            }).join("")}
          </div>
        </div>
      `;
    }
    bodyHtml += `</div>`;
    container.innerHTML = `<div class="month-grid-table week-view-table">${headerHtml}${bodyHtml}</div>`;
  }

  
  // --- Quick Filter & Search Handlers ---
  function renderCurrentCalendarView() {
    renderCalendar();
  }

  

  

  

  

  function updateHideEmptyHoursButton() {
    const btn = document.getElementById("btnToggleHideEmpty");
    const textSpan = document.getElementById("textToggleHideEmpty");
    if (!btn) return;
    const isHidden = !!appState.hideEmptyHours;
    btn.classList.toggle("active", isHidden);
    if (textSpan) {
      textSpan.innerText = isHidden ? "แสดงทุกชั่วโมง" : "ซ่อนชั่วโมงว่าง";
    }
  }

  

  function matchesCalendarFilter(ev, dayQueueMap, now, curDateStr, todayDateStr) {
    // 0. Schedule Profile Filter
    if (window.__activeScheduleProfile) {
      const evProfile = resolveEventProfileName(ev);
      if (evProfile !== window.__activeScheduleProfile) return false;
    }

    // 1. Search Query
    if (appState.calSearchQuery) {
      const q = appState.calSearchQuery;
      const titleMatch = (ev.title || "").toLowerCase().includes(q);
      const msgMatch = (ev.text || ev.message || "").toLowerCase().includes(q);
      if (!titleMatch && !msgMatch) return false;
    }

    // 2. Status Filter
    if (!appState.calStatusFilter || appState.calStatusFilter === "all") {
      return true;
    }

    const durationSec = parseFloat(ev.duration_sec || ev.audio_duration || 10);
    const [sH, sM, sS] = (ev.start_time || "00:00:00").split(":").map(Number);
    const dParts = curDateStr.split("-").map(Number);
    const evStartDate = new Date(dParts[0], dParts[1] - 1, dParts[2], sH, sM, sS || 0);
    const evEndDate = new Date(evStartDate.getTime() + (durationSec * 1000));
    const isPast = (curDateStr < todayDateStr) || (curDateStr === todayDateStr && now > evEndDate);

    const qInfo = dayQueueMap ? (dayQueueMap.get(ev.id) || dayQueueMap.get(ev.schedule_id)) : null;
    const isChained = !!(ev.is_chained || (ev.queue_order && ev.queue_order > 1) || (qInfo && qInfo.isChained));

    if (appState.calStatusFilter === "past") {
      return isPast;
    }
    if (appState.calStatusFilter === "chained") {
      return isChained;
    }
    if (appState.calStatusFilter === "pending") {
      return !isPast && !!ev.enabled && !ev.is_suspended;
    }

    return true;
  }

  function renderMonthView() {
    const container = document.getElementById("calendarContainer");
    const d = appState.calendarDate;
    const year = d.getFullYear();
    const month = d.getMonth();
    const pad = n => String(n).padStart(2, "0");
    const first = new Date(year, month, 1);
    const last = new Date(year, month + 1, 0);
    const start = new Date(first);
    start.setDate(start.getDate() - start.getDay());
    const end = new Date(last);
    end.setDate(end.getDate() + (6 - end.getDay()));
    const now = new Date();
    const todayStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;

    let html = `
      <div class="month-grid-table month-view-table">
        <div class="month-day-headers">
          ${THAI_DAYS_SHORT.map(name => `<div>${name}</div>`).join("")}
        </div>
        <div class="month-cells-grid">
    `;

    let cur = new Date(start);
    while (cur <= end) {
      const curDateStr = `${cur.getFullYear()}-${pad(cur.getMonth() + 1)}-${pad(cur.getDate())}`;
      const isOther = cur.getMonth() !== month;
      const isToday = curDateStr === todayStr;
      const isPast = curDateStr < todayStr;
      const rawDayEvents = (appState.calendarEvents || []).filter(e => e.date === curDateStr);
      const dayQueueMap = computeDayQueueMap(rawDayEvents);
      const dayEvents = rawDayEvents.filter(e => matchesCalendarFilter(e, dayQueueMap, now, curDateStr, todayStr));
      const cellDateIso = cur.toISOString();

      let cellClass = "month-cell";
      if (isOther) cellClass += " other-month";
      if (isToday) cellClass += " is-today current-today";
      if (isPast) cellClass += " past-day";

      const visibleEvents = dayEvents.slice(0, 2);
      const extraCount = dayEvents.length - 2;

      html += `
        <div class="${cellClass}" onclick="onDateCellDirectClicked('${cellDateIso}')" title="คลิกเพื่อดูรายละเอียดวันที่ ${cur.getDate()}" style="overflow:hidden;">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span class="month-date-num tabular-nums">${cur.getDate()}</span>
            ${dayEvents.length > 0 ? `<span style="font-size:10px; color:var(--accent-blue);" class="month-count-label">${dayEvents.length} รายการ</span>` : ''}
          </div>
          ${dayEvents.length > 0 ? `<div class="month-mobile-pill tabular-nums">${dayEvents.length} งาน</div>` : ''}
          <div class="month-events-desktop" style="display:flex; flex-direction:column; gap:3px; flex:1; min-height:0;">
            ${visibleEvents.map(ev => {
              const qInfo = dayQueueMap.get(ev.id) || dayQueueMap.get(ev.schedule_id);
              const durationSec = parseFloat(ev.duration_sec || ev.audio_duration || 10);
              const [sH, sM, sS] = (ev.start_time || "00:00:00").split(":").map(Number);
              const evStartDate = new Date(cur.getFullYear(), cur.getMonth(), cur.getDate(), sH, sM, sS || 0);
              const [pH, pM, pS] = (ev.prewarm_time || ev.start_time || "00:00:00").split(":").map(Number);
              const evPrewarmDate = new Date(cur.getFullYear(), cur.getMonth(), cur.getDate(), pH, pM, pS || 0);
              const evEndDate = new Date(evStartDate.getTime() + (durationSec * 1000));

              const isPaused = (ev.enabled === 0 || ev.enabled === false);
              const isSusp = !!ev.is_suspended;
              const isPast = (curDateStr < todayStr) || (curDateStr === todayStr && now > evEndDate);
              const isPreparing = (curDateStr === todayStr && now >= evPrewarmDate && now < evStartDate);
              const isBroadcasting = (curDateStr === todayStr && now >= evStartDate && now <= evEndDate);
              const isChained = !!(qInfo && qInfo.isChained);

              let pillColor = '#10B981';
              let evBg = '#FFFFFF';
              let evOpacity = '1';

              if (isPaused || isSusp) {
                pillColor = '#94A3B8';
                evBg = '#F8FAFC';
                evOpacity = '0.85';
              } else if (isPast) {
                pillColor = '#CBD5E1';
                evBg = '#F8FAFC';
                evOpacity = '0.78';
              } else if (isBroadcasting || isPreparing) {
                pillColor = '#F59E0B';
                evBg = '#FFFBEB';
              } else if (isChained) {
                pillColor = '#2563EB';
                evBg = '#EFF6FF';
              }

              return `
                <div class="month-event-item" onclick="event.stopPropagation(); onDateCellDirectClicked('${cellDateIso}')" style="position:relative; padding:3px 6px 3px 15px; border:1px solid #E2E8F0; border-radius:6px; background:${evBg}; opacity:${evOpacity}; display:flex; align-items:center; gap:6px; min-width:0;" title="คลิกเพื่อดูรายละเอียด: ${escapeHtml(ev.title)}">
                  <span class="status-inset-pill" style="position:absolute; left:4px; top:3px; bottom:3px; width:3px; border-radius:99px; background:${pillColor}; pointer-events:none;"></span>
                  <span class="tabular-nums" style="font-weight:700; color:#475569; font-size:10.5px; flex-shrink:0;">${(ev.start_time || "00:00").substring(0, 5)}</span>
                  <span class="event-title-text" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap; flex:1; min-width:0; font-weight:500; color:var(--text-primary);">${escapeHtml(ev.title)}</span>
                </div>
              `;
            }).join("")}
            ${extraCount > 0 ? `
              <button type="button" class="month-more-btn" onclick="event.stopPropagation(); onDateCellDirectClicked('${cellDateIso}')" title="ดูทั้งหมด ${dayEvents.length} รายการ">+ อีก ${extraCount} รายการ</button>
            ` : ''}
          </div>
        </div>
      `;
      cur.setDate(cur.getDate() + 1);
    }

    html += `</div></div>`;
    container.innerHTML = html;
  }

  function onDateCellDirectClicked(dateIsoStr) {

    const targetDate = new Date(dateIsoStr);

    setCalendarViewMode("day", targetDate);

  }

  async function openStudioWithSlot(dateStr, hourNum, minuteNum) {

    cancelEditSchedule();

    await switchMainTab("studio");

    const pad = n => String(n).padStart(2, "0");

    const h = pad(hourNum !== undefined ? hourNum : 8);

    let targetM = parseInt(minuteNum !== undefined ? minuteNum : 0, 10);

    // Preserve user-selected minute to allow sequential queue at the same time slot
    // (Automatic sequential queuing will sequence broadcasts seamlessly without forced time jumps)

    const mStr = pad(targetM);

    const hEl = document.getElementById("schedHourSelect");

    const mEl = document.getElementById("schedMinuteSelect");

    if (hEl) hEl.value = h;

    if (mEl) mEl.value = mStr;

    // Check if clicked date is today or a different day

    const now = new Date();

    const todayStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;

    if (dateStr && dateStr !== todayStr) {

      selectPattern("once");

      const dtInput = document.getElementById("schedSpecificDateInput");

      if (dtInput) {

        dtInput.value = dateStr;

        dtInput.min = todayStr;

      }

    } else {

      const dtInput = document.getElementById("schedSpecificDateInput");

      if (dtInput) {

        if (!dtInput.value || dtInput.value < todayStr) {

          dtInput.value = todayStr;

        }

        dtInput.min = todayStr;

      }

    }

    onTimeSelectChange();

    updatePreSaveSummary();

  }

  function setScheduleAutoDisableDays(days) {
    const val = [0, 7, 30].includes(Number(days)) ? Number(days) : 7;
    if (window.studioState) window.studioState.autoDisableDays = val;
    const hidden = document.getElementById("schedAutoDisableDays");
    if (hidden) hidden.value = String(val);
    [7, 30, 0].forEach(d => {
      const btn = document.getElementById(`schedExpireBtn-${d}`);
      if (btn) btn.classList.toggle("active", d === val);
    });
  }

  

