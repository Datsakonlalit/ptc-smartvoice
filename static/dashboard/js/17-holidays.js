  // --- Holidays & Suspension Controller ---

  function formatThaiDateBE(dateStr) {

    if (!dateStr) return { day: "", month: "", year: "", text: "" };

    const parts = dateStr.split("-");

    if (parts.length !== 3) return { day: dateStr, month: "", year: "", text: dateStr };

    const year = parseInt(parts[0], 10) + 543;

    const monthIdx = parseInt(parts[1], 10) - 1;

    const day = parseInt(parts[2], 10);

    const thaiMonths = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."];

    const mStr = thaiMonths[monthIdx] || parts[1];

    return { day, month: mStr, year, monthIdx, text: `${day} ${mStr} ${year}` };

  }

  function formatThaiDateRange(startDateStr, endDateStr) {

    if (!startDateStr) return "";

    const start = formatThaiDateBE(startDateStr);

    if (!endDateStr || startDateStr === endDateStr) {

      return `${start.day} ${start.month} ${start.year}`;

    }

    const end = formatThaiDateBE(endDateStr);

    if (start.year === end.year) {

      if (start.monthIdx === end.monthIdx) {

        return `${start.day} – ${end.day} ${start.month} ${start.year}`;

      }

      return `${start.day} ${start.month} – ${end.day} ${end.month} ${start.year}`;

    }

    return `${start.day} ${start.month} ${start.year} – ${end.day} ${end.month} ${end.year}`;

  }

  function formatThaiDateRangeWithRecurrence(startDateStr, endDateStr, isRecurring) {

    if (!startDateStr) return "";

    const start = formatThaiDateBE(startDateStr);

    if (isRecurring === 1) {

      if (!endDateStr || startDateStr === endDateStr) {

        return `${start.day} ${start.month}`;

      }

      const end = formatThaiDateBE(endDateStr);

      if (start.monthIdx === end.monthIdx) {

        return `${start.day} – ${end.day} ${start.month}`;

      }

      return `${start.day} ${start.month} – ${end.day} ${end.month}`;

    }

    return formatThaiDateRange(startDateStr, endDateStr);

  }

  function setHolidayFormRecurring(val) {

    appState.holidayFormRecurring = (val === 1 || val === true) ? 1 : 0;

    const btnAnn = document.getElementById("btnRecurAnnual");

    const btnOnce = document.getElementById("btnRecurOnce");

    if (appState.holidayFormRecurring === 1) {

      btnAnn?.classList.add("active");

      btnOnce?.classList.remove("active");

    } else {

      btnAnn?.classList.remove("active");

      btnOnce?.classList.add("active");

    }

  }

  function quickFillHoliday(name, type) {
    const titleIn = document.getElementById("holidayTitleInput");
    const typeSel = document.getElementById("holidayTypeSelect");
    const startIn = document.getElementById("holidayStartDateInput");
    if (titleIn) {
      titleIn.value = name;
    }
    if (typeSel) {
      typeSel.value = type || "term_break";
    }
    setHolidayFormRecurring(1);
    if (startIn) {
      startIn.focus();
    }
    if (typeof quickFillScreenHoliday === "function") {
      quickFillScreenHoliday(name, type);
    }
  }

  function updateHolidayButtonsBadge() {

    const activeCount = (appState.holidays || []).filter(h => (h.enabled === 1 || h.enabled === true || h.is_active === true)).length;

    const badges = document.querySelectorAll(".holiday-active-badge");

    badges.forEach(b => {

      b.innerText = `${activeCount}`;

    });

  }

  function openHolidayModal() {

    document.getElementById("holidayModalOverlay").classList.add("active");

    if (!appState.holidayFilter) appState.holidayFilter = "all";

    if (appState.holidayFormRecurring === undefined) appState.holidayFormRecurring = 1;

    setHolidayFormRecurring(appState.holidayFormRecurring);

    loadHolidaysList();

  }

  function closeHolidayModal() {

    document.getElementById("holidayModalOverlay").classList.remove("active");

  }

  function setHolidayFilter(mode) {

    appState.holidayFilter = mode;

    document.querySelectorAll(".holiday-filter-pill").forEach(p => p.classList.remove("active"));

    if (mode === "all") document.getElementById("filterPillAll")?.classList.add("active");

    if (mode === "active") document.getElementById("filterPillActive")?.classList.add("active");

    if (mode === "inactive") document.getElementById("filterPillInactive")?.classList.add("active");

    renderHolidaysList();

  }

  
  // --- Screen Holiday Workspace Functions (UI/UX Pro Max) ---
  appState.screenHolidayFilter = "all";
  appState.screenHolidaySearch = "";

  function setScreenHolidayFilter(mode) {
    appState.screenHolidayFilter = mode;
    const pAll = document.getElementById("screenFilterPillAll");
    const pActive = document.getElementById("screenFilterPillActive");
    const pInactive = document.getElementById("screenFilterPillInactive");
    if (pAll) pAll.classList.toggle("active", mode === "all");
    if (pActive) pActive.classList.toggle("active", mode === "active");
    if (pInactive) pInactive.classList.toggle("active", mode === "inactive");
    renderHolidaysList();
  }

  function handleScreenHolidaySearch(query) {
    appState.screenHolidaySearch = (query || "").trim().toLowerCase();
    renderHolidaysList();
  }

  function quickFillScreenHoliday(title, type) {
    const titleInput = document.getElementById("screenHolidayTitleInput");
    const typeSelect = document.getElementById("screenHolidayTypeSelect");
    const startInput = document.getElementById("screenHolidayStartDateInput");
    const endInput = document.getElementById("screenHolidayEndDateInput");
    if (titleInput) titleInput.value = title;
    if (typeSelect) typeSelect.value = type;

    const now = new Date();
    const y = now.getFullYear();
    const pad = n => String(n).padStart(2, "0");

    if (title.includes("ปิดภาคเรียนที่ 1") || title.includes("ปิดเทอม 1")) {
      if (startInput) startInput.value = `${y}-10-01`;
      if (endInput) endInput.value = `${y}-10-31`;
    } else if (title.includes("ปิดภาคเรียนที่ 2") || title.includes("ปิดเทอม 2")) {
      if (startInput) startInput.value = `${y}-03-15`;
      if (endInput) endInput.value = `${y}-05-15`;
    } else {
      const todayStr = `${y}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
      if (startInput && !startInput.value) startInput.value = todayStr;
      if (endInput && !endInput.value) endInput.value = todayStr;
    }
  }

  function toggleScreenHolidayFormCollapse() {
    const card = document.querySelector("#screen-holidays .holiday-form-card");
    const body = document.getElementById("screenHolidayFormBody");
    const txt = document.getElementById("textToggleHolidayForm");
    if (!body) return;
    const isExpanded = body.classList.toggle("expanded");
    if (card) card.classList.toggle("body-expanded", isExpanded);
    if (txt) txt.innerText = isExpanded ? "ย่อฟอร์ม" : "เปิดฟอร์ม";
  }

  function openScreenHolidayForm() {
    const card = document.querySelector("#screen-holidays .holiday-form-card");
    const body = document.getElementById("screenHolidayFormBody");
    const txt = document.getElementById("textToggleHolidayForm");
    if (body) body.classList.add("expanded");
    if (card) card.classList.add("body-expanded");
    if (txt) txt.innerText = "ย่อฟอร์ม";
  }

  function setScreenHolidayRecurring(val) {
    const isRecur = (val === 1 || val === true) ? 1 : 0;
    const inputVal = document.getElementById("screenHolidayRecurring");
    const cb = document.getElementById("screenHolidayRecurringCheckbox");
    if (inputVal) inputVal.value = String(isRecur);
    if (cb) cb.checked = (isRecur === 1);

    const btnAnn = document.getElementById("btnScreenRecurAnnual");
    const btnOnce = document.getElementById("btnScreenRecurOnce");
    if (btnAnn) btnAnn.classList.toggle("active", isRecur === 1);
    if (btnOnce) btnOnce.classList.toggle("active", isRecur === 0);
  }

  function resetScreenHolidayForm() {
    const editId = document.getElementById("screenHolidayEditId");
    const titleIn = document.getElementById("screenHolidayTitleInput");
    const startIn = document.getElementById("screenHolidayStartDateInput");
    const endIn = document.getElementById("screenHolidayEndDateInput");
    const typeSel = document.getElementById("screenHolidayTypeSelect");
    const headerTitle = document.getElementById("screenHolidayFormTitle");
    const saveBtn = document.getElementById("btnSaveScreenHoliday");

    if (editId) editId.value = "";
    if (titleIn) titleIn.value = "";
    if (startIn) startIn.value = "";
    if (endIn) endIn.value = "";
    if (typeSel) typeSel.value = "public";
    setScreenHolidayRecurring(1);
    if (headerTitle) headerTitle.innerText = "เพิ่มวันหยุด / ช่วงปิดเทอม";
    if (saveBtn) saveBtn.innerText = "บันทึกรายการ";

    const card = document.querySelector("#screen-holidays .holiday-form-card");
    const body = document.getElementById("screenHolidayFormBody");
    const txt = document.getElementById("textToggleHolidayForm");
    if (body) body.classList.remove("expanded");
    if (card) card.classList.remove("body-expanded");
    if (txt) txt.innerText = "เปิดฟอร์ม";
  }

  function editHolidayInScreen(id) {
    const h = (appState.holidays || []).find(x => x.id === id);
    if (!h) return;
    openScreenHolidayForm();

    const editId = document.getElementById("screenHolidayEditId");
    const titleIn = document.getElementById("screenHolidayTitleInput");
    const startIn = document.getElementById("screenHolidayStartDateInput");
    const endIn = document.getElementById("screenHolidayEndDateInput");
    const typeSel = document.getElementById("screenHolidayTypeSelect");
    const headerTitle = document.getElementById("screenHolidayFormTitle");
    const saveBtn = document.getElementById("btnSaveScreenHoliday");

    if (editId) editId.value = h.id;
    if (titleIn) titleIn.value = h.title || h.name || "";
    if (startIn) startIn.value = h.start_date || "";
    if (endIn) endIn.value = h.end_date || "";
    if (typeSel) typeSel.value = h.holiday_type || "public";
    setScreenHolidayRecurring(h.is_recurring === 1 || h.is_recurring === true ? 1 : 0);
    if (headerTitle) headerTitle.innerText = "แก้ไขวันหยุด / ช่วงปิดเทอม";
    if (saveBtn) saveBtn.innerText = "บันทึกการแก้ไข";

    const formEl = document.getElementById("screenHolidayForm");
    if (formEl) formEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function saveHolidayFromScreen() {
    const editId = document.getElementById("screenHolidayEditId")?.value;
    const title = (document.getElementById("screenHolidayTitleInput")?.value || "").trim();
    const startDate = document.getElementById("screenHolidayStartDateInput")?.value;
    const endDate = document.getElementById("screenHolidayEndDateInput")?.value;
    const holidayType = document.getElementById("screenHolidayTypeSelect")?.value || "public";
    
    const recurEl = document.getElementById("screenHolidayRecurring");
    const isRecurring = recurEl ? parseInt(recurEl.value, 10) : (document.getElementById("screenHolidayRecurringCheckbox")?.checked ? 1 : 0);

    if (!title || !startDate || !endDate) {
      alert("กรุณากรอกข้อมูลวันหยุดให้ครบถ้วน");
      return;
    }

    const payload = {
      title: title,
      name: title,
      start_date: startDate,
      end_date: endDate,
      holiday_type: holidayType,
      is_recurring: isRecurring,
      enabled: 1
    };

    try {
      const url = editId ? `/api/holidays/${editId}` : "/api/holidays";
      const method = editId ? "PUT" : "POST";
      const res = await fetch(url, {
        method: method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });

      if (res.ok) {
        resetScreenHolidayForm();
        await loadHolidaysList();
        await loadCalendarEvents();
      } else {
        const err = await res.json().catch(() => ({}));
        alert("ไม่สามารถบันทึกวันหยุดได้: " + (err.detail || res.statusText));
      }
    } catch (e) {
      console.error("saveHolidayFromScreen error:", e);
      alert("เกิดข้อผิดพลาดในการบันทึกวันหยุด");
    }
  }

  function renderHolidaysList() {
    const allList = appState.holidays || [];
    const activeList = allList.filter(h => (h.enabled === 1 || h.enabled === true || h.is_active === true));
    const inactiveList = allList.filter(h => !(h.enabled === 1 || h.enabled === true || h.is_active === true));
    const termBreakList = allList.filter(h => h.holiday_type === 'term_break');

    // Update KPI summary cards on the screen
    const kpiTotal = document.getElementById('kpiTotalHolidays');
    const kpiActive = document.getElementById('kpiActiveHolidays');
    const kpiTerms = document.getElementById('kpiTermBreaks');
    if (kpiTotal) kpiTotal.innerText = String(allList.length);
    if (kpiActive) kpiActive.innerText = String(activeList.length);
    if (kpiTerms) kpiTerms.innerText = String(termBreakList.length);

    // Update filter pill badges in modal
    const pAll = document.getElementById('pillCountAll');
    const pActive = document.getElementById('pillCountActive');
    const pInactive = document.getElementById('pillCountInactive');
    if (pAll) pAll.innerText = String(allList.length);
    if (pActive) pActive.innerText = String(activeList.length);
    if (pInactive) pInactive.innerText = String(inactiveList.length);

    // Update filter pill badges on full-page screen
    const spAll = document.getElementById('screenPillCountAll');
    const spActive = document.getElementById('screenPillCountActive');
    const spInactive = document.getElementById('screenPillCountInactive');
    if (spAll) spAll.innerText = String(allList.length);
    if (spActive) spActive.innerText = String(activeList.length);
    if (spInactive) spInactive.innerText = String(inactiveList.length);

    // --- 1. Render Modal list (holidayListContainer) ---
    const container = document.getElementById('holidayListContainer');
    if (container) {
      let displayList = allList;
      if (appState.holidayFilter === 'active') displayList = activeList;
      else if (appState.holidayFilter === 'inactive') displayList = inactiveList;

      if (displayList.length === 0) {
        container.innerHTML = `
          <div class="holiday-empty-state" style="height:100%; min-height:100%; flex:1 1 auto; display:flex; align-items:center; justify-content:center; text-align:center; padding:24px 16px; color:var(--text-muted); font-size:13px; background:#F8FAFC; border-radius:10px; border:1px dashed #CBD5E1; box-sizing:border-box;">
            <span>ไม่พบรายการวันหยุดในหมวดนี้</span>
          </div>
        `;
      } else {
        container.innerHTML = displayList.map(h => {
          const isActive = (h.enabled === 1 || h.enabled === true || h.is_active === true);
          const isTermBreak = (h.holiday_type === 'term_break');
          const isRecurring = (h.is_recurring === 1 || h.is_recurring === true);
          const hName = h.title || h.name || 'วันหยุด';
          const typeLabel = isTermBreak ? 'ช่วงปิดภาคเรียน' : (h.holiday_type === 'public' || h.holiday_type === 'holiday' ? 'วันหยุดราชการ' : 'วันหยุดพิเศษ');
          const dateDisplay = formatThaiDateRangeWithRecurrence(h.start_date, h.end_date, isRecurring ? 1 : 0);
          const startYearBE = formatThaiDateBE(h.start_date).year;
          const borderStyle = isTermBreak ? 'border-left: 4px solid #8B0016;' : 'border-left: 4px solid #3B82F6;';
          const recurBadge = isRecurring
            ? `<button type="button" class="holiday-recur-badge recur-annual" onclick="toggleHolidayRecurring(${h.id})" title="คลิกเพื่อสลับเป็นเฉพาะปีนี้">↻ ใช้ทุกปี</button>`
            : `<button type="button" class="holiday-recur-badge recur-single" onclick="toggleHolidayRecurring(${h.id})" title="คลิกเพื่อสลับเป็นใช้ทุกปี">📅 เฉพาะปี ${startYearBE}</button>`;

          return `
            <div class="holiday-card holiday-item-row ${isActive ? 'active' : 'inactive'}" style="${borderStyle}">
              <div class="holiday-card-info">
                <div class="holiday-card-title-row">
                  <strong class="holiday-card-title">${escapeHtml(hName)}</strong>
                  <span class="holiday-type-pill ${isTermBreak ? 'type-term' : 'type-holiday'}">${typeLabel}</span>
                </div>
                <div class="holiday-card-date-row">
                  <span class="holiday-card-date">
                    <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="18" rx="2" ry="2" fill="none" stroke="currentColor" stroke-width="2"></rect><line x1="16" y1="2" x2="16" y2="6" stroke="currentColor" stroke-width="2"></line><line x1="8" y1="2" x2="8" stroke="currentColor" stroke-width="2"></line><line x1="3" y1="10" x2="21" y2="10" stroke="currentColor" stroke-width="2"></line></svg>
                    <span>${dateDisplay}</span>
                  </span>
                  ${recurBadge}
                </div>
              </div>
              <div class="holiday-card-actions">
                <label class="holiday-switch" title="${isActive ? 'คลิกเพื่อปิดชั่วคราว' : 'คลิกเพื่อเปิดใช้งาน'}">
                  <input type="checkbox" ${isActive ? 'checked' : ''} onchange="toggleHoliday(${h.id})">
                  <span class="holiday-slider"></span>
                </label>
                <button type="button" class="btn-holiday-del" onclick="deleteHoliday(${h.id})" title="ลบรายการ">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
                </button>
              </div>
            </div>
          `;
        }).join('');
      }
    }

    // --- 2. Render Full-Page Screen list (screenHolidayListContainer) ---
    const screenContainer = document.getElementById('screenHolidayListContainer');
    if (screenContainer) {
      let screenList = allList;
      if (appState.screenHolidayFilter === 'active') screenList = activeList;
      else if (appState.screenHolidayFilter === 'inactive') screenList = inactiveList;

      if (appState.screenHolidaySearch) {
        screenList = screenList.filter(h => {
          const t = (h.title || h.name || '').toLowerCase();
          return t.includes(appState.screenHolidaySearch);
        });
      }

      if (screenList.length === 0) {
        screenContainer.innerHTML = `
          <div style="background:#F8FAFC; border:1.5px dashed #CBD5E1; border-radius:12px; padding:44px 24px; text-align:center; color:#64748B;">
            <div style="font-weight:700; font-size:15px; color:#0F172A; margin-bottom:4px;">ไม่พบรายการวันหยุดหรือช่วงปิดภาคเรียน</div>
            <div style="font-size:13px;">ลองค้นหาด้วยคำอื่น หรือเลือกหมวดหมู่ทั้งหมด</div>
          </div>
        `;
      } else {
        screenContainer.innerHTML = screenList.map(h => {
          const isActive = (h.enabled === 1 || h.enabled === true || h.is_active === true);
          const isTermBreak = (h.holiday_type === 'term_break');
          const isRecurring = (h.is_recurring === 1 || h.is_recurring === true);
          const hName = h.title || h.name || 'วันหยุด';
          const typeLabel = isTermBreak ? 'ช่วงปิดภาคเรียน' : (h.holiday_type === 'public' || h.holiday_type === 'holiday' ? 'วันหยุดราชการ' : 'วันหยุดพิเศษ');
          const dateDisplay = formatThaiDateRangeWithRecurrence(h.start_date, h.end_date, isRecurring ? 1 : 0);
          const startYearBE = formatThaiDateBE(h.start_date).year;

          const borderColor = isTermBreak ? '#8B0016' : (isActive ? '#10B981' : '#94A3B8');
          const typeBg = isTermBreak ? '#FDF2F4' : (isActive ? '#ECFDF5' : '#F1F5F9');
          const typeFg = isTermBreak ? '#8B0016' : (isActive ? '#15803D' : '#64748B');
          const typeBorder = isTermBreak ? '#FECDD3' : (isActive ? '#A7F3D0' : '#E2E8F0');

          const recurBg = isRecurring ? '#FEF2F2' : '#EFF6FF';
          const recurFg = isRecurring ? '#991B1B' : '#1D4ED8';
          const recurBorder = isRecurring ? '#FECACA' : '#BFDBFE';
          const recurLabel = isRecurring ? 'ใช้ทุกปี' : `เฉพาะปี ${startYearBE}`;

          return `
            <div class="holiday-swiss-row ${isActive ? 'active' : 'inactive'}" style="border-left-color:${borderColor} !important;">
              <div class="holiday-col-info">
                <strong style="font-size:14.5px; font-weight:700; color:#0F172A; line-height:1.35;">${escapeHtml(hName)}</strong>
                <span class="tabular-nums" style="font-size:12.5px; color:#64748B;">วันที่ ${escapeHtml(dateDisplay)}</span>
              </div>
              <div class="holiday-col-status">
                <span class="holiday-status-pill" style="background:${typeBg}; color:${typeFg}; border-color:${typeBorder};">${typeLabel}</span>
                <button type="button" class="holiday-status-pill clickable" onclick="toggleHolidayRecurring(${h.id})" title="คลิกเพื่อสลับรอบการใช้งาน" style="background:${recurBg}; color:${recurFg}; border-color:${recurBorder};">${recurLabel}</button>
              </div>
              <div class="holiday-col-actions">
                <button type="button" class="preset-u-btn ${isActive ? 'status-on' : 'status-off'}" onclick="toggleHoliday(${h.id})" title="${isActive ? 'คลิกเพื่อปิดชั่วคราว' : 'คลิกเพื่อเปิดใช้งาน'}">${isActive ? 'เปิดใช้งาน' : 'ปิดใช้งาน'}</button>
                <button type="button" class="preset-u-btn" onclick="editHolidayInScreen(${h.id})" title="แก้ไขรายการวันหยุด">แก้ไข</button>
                <button type="button" class="preset-u-btn danger" onclick="deleteHoliday(${h.id})" title="ลบรายการวันหยุด">ลบ</button>
              </div>
            </div>
          `;
        }).join('');
      }
    }
  }

  async function loadHolidaysList() {

    try {

      const res = await fetch("/api/holidays");

      if (!res.ok) return;

      appState.holidays = await res.json();

      updateHolidayButtonsBadge();

      renderHolidaysList();

    } catch (e) {}

  }

  async function submitNewHoliday() {

    const title = (document.getElementById("holidayTitleInput").value || "").trim();

    const startDate = document.getElementById("holidayStartDateInput").value;

    const endDate = document.getElementById("holidayEndDateInput").value || startDate;

    const type = document.getElementById("holidayTypeSelect").value;

    const isRecurring = (appState.holidayFormRecurring === 1 || appState.holidayFormRecurring === true || appState.holidayFormRecurring === undefined) ? 1 : 0;

    if (!title || !startDate) {

      showToast("กรุณากรอกชื่อวันหยุดและวันที่เริ่มต้น", "amber");

      return;

    }

    const payload = {

      name: title,

      title: title,

      start_date: startDate,

      end_date: endDate,

      holiday_type: type,

      enabled: 1,

      is_active: true,

      is_recurring: isRecurring

    };

    await runWithLock("กำลังบันทึกวันหยุด...", async () => {

      try {

        const res = await fetch("/api/holidays", {

          method: "POST",

          headers: { "Content-Type": "application/json" },

          body: JSON.stringify(payload)

        });

        if (res.ok) {

          document.getElementById("holidayTitleInput").value = "";

          document.getElementById("holidayStartDateInput").value = "";

          document.getElementById("holidayEndDateInput").value = "";

          setHolidayFormRecurring(1);

          showToast("เพิ่มวันหยุดเรียบร้อยแล้ว", "success");

          await loadHolidaysList();

          await loadCalendarEvents();

        } else {

          const err = await res.json().catch(() => ({}));

          showToast(extractErrorMessage(err, "ไม่สามารถบันทึกวันหยุดได้"), "error");

        }

      } catch (e) {

        showToast("เกิดข้อผิดพลาดในการบันทึกวันหยุด", "error");

      }

    });

  }

  async function toggleHolidayRecurring(holidayId) {

    try {

      const res = await fetch(`/api/holidays/${holidayId}/recurring`, { method: "PATCH" });

      if (res.ok) {

        const updated = await res.json().catch(() => ({}));

        const modeText = updated.is_recurring === 1 ? "ใช้ทุกปี" : "เฉพาะปีนี้";

        showToast(`เปลี่ยนรอบการใช้งานเป็น '${modeText}' เรียบร้อยแล้ว`, "success");

        await loadHolidaysList();

        await loadCalendarEvents();

      } else {

        const err = await res.json().catch(() => ({}));

        showToast(extractErrorMessage(err, "ไม่สามารถเปลี่ยนรอบการใช้งานได้"), "error");

        renderHolidaysList();

      }

    } catch (e) {

      showToast("ไม่สามารถเปลี่ยนรอบการใช้งานได้", "error");

      renderHolidaysList();

    }

  }

  async function toggleHoliday(holidayId) {

    try {

      const res = await fetch(`/api/holidays/${holidayId}/toggle`, { method: "PATCH" });

      if (res.ok) {

        showToast("ปรับปรุงสถานะวันหยุดเรียบร้อยแล้ว", "success");

        await loadHolidaysList();

        await loadCalendarEvents();

      } else {

        const err = await res.json().catch(() => ({}));

        showToast(extractErrorMessage(err, "ไม่สามารถเปลี่ยนสถานะวันหยุดได้"), "error");

        renderHolidaysList();

      }

    } catch (e) {

      showToast("ไม่สามารถเปลี่ยนสถานะวันหยุดได้", "error");

      renderHolidaysList();

    }

  }

  function deleteHoliday(holidayId) {

    showSystemModal({

      type: "danger",

      title: "ยืนยันการลบวันหยุด",

      message: "คุณต้องการลบวันหยุดหรือช่วงปิดภาคเรียนนี้ออกจากระบบใช่หรือไม่?",

      confirmText: "ลบวันหยุด",

      cancelText: "ยกเลิก",

      onConfirm: async () => {

        await runWithLock("กำลังลบวันหยุด...", async () => {

          try {

            const res = await fetch(`/api/holidays/${holidayId}`, { method: "DELETE" });

            if (res.ok) {

              showToast("ลบวันหยุดเรียบร้อยแล้ว", "success");

              await loadHolidaysList();

              await loadCalendarEvents();

            } else {

              const err = await res.json().catch(() => ({}));

              showToast(extractErrorMessage(err, "ไม่สามารถลบวันหยุดได้"), "error");

            }

          } catch (e) {

            showToast("ไม่สามารถลบวันหยุดได้", "error");

          }

        });

      }

    });

  }

  async function loadMasterPauseStatus() {

    try {

      const res = await fetch("/api/system/pause");

      if (!res.ok) return;

      const data = await res.json();

      appState.isMasterPaused = !!data.paused;

      const descEl = document.getElementById("settingsMasterPauseDesc");

      const btnEl = document.getElementById("btnToggleMasterPause");

      if (descEl && btnEl) {

        if (appState.isMasterPaused) {

          descEl.innerHTML = `<strong style="color:var(--accent-amber); font-size:12.5px; white-space:nowrap;">🔴 พักระบบชั่วคราว (เปิดโหมดพักระบบ)</strong> - งดประกาศตามตารางเวลาทั้งหมด`;

          btnEl.className = "btn btn-danger";

          btnEl.innerHTML = `<span>ยกเลิกการพักระบบ (เปิดเสียง)</span>`;

        } else {

          descEl.innerHTML = `<strong style="color:var(--accent-emerald); font-size:12.5px; white-space:nowrap; display:inline-flex; align-items:center; gap:6px;"><span style="display:inline-block; width:8px; height:8px; border-radius:50%; background:var(--accent-emerald);"></span>ทำงานตามตารางปกติ (ปิดโหมดพักระบบ)</strong>`;

          btnEl.className = "btn btn-secondary";

          btnEl.innerHTML = `<span>พักระบบเสียงชั่วคราว</span>`;

        }

      }

      updateCalendarHolidayBanner();

    } catch (e) {}

  }

  async function refreshMobileBoardData() {
    const btn = document.getElementById("btnMobileRefresh");
    const span = btn ? btn.querySelector("span") : null;
    if (btn && btn.disabled) return;
    if (btn) {
      btn.disabled = true;
      btn.style.opacity = "0.7";
    }
    if (span) span.textContent = "กำลังโหลด...";
    try {
      if (typeof loadAllInitialData === "function") {
        await loadAllInitialData();
      } else {
        await Promise.all([
          typeof loadCalendarEvents === "function" ? loadCalendarEvents() : Promise.resolve(),
          typeof loadPresetsList === "function" ? loadPresetsList() : Promise.resolve(),
          typeof loadHolidaysList === "function" ? loadHolidaysList() : Promise.resolve(),
          typeof loadHistoryLogs === "function" ? loadHistoryLogs() : Promise.resolve(),
        ]);
      }
      if (typeof showToast === "function") {
        showToast("รีเฟรชข้อมูลล่าสุดเรียบร้อย", "success");
      }
    } catch (e) {
      if (typeof showToast === "function") {
        showToast("ไม่สามารถรีเฟรชข้อมูลได้ กรุณาลองใหม่", "error");
      }
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.style.opacity = "1";
      }
      if (span) span.textContent = "รีเฟรช";
    }
  }

  async function toggleMasterPause() {
    if (window._isTogglingMasterPause) return;
    window._isTogglingMasterPause = true;
    const btnEl = document.getElementById("btnToggleMasterPause");
    const prevText = btnEl ? btnEl.innerText : "";
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.innerText = "กำลังบันทึก...";
      btnEl.style.opacity = "0.7";
    }
    const nextState = !appState.isMasterPaused;
    try {
      const res = await fetch("/api/system/pause", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paused: nextState })
      });
      if (res.ok) {
        const data = await res.json();
        appState.isMasterPaused = !!data.paused;
        await loadMasterPauseStatus();
        showToast(appState.isMasterPaused ? "เปิดโหมดพักระบบเสียงชั่วคราวแล้ว" : "ยกเลิกการพักระบบ ทำงานตามตารางปกติ", "info");
      } else {
        showToast("ไม่สามารถเปลี่ยนสถานะพักระบบได้", "error");
      }
    } catch(e) {
      showToast("เกิดข้อผิดพลาดในการเปลี่ยนสถานะ", "error");
    } finally {
      window._isTogglingMasterPause = false;
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.style.opacity = "1";
        if (btnEl.innerText === "กำลังบันทึก..." && prevText) {
          btnEl.innerText = prevText;
        }
      }
    }
  }

  

  function updateCalendarHolidayBanner() {

    const bannerEl = document.getElementById("calendarHolidayBanner");

    const bannerTextEl = document.getElementById("calendarHolidayBannerText");

    if (!bannerEl || !bannerTextEl) return;

    const d = appState.calendarDate;

    const pad = n => String(n).padStart(2, "0");

    const curDateStr = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

    let reason = null;

    if (appState.isMasterPaused) {

      reason = "ระบบอยู่ในโหมดพักการประกาศชั่วคราว";

    } else {

      // Check holidays

      const curMD = curDateStr.slice(5);

      const activeHol = (appState.holidays || []).find(h => {

        const isEn = (h.enabled === 1 || h.enabled === true || h.is_active === true);

        if (!isEn) return false;

        if (h.is_recurring === 1 || h.is_recurring === true) {

          const sMD = (h.start_date || "").slice(5);

          const eMD = (h.end_date || h.start_date || "").slice(5);

          if (sMD <= eMD) {

            return curMD >= sMD && curMD <= eMD;

          } else {

            return curMD >= sMD || curMD <= eMD;

          }

        }

        return curDateStr >= h.start_date && curDateStr <= (h.end_date || h.start_date);

      });

      if (activeHol) {

        const hTitle = activeHol.title || activeHol.name || "วันหยุด";

        const typeText = activeHol.holiday_type === 'term_break' ? 'ช่วงปิดภาคเรียน' : (activeHol.holiday_type === 'public' || activeHol.holiday_type === 'holiday' ? 'วันหยุดราชการ' : 'วันหยุดพิเศษ');

        reason = `${hTitle} (${typeText})`;

      } else {

        // Check if any event has is_suspended

        const dayEvents = (appState.calendarEvents || []).filter(e => e.date === curDateStr && (!window.__activeScheduleProfile || resolveEventProfileName(e) === window.__activeScheduleProfile));

        const suspEv = dayEvents.find(e => e.is_suspended);

        if (suspEv && suspEv.suspension_reason) {

          reason = suspEv.suspension_reason;

        }

      }

    }

    if (reason) {

      bannerEl.style.display = "flex";

      bannerTextEl.innerHTML = `วันนี้เป็นวันหยุด/พักระบบ: <strong>${escapeHtml(reason)}</strong> - งดการประกาศอัตโนมัติตามตาราง (การประกาศด่วนยังใช้งานได้ตามปกติ)`;

    } else {

      bannerEl.style.display = "none";

    }

  }

  function escapeHtml(str) {

    if (!str) return "";

    return String(str)

      .replace(/&/g, "&amp;")

      .replace(/</g, "&lt;")

      .replace(/>/g, "&gt;")

      .replace(/"/g, "&quot;")

      .replace(/'/g, "&#039;");

  }

