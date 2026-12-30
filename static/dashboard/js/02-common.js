  // ==========================================================================

  // SAFE TIME PARSER (Universal 2-digit Hour:Minute parser with zero-NaN guard)

  // ==========================================================================

  function parseTimeParts(timeStr) {

    const fallback = { hour: "08", minute: "00" };

    if (!timeStr || typeof timeStr !== "string") {

      return fallback;

    }

    const trimmed = timeStr.trim();

    if (!trimmed) {

      return fallback;

    }

    // Extract time portion if ISO string or date-time string

    let timePart = trimmed;

    if (trimmed.includes("T")) {

      timePart = trimmed.split("T")[1] || "";

    } else if (trimmed.includes(" ")) {

      const parts = trimmed.split(" ");

      timePart = parts[parts.length - 1] || "";

    }

    // Split by colon

    const chunks = timePart.split(":");

    if (chunks.length < 2) {

      return fallback;

    }

    const hNum = parseInt(chunks[0], 10);

    const mNum = parseInt(chunks[1], 10);

    if (Number.isNaN(hNum) || Number.isNaN(mNum) || hNum < 0 || hNum > 23 || mNum < 0 || mNum > 59) {

      return fallback;

    }

    return {

      hour: String(hNum).padStart(2, "0"),

      minute: String(mNum).padStart(2, "0")

    };

  }

  // ==========================================================================

  // CUSTOM SYSTEM MODAL (Zero browser alert/confirm)

  // ==========================================================================

  let _systemModalCallback = null;

  function showSystemModal({

    type = "info", // "info", "success", "warning", "danger"

    title = "แจ้งเตือนระบบ",

    message = "",

    confirmText = "ตกลง",

    cancelText = null,

    onConfirm = null

  } = {}) {

    _systemModalCallback = onConfirm;

    const modal = document.getElementById("systemModalOverlay");

    const iconWrap = document.getElementById("systemModalIconWrap");

    const titleEl = document.getElementById("systemModalTitle");

    const bodyEl = document.getElementById("systemModalBody");

    const actionsEl = document.getElementById("systemModalActions");

    if (titleEl) titleEl.innerText = title;

    if (bodyEl) bodyEl.innerHTML = escapeHtml(String(message || "")).replace(/\n/g, "<br>");

    // Icon & Button styling by type

    let iconSvg = "";

    let btnClass = "btn btn-primary";

    if (type === "danger") {

      iconSvg = `<div style="width:36px; height:36px; border-radius:50%; background:#fee2e2; display:flex; align-items:center; justify-content:center; color:#dc2626;"><svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path><line x1="12" y1="9" x2="12" y2="13"></line><line x1="12" y1="17" x2="12.01" y2="17"></line></svg></div>`;

      btnClass = "btn btn-danger";

    } else if (type === "warning") {

      iconSvg = `<div style="width:36px; height:36px; border-radius:50%; background:#fef3c7; display:flex; align-items:center; justify-content:center; color:#d97706;"><svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path><line x1="12" y1="9" x2="12" y2="13"></line><line x1="12" y1="17" x2="12.01" y2="17"></line></svg></div>`;

      btnClass = "btn btn-primary";

    } else if (type === "success") {

      iconSvg = `<div style="width:36px; height:36px; border-radius:50%; background:#dcfce7; display:flex; align-items:center; justify-content:center; color:#16a34a;"><svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"></path><polyline points="22 4 12 14.01 9 11.01"></polyline></svg></div>`;

      btnClass = "btn btn-primary";

    } else {

      iconSvg = `<div style="width:36px; height:36px; border-radius:50%; background:#dbeafe; display:flex; align-items:center; justify-content:center; color:#2563eb;"><svg class="icon icon-sm" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="16" x2="12" y2="12"></line><line x1="12" y1="8" x2="12.01" y2="8"></line></svg></div>`;

      btnClass = "btn btn-primary";

    }

    if (iconWrap) iconWrap.innerHTML = iconSvg;

    let actionsHtml = "";

    if (cancelText) {

      actionsHtml += `<button type="button" class="btn btn-secondary" id="systemModalCancelBtn" onclick="closeSystemModal()">${escapeHtml(String(cancelText))}</button>`;

    }

    actionsHtml += `<button type="button" class="${btnClass}" id="systemModalConfirmBtn" onclick="confirmSystemModal()">${escapeHtml(String(confirmText))}</button>`;

    if (actionsEl) actionsEl.innerHTML = actionsHtml;

    if (modal) modal.classList.add("active");

  }

  function closeSystemModal() {

    const modal = document.getElementById("systemModalOverlay");

    if (modal) modal.classList.remove("active");

    _systemModalCallback = null;

  }

  function confirmSystemModal() {

    const cb = _systemModalCallback;

    closeSystemModal();

    if (typeof cb === "function") {

      cb();

    }

  }

  // ==========================================================================

  // ERROR MESSAGE EXTRACTOR (Never display [object Object])

  // ==========================================================================

  function extractErrorMessage(errData, defaultMsg = "เกิดข้อผิดพลาดในการประมวลผล") {

    if (!errData) return defaultMsg;

    if (typeof errData === "string") return errData;

    const detail = (errData.detail !== undefined) ? errData.detail : (errData.message || errData.error);

    if (!detail) return defaultMsg;

    if (typeof detail === "string") return detail;

    if (Array.isArray(detail)) {

      const fieldNameMap = {

        title: "ชื่อรายการ",

        message: "ข้อความประกาศ",

        text: "ข้อความประกาศ",

        scheduled_time: "เวลาประกาศ",

        voice: "เสียงประกาศ",

        speaker_gender: "เสียงประกาศ",

        speed: "ความเร็วเสียง",

        repeats: "จำนวนครั้งที่เล่น",

        repeat_pattern: "รูปแบบการเกิดซ้ำ",

        recurrence: "รูปแบบการเกิดซ้ำ",

        specific_date: "วันที่ระบุ",

        target_date: "วันที่ระบุ",

        start_date: "วันที่เริ่มต้น",

        end_date: "วันที่สิ้นสุด",

        name: "ชื่อวันหยุด",

        holiday_type: "ประเภทวันหยุด"

      };

      const msgs = detail.map(item => {

        if (!item) return "";

        if (typeof item === "string") return item;

        const loc = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : (item.loc || "");

        const fieldName = fieldNameMap[loc] || loc || "ข้อมูล";

        const rawMsg = item.msg || "";

        if (rawMsg.includes("Field required") || item.type === "missing") {

          return `กรุณาระบุ${fieldName}`;

        }

        if (rawMsg.includes("Input should be") || rawMsg.includes("validation error")) {

          return `${fieldName} มีรูปแบบไม่ถูกต้อง`;

        }

        return rawMsg ? `${fieldName}: ${rawMsg}` : `${fieldName} ไม่ถูกต้อง`;

      });

      const joined = msgs.filter(Boolean).join(", ");

      return joined || defaultMsg;

    }

    if (typeof detail === "object") {

      try {

        return JSON.stringify(detail);

      } catch (e) {

        return defaultMsg;

      }

    }

    return String(detail);

  }

  // Global State

  const appState = {

    currentTab: "calendar",

    calendarViewMode: "list", // "list", "day", "week", "month"

    calendarDate: new Date(),

    calendarEvents: [],
    calSearchQuery: "",
    calStatusFilter: "all",
    hideEmptyHours: (typeof window !== "undefined" && window.innerWidth <= 768),
    dailyDetailCompact: true,

    allSchedules: [],

    presets: [],
    presetTypeFilter: "all",
    presetViewMode: "grid",
    presetVisibleLimit: 24,
    studioPickerOpen: false,
    studioPickerType: "all",
    studioPickerQuery: "",
    historyLogs: [],
    historyStatusFilter: "all",
    historyDaysFilter: "all",
    historySearchQuery: "",
    historyPage: 1,

    holidays: [],

    isMasterPaused: false,

    systemStatus: null,

    isRelayOn: false,

    selectedEvent: null,

    ws: null,

    theme: "light",

    previewAudioUrl: null

  };

  const THAI_MONTHS_FULL = [

    "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",

    "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"
  ];
  const THAI_MONTHS_SHORT = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."];

  const THAI_DAYS_FULL = [

    "วันอาทิตย์", "วันจันทร์", "วันอังคาร", "วันพุธ", "วันพฤหัสบดี", "วันศุกร์", "วันเสาร์"

  ];

  const THAI_DAYS_SHORT = ["อา.", "จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส."];

  // Thai Status Dictionary (Translating all internal engine states to natural Thai)

  const THAI_STATUS_MAP = {

    "STANDBY": "พร้อมทำงาน",

    "WARMING_UP": "เตรียมระบบเสียง",

    "AUDIO_LOCK": "เตรียมเล่นเสียง",

    "BROADCASTING": "กำลังประกาศเสียง",

    "COOLDOWN": "กำลังปิดระบบเสียง",

    "FAULT": "ระบบขัดข้อง",

    "PAUSED": "หยุดชั่วคราว"

  };

    // --- Single Institutional Theme (PTC SmartVoice White - Crimson Maroon) ---

  function initTheme() {

    setTheme("light");

  }

  

  function setTheme(theme) {

    appState.theme = "light";

    document.body.className = "theme-light";

    const icon = document.getElementById("themeIcon");

    const iconMobile = document.getElementById("themeIconMobile");

    const label = document.getElementById("themeBtnText");

    if (label) label.innerText = "โหมดสว่าง";

  }

  // --- Toast Notification System ---

  function showToast(message, type = "success", duration = 3500) {

    const container = document.getElementById("toastContainer");

    if (!container) return;

    const toast = document.createElement("div");

    toast.className = `toast-item toast-${type}`;

    let iconSvg = '';

    if (type === "success") {

      iconSvg = '<svg class="icon icon-sm" style="color:var(--accent-emerald);" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"></polyline></svg>';

    } else if (type === "error") {

      iconSvg = '<svg class="icon icon-sm" style="color:var(--accent-rose);" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><line x1="15" y1="9" x2="9" y2="15"></line><line x1="9" y1="9" x2="15" y2="15"></line></svg>';

    } else if (type === "info") {

      iconSvg = '<svg class="icon icon-sm" style="color:var(--accent-blue);" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="16" x2="12" y2="12"></line><line x1="12" y1="8" x2="12.01" y2="8"></line></svg>';

    } else {

      iconSvg = '<svg class="icon icon-sm" style="color:var(--accent-amber);" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>';

    }

    toast.innerHTML = iconSvg;
    const msgSpan = document.createElement("span");
    msgSpan.style.flex = "1";
    msgSpan.textContent = String(message == null ? "" : message);
    toast.appendChild(msgSpan);

    container.appendChild(toast);

    setTimeout(() => {

      toast.style.opacity = "0";

      toast.style.transform = "translateY(-6px)";

      setTimeout(() => toast.remove(), 250);

    }, duration);

  }

  // --- Concurrency Guard & Global Loading Modal Controller ---

  let isSystemLocked = false;
  let _lockBeforeUnloadBound = false;

  function _onLockedBeforeUnload(e) {
    if (!isSystemLocked) return;
    e.preventDefault();
    e.returnValue = "ระบบกำลังโหลดหรือบันทึกข้อมูลอยู่ กรุณารอสักครู่";
    return e.returnValue;
  }

  function setTopProgressBar(active) {
    const bar = document.getElementById("topSlimProgressBar");
    if (bar) bar.classList.toggle("active", !!active);
  }
  window.setTopProgressBar = setTopProgressBar;

  function _setGlobalBusyUI(active, loadingText) {
    setTopProgressBar(active);
    const overlay = document.getElementById("globalLoadingOverlay");
    const textEl = document.getElementById("globalLoadingText");
    if (active) {
      if (textEl) textEl.innerText = loadingText || "กำลังประมวลผล กรุณารอสักครู่...";
      if (overlay) overlay.classList.add("active");
      document.body.classList.add("system-busy");
      if (!_lockBeforeUnloadBound) {
        window.addEventListener("beforeunload", _onLockedBeforeUnload);
        _lockBeforeUnloadBound = true;
      }
    } else {
      if (overlay) overlay.classList.remove("active");
      document.body.classList.remove("system-busy");
      if (_lockBeforeUnloadBound) {
        window.removeEventListener("beforeunload", _onLockedBeforeUnload);
        _lockBeforeUnloadBound = false;
      }
    }
  }

  async function runWithLock(loadingText, asyncTask) {

    if (isSystemLocked) return;

    isSystemLocked = true;
    _setGlobalBusyUI(true, loadingText);

    // ปิดการใช้งานปุ่มทั้งหมดชั่วคราว ยกเว้นปุ่มหยุดฉุกเฉินและปุ่มในหน้าต่างยืนยันระบบที่ต้องกดได้ตลอดเวลา

    const buttons = document.querySelectorAll("button:not(.btn-emergency):not(#systemModalConfirmBtn):not(#systemModalCancelBtn)");

    buttons.forEach(b => {

      b.dataset.prevDisabled = b.disabled;

      b.disabled = true;

    });

    try {

      return await asyncTask();

    } finally {

      _setGlobalBusyUI(false);

      buttons.forEach(b => {

        b.disabled = (b.dataset.prevDisabled === "true");

        delete b.dataset.prevDisabled;

      });

      isSystemLocked = false;

    }

  }

  function selectStudioDispatchMode(mode) {
    const isInstant = (mode === "instant");
    const tabSched = document.getElementById("studioModeTabSchedule");
    const tabInst = document.getElementById("studioModeTabInstant");
    const panelSched = document.getElementById("studioPanelSchedule");
    const panelInst = document.getElementById("studioPanelInstant");
    if (tabSched) {
      tabSched.classList.toggle("active", !isInstant);
      tabSched.setAttribute("aria-selected", String(!isInstant));
    }
    if (tabInst) {
      tabInst.classList.toggle("active", isInstant);
      tabInst.setAttribute("aria-selected", String(isInstant));
    }
    if (panelSched) panelSched.classList.toggle("hidden", isInstant);
    if (panelInst) panelInst.classList.toggle("hidden", !isInstant);
  }
  window.selectStudioDispatchMode = selectStudioDispatchMode;

  // --- Hero Section Controller (Murata Institutional Style) ---

  const HERO_TAB_DATA = {

    calendar: {

      title: "ตารางเวลาประกาศเสียงตามสาย",

      subtitle: ""

    },

    studio: {

      title: "สตูดิโอสร้างเสียงประกาศ",

      subtitle: ""

    },

    presets: {

      title: "คลังข้อความสำเร็จรูป",

      subtitle: ""

    },
    holidays: {
      title: "จัดการวันหยุดและช่วงปิดภาคเรียน",
      subtitle: ""
    },

    history: {

      title: "ประวัติการประกาศและระบบ",

      subtitle: ""

    },

    settings: {

      title: "ตั้งค่าระบบและควบคุมอุปกรณ์",

      subtitle: ""

    }

  };

  function updateHeroSection(tabId) {

    const data = HERO_TAB_DATA[tabId] || HERO_TAB_DATA.calendar;

    const titleEl = document.getElementById("heroTitle");

    const subEl = document.getElementById("heroSubtitle");

    if (titleEl) titleEl.innerText = data.title;

    if (subEl) { subEl.innerText = data.subtitle || ""; subEl.style.display = data.subtitle ? "block" : "none"; }

  }

