  const _THAI_DP_MONTHS_FULL = [
    "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
    "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"
  ];
  const _THAI_DP_MONTHS_SHORT = [
    "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
    "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."
  ];
  const _THAI_DP_WEEKDAYS_SHORT = ["อา", "จ", "อ", "พ", "พฤ", "ศ", "ส"];

  let _activeThaiDateInput = null;
  let _thaiDpViewYear = new Date().getFullYear();
  let _thaiDpViewMonth = new Date().getMonth();

  function formatThaiDateDisplay(isoStr) {
    if (!isoStr || !/^\d{4}-\d{2}-\d{2}$/.test(isoStr)) return "";
    const parts = isoStr.split("-");
    const y = parseInt(parts[0], 10);
    const m = parseInt(parts[1], 10) - 1;
    const d = parseInt(parts[2], 10);
    const beYear = y + 543;
    return `${String(d).padStart(2, "0")}/${String(m + 1).padStart(2, "0")}/${beYear}`;
  }

  function syncThaiDateDisplay(inputEl) {
    if (!inputEl || !inputEl._thaiOverlayText) return;
    const formatted = formatThaiDateDisplay(inputEl.value);
    if (formatted) {
      inputEl._thaiOverlayText.textContent = formatted;
      inputEl._thaiOverlayWrap.classList.remove("is-empty");
    } else {
      inputEl._thaiOverlayText.textContent = "วัน/เดือน/ปี (พ.ศ.)";
      inputEl._thaiOverlayWrap.classList.add("is-empty");
    }
  }

  function setNativeInputValueAndNotify(inputEl, val) {
    const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
    if (desc && desc.set) {
      desc.set.call(inputEl, val);
    } else {
      inputEl.value = val;
    }
    syncThaiDateDisplay(inputEl);
    inputEl.dispatchEvent(new Event("input", { bubbles: true }));
    inputEl.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function renderThaiDatePopover() {
    const pop = document.getElementById("thaiDatePickerPopover");
    if (!pop || !_activeThaiDateInput) return;

    const today = new Date();
    const todayIso = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
    const selectedIso = _activeThaiDateInput.value;

    const firstDay = new Date(_thaiDpViewYear, _thaiDpViewMonth, 1);
    const startWeekday = firstDay.getDay();
    const daysInMonth = new Date(_thaiDpViewYear, _thaiDpViewMonth + 1, 0).getDate();
    const prevMonthDays = new Date(_thaiDpViewYear, _thaiDpViewMonth, 0).getDate();

    const curYear = today.getFullYear();
    let yearOptionsHtml = "";
    for (let y = curYear - 2; y <= curYear + 5; y++) {
      yearOptionsHtml += `<option value="${y}" ${y === _thaiDpViewYear ? "selected" : ""}>พ.ศ. ${y + 543}</option>`;
    }
    let monthOptionsHtml = _THAI_DP_MONTHS_FULL.map((mName, idx) =>
      `<option value="${idx}" ${idx === _thaiDpViewMonth ? "selected" : ""}>${mName}</option>`
    ).join("");

    let daysHtml = "";
    for (let i = startWeekday - 1; i >= 0; i--) {
      const d = prevMonthDays - i;
      const pm = _thaiDpViewMonth === 0 ? 11 : _thaiDpViewMonth - 1;
      const py = _thaiDpViewMonth === 0 ? _thaiDpViewYear - 1 : _thaiDpViewYear;
      const iso = `${py}-${String(pm + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
      daysHtml += `<button type="button" class="thai-dp-day is-other" data-iso="${iso}">${d}</button>`;
    }
    for (let d = 1; d <= daysInMonth; d++) {
      const iso = `${_thaiDpViewYear}-${String(_thaiDpViewMonth + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
      const cls = ["thai-dp-day"];
      if (iso === todayIso) cls.push("is-today");
      if (iso === selectedIso) cls.push("is-selected");
      daysHtml += `<button type="button" class="${cls.join(" ")}" data-iso="${iso}">${d}</button>`;
    }
    const totalCells = startWeekday + daysInMonth;
    const trailing = (7 - (totalCells % 7)) % 7;
    for (let d = 1; d <= trailing; d++) {
      const nm = _thaiDpViewMonth === 11 ? 0 : _thaiDpViewMonth + 1;
      const ny = _thaiDpViewMonth === 11 ? _thaiDpViewYear + 1 : _thaiDpViewYear;
      const iso = `${ny}-${String(nm + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
      daysHtml += `<button type="button" class="thai-dp-day is-other" data-iso="${iso}">${d}</button>`;
    }

    pop.innerHTML = `
      <div class="thai-dp-header">
        <button type="button" class="thai-dp-nav-btn" id="thaiDpPrevBtn" aria-label="เดือนก่อนหน้า">&#8249;</button>
        <div class="thai-dp-title">
          <select class="thai-dp-select" id="thaiDpMonthSel">${monthOptionsHtml}</select>
          <select class="thai-dp-select" id="thaiDpYearSel">${yearOptionsHtml}</select>
        </div>
        <button type="button" class="thai-dp-nav-btn" id="thaiDpNextBtn" aria-label="เดือนถัดไป">&#8250;</button>
      </div>
      <div class="thai-dp-weekdays">
        ${_THAI_DP_WEEKDAYS_SHORT.map(w => `<span>${w}</span>`).join("")}
      </div>
      <div class="thai-dp-days">
        ${daysHtml}
      </div>
      <div class="thai-dp-footer">
        <button type="button" class="thai-dp-foot-btn clear" id="thaiDpClearBtn">ล้างค่า</button>
        <button type="button" class="thai-dp-foot-btn today" id="thaiDpTodayBtn">วันนี้</button>
      </div>
    `;

    pop.querySelector("#thaiDpPrevBtn").onclick = (e) => {
      e.stopPropagation();
      if (_thaiDpViewMonth === 0) {
        _thaiDpViewMonth = 11;
        _thaiDpViewYear -= 1;
      } else {
        _thaiDpViewMonth -= 1;
      }
      renderThaiDatePopover();
    };
    pop.querySelector("#thaiDpNextBtn").onclick = (e) => {
      e.stopPropagation();
      if (_thaiDpViewMonth === 11) {
        _thaiDpViewMonth = 0;
        _thaiDpViewYear += 1;
      } else {
        _thaiDpViewMonth += 1;
      }
      renderThaiDatePopover();
    };
    pop.querySelector("#thaiDpMonthSel").onchange = (e) => {
      _thaiDpViewMonth = parseInt(e.target.value, 10);
      renderThaiDatePopover();
    };
    pop.querySelector("#thaiDpYearSel").onchange = (e) => {
      _thaiDpViewYear = parseInt(e.target.value, 10);
      renderThaiDatePopover();
    };
    pop.querySelectorAll(".thai-dp-day").forEach(btn => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const iso = btn.getAttribute("data-iso");
        if (_activeThaiDateInput && iso) {
          setNativeInputValueAndNotify(_activeThaiDateInput, iso);
        }
        closeThaiDatePopover();
      };
    });
    pop.querySelector("#thaiDpClearBtn").onclick = (e) => {
      e.stopPropagation();
      if (_activeThaiDateInput) {
        setNativeInputValueAndNotify(_activeThaiDateInput, "");
      }
      closeThaiDatePopover();
    };
    pop.querySelector("#thaiDpTodayBtn").onclick = (e) => {
      e.stopPropagation();
      if (_activeThaiDateInput) {
        setNativeInputValueAndNotify(_activeThaiDateInput, todayIso);
      }
      closeThaiDatePopover();
    };
  }

  function openThaiDatePopover(inputEl) {
    const pop = document.getElementById("thaiDatePickerPopover");
    if (!pop || !inputEl) return;
    _activeThaiDateInput = inputEl;
    if (inputEl.value && /^\d{4}-\d{2}-\d{2}$/.test(inputEl.value)) {
      const pts = inputEl.value.split("-");
      _thaiDpViewYear = parseInt(pts[0], 10);
      _thaiDpViewMonth = parseInt(pts[1], 10) - 1;
    } else {
      const now = new Date();
      _thaiDpViewYear = now.getFullYear();
      _thaiDpViewMonth = now.getMonth();
    }
    renderThaiDatePopover();
    pop.classList.add("active");

    const rect = inputEl.getBoundingClientRect();
    const popW = pop.offsetWidth || 292;
    const popH = pop.offsetHeight || 310;
    let left = rect.left;
    let top = rect.bottom + 6;
    if (left + popW > window.innerWidth - 12) {
      left = Math.max(12, window.innerWidth - popW - 12);
    }
    if (top + popH > window.innerHeight - 12) {
      top = Math.max(12, rect.top - popH - 6);
    }
    pop.style.left = `${left}px`;
    pop.style.top = `${top}px`;
  }

  function closeThaiDatePopover() {
    const pop = document.getElementById("thaiDatePickerPopover");
    if (pop) pop.classList.remove("active");
    _activeThaiDateInput = null;
  }

  function initThaiDatePickers() {
    const nativeDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
    document.querySelectorAll('input[type="date"]').forEach((inputEl) => {
      if (inputEl.dataset.thaiDateEnhanced === "1") return;
      inputEl.dataset.thaiDateEnhanced = "1";

      const wrap = document.createElement("div");
      wrap.className = "thai-date-wrap";
      inputEl.parentNode.insertBefore(wrap, inputEl);
      wrap.appendChild(inputEl);

      const overlay = document.createElement("div");
      overlay.className = "thai-date-overlay";
      const txtSpan = document.createElement("span");
      txtSpan.className = "tabular-nums";
      const iconSvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      iconSvg.setAttribute("class", "icon icon-sm");
      iconSvg.setAttribute("viewBox", "0 0 24 24");
      iconSvg.setAttribute("style", "width:15px; height:15px; color:#64748B; flex-shrink:0;");
      iconSvg.innerHTML = '<rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect><line x1="16" y1="2" x2="16" y2="6"></line><line x1="8" y1="2" x2="8" y2="6"></line><line x1="3" y1="10" x2="21" y2="10"></line>';
      overlay.appendChild(txtSpan);
      overlay.appendChild(iconSvg);
      wrap.appendChild(overlay);

      inputEl.classList.add("thai-date-native");
      inputEl._thaiOverlayWrap = overlay;
      inputEl._thaiOverlayText = txtSpan;

      if (nativeDesc) {
        Object.defineProperty(inputEl, "value", {
          configurable: true,
          get() {
            return nativeDesc.get.call(this);
          },
          set(v) {
            nativeDesc.set.call(this, v);
            syncThaiDateDisplay(this);
          }
        });
      }

      inputEl.addEventListener("mousedown", (e) => {
        e.preventDefault();
        openThaiDatePopover(inputEl);
      });
      inputEl.addEventListener("click", (e) => {
        e.preventDefault();
        openThaiDatePopover(inputEl);
      });
      inputEl.addEventListener("input", () => syncThaiDateDisplay(inputEl));
      inputEl.addEventListener("change", () => syncThaiDateDisplay(inputEl));
      syncThaiDateDisplay(inputEl);
    });

    document.addEventListener("mousedown", (e) => {
      const pop = document.getElementById("thaiDatePickerPopover");
      if (!pop || !pop.classList.contains("active")) return;
      if (pop.contains(e.target)) return;
      if (e.target && e.target.dataset && e.target.dataset.thaiDateEnhanced === "1") return;
      closeThaiDatePopover();
    });
  }

  document.addEventListener("DOMContentLoaded", initThaiDatePickers);

  var _serverTimeOffsetMs = null;
  var studioState = {
    voice: "female",
    speed: "1.00x",
    useChime: true,
    useOutro: true,
    repeats: 1,
    repeatPattern: "daily",
    editingScheduleId: null
  };

