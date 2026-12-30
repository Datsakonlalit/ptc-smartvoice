  // --- Tab 3: Announcement History Controller ---

  function cleanLogMessage(log) {

    let text = log.details || log.target || "-";

    // Strip technical prefixes for clean Thai presentation

    text = text.replace(/^Broadcasted message:\s*/i, "");

    text = text.replace(/^Broadcasted:\s*/i, "");

    text = text.replace(/^ส่งประกาศด่วนทันที:\s*/i, "");

    text = text.replace(/^Completed playback of\s*['"]?/i, "ประกาศเสียง: ");

    return text;

  }

  function getLogStatusBadge(log) {
    const st = (log.status || "").toUpperCase();
    const act = (log.action || "").toUpperCase();
    if (act.includes("EMERGENCY") || st.includes("EMERGENCY") || st === "HALTED") {
      return `<span class="badge-pill failed">หยุดฉุกเฉิน</span>`;
    }
    if (st === "DENIED" || st === "LOCKED" || act.includes("LOGIN_FAILED")) {
      return `<span class="badge-pill failed">เข้าสู่ระบบไม่สำเร็จ</span>`;
    }
    if (st === "FAILED" || st === "ERROR" || st === "OFFLINE") {
      return `<span class="badge-pill failed">ไม่สำเร็จ</span>`;
    }
    if (st === "SKIPPED" || st === "DISABLED") {
      return `<span class="badge-pill">${st === "SKIPPED" ? "งดประกาศ" : "ปิดใช้งาน"}</span>`;
    }
    if (act.includes("LOGIN_SUCCESS")) {
      return `<span class="badge-pill success">เข้าสู่ระบบสำเร็จ</span>`;
    }
    if (act.includes("BROADCAST") || act.includes("SCHEDULE") || act.includes("INSTANT") || act.includes("PLAY") || st === "TRIGGERED") {
      return `<span class="badge-pill success">ประกาศสำเร็จ</span>`;
    }
    if (st === "SUCCESS" || st === "RECOVERED") {
      return `<span class="badge-pill success">ดำเนินการสำเร็จ</span>`;
    }
    return `<span class="badge-pill success">บันทึกเหตุการณ์</span>`;
  }

  function toggleHistoryRow(event, logId) {

    if (event.target.closest("button") || event.target.closest("a") || event.target.tagName === "INPUT") {

      return;

    }

    const row = event.currentTarget;

    const cbs = row.querySelectorAll(`.history-row-cb`);

    if (cbs.length > 0) {

      const newState = !cbs[0].checked;

      cbs.forEach(cb => { cb.checked = newState; });

      updateHistorySelection();

    }

  }

  function onCheckboxStateChanged(event, logId) {

    const row = event.target.closest(".history-row");

    if (row) {

      const cbs = row.querySelectorAll(`.history-row-cb`);

      cbs.forEach(cb => { cb.checked = event.target.checked; });

    }

    updateHistorySelection();

  }

  function updateHistorySelection() {

    const rows = document.querySelectorAll(".history-row");

    let selectedCount = 0;

    const totalRows = rows.length;

    rows.forEach(row => {

      const cb = row.querySelector(".history-row-cb");

      if (cb && cb.checked) {

        selectedCount++;

        row.classList.add("row-selected");

      } else {

        row.classList.remove("row-selected");

      }

    });

    const btnBulk = document.getElementById("btnBulkDeleteLogs");

    const countSpan = document.getElementById("historySelectedCount");

    const masterCb = document.getElementById("historySelectAll");

    if (countSpan) countSpan.innerText = selectedCount;

    if (btnBulk) btnBulk.style.display = selectedCount > 0 ? "inline-flex" : "none";

    if (masterCb && totalRows > 0) {

      masterCb.checked = (selectedCount === totalRows);

      masterCb.indeterminate = (selectedCount > 0 && selectedCount < totalRows);

    } else if (masterCb) {

      masterCb.checked = false;

      masterCb.indeterminate = false;

    }

  }

  function toggleSelectAllHistory(checked) {

    const checkboxes = document.querySelectorAll(".history-row-cb");

    checkboxes.forEach(cb => { cb.checked = checked; });

    updateHistorySelection();

  }

  async function bulkDeleteSelectedHistory() {

    const checkedBoxes = Array.from(document.querySelectorAll(".history-row-cb:checked"));

    const ids = Array.from(new Set(checkedBoxes.map(cb => parseInt(cb.value, 10)).filter(n => !isNaN(n))));

    if (ids.length === 0) return;

    showSystemModal({

      type: "danger",

      title: "ยืนยันการลบประวัติหลายรายการ",

      message: `คุณต้องการลบประวัติการประกาศที่เลือกจำนวน ${ids.length} รายการใช่หรือไม่? เมื่อลบแล้วจะไม่สามารถกู้คืนได้`,

      confirmText: `ลบ ${ids.length} รายการ`,

      cancelText: "ยกเลิก",

      onConfirm: async () => {

        await runWithLock("กำลังลบประวัติที่เลือก...", async () => {

          try {

            const res = await fetch("/api/logs/bulk-delete", {

              method: "POST",

              headers: { "Content-Type": "application/json" },

              body: JSON.stringify({ ids: ids })

            });

            if (res.ok) {

              const data = await res.json();

              showToast(`ลบประวัติสำเร็จ ${data.deleted_count || ids.length} รายการ`, "success");

              await loadHistoryLogs();

            } else {

              const err = await res.json().catch(() => ({}));

              showToast(extractErrorMessage(err, "ไม่สามารถลบประวัติได้"), "error");

            }

          } catch (e) {

            showToast("เกิดข้อผิดพลาดในการเชื่อมต่อเพื่อลบประวัติ", "error");

          }

        });

      }

    });

  }

  const HISTORY_PAGE_SIZE = 20;

  function isHistoryLogError(l) {
    const st = String(l.status || "").toLowerCase();
    const msg = String(l.message || l.details || "").toLowerCase();
    return st === "error" || st === "failed" || st === "fail" || msg.includes("ล้มเหลว") || msg.includes("ขัดข้อง") || msg.includes("error");
  }

  function updateHistoryFilterCounts(allLogs) {
    const allCnt = allLogs.length;
    let errCnt = 0;
    allLogs.forEach(l => { if (isHistoryLogError(l)) errCnt++; });
    const okCnt = allCnt - errCnt;
    const elAll = document.getElementById("historyPillCnt_all");
    const elOk = document.getElementById("historyPillCnt_success");
    const elErr = document.getElementById("historyPillCnt_error");
    if (elAll) elAll.textContent = String(allCnt);
    if (elOk) elOk.textContent = String(okCnt);
    if (elErr) elErr.textContent = String(errCnt);
  }

  function setHistoryStatusFilter(status) {
    appState.historyStatusFilter = status || "all";
    appState.historyPage = 1;
    ["all", "success", "error"].forEach(s => {
      const btn = document.getElementById(`historyFilterPill_${s}`);
      if (btn) btn.classList.toggle("active", s === appState.historyStatusFilter);
    });
    renderHistoryTable();
  }

  function setHistoryDaysFilter(days) {
    appState.historyDaysFilter = days || "all";
    appState.historyPage = 1;
    renderHistoryTable();
  }

  function handleHistorySearchInput() {
    const inp = document.getElementById("historySearchInput");
    appState.historySearchQuery = (inp ? inp.value : "").trim().toLowerCase();
    appState.historyPage = 1;
    renderHistoryTable();
  }

  function changeHistoryPage(delta) {
    appState.historyPage = Math.max(1, (appState.historyPage || 1) + delta);
    renderHistoryTable();
  }

  function renderHistoryTable() {
    const tbody = document.getElementById("historyTableBody");
    const pagBar = document.getElementById("historyPaginationBar");
    if (!tbody) return;

    tbody.innerHTML = "";
    const masterCb = document.getElementById("historySelectAll");
    if (masterCb) {
      masterCb.checked = false;
      masterCb.indeterminate = false;
    }

    const allLogs = appState.historyLogs || [];
    updateHistoryFilterCounts(allLogs);

    const nowMs = Date.now();
    const daysFilter = appState.historyDaysFilter || "all";
    const statusFilter = appState.historyStatusFilter || "all";
    const query = appState.historySearchQuery || "";

    const filtered = allLogs.filter(l => {
      if (statusFilter === "error" && !isHistoryLogError(l)) return false;
      if (statusFilter === "success" && isHistoryLogError(l)) return false;
      if (daysFilter !== "all") {
        const dtMs = new Date(l.timestamp).getTime();
        if (!Number.isNaN(dtMs)) {
          if (daysFilter === "1") {
            const d1 = new Date(l.timestamp);
            const nowD = new Date();
            if (d1.getFullYear() !== nowD.getFullYear() || d1.getMonth() !== nowD.getMonth() || d1.getDate() !== nowD.getDate()) return false;
          } else if (daysFilter === "7") {
            if ((nowMs - dtMs) > 7 * 86400000) return false;
          }
        }
      }
      if (query) {
        const text = String(cleanLogMessage(l) || "").toLowerCase();
        if (!text.includes(query)) return false;
      }
      return true;
    });

    if (filtered.length === 0) {
      const emptyMsg = allLogs.length === 0
        ? "ไม่พบประวัติการประกาศย้อนหลังในช่วง 30 วัน"
        : "ไม่พบประวัติที่ตรงกับเงื่อนไขการค้นหา";
      tbody.innerHTML = `<tr><td colspan="5" class="desktop-table-cell" style="text-align:center; padding:24px; color:var(--text-muted);">${emptyMsg}</td><td class="mobile-card-cell" style="text-align:center; padding:24px; color:var(--text-muted);">${emptyMsg}</td></tr>`;
      if (pagBar) pagBar.style.display = "none";
      updateHistorySelection();
      return;
    }

    const totalPages = Math.max(1, Math.ceil(filtered.length / HISTORY_PAGE_SIZE));
    if (appState.historyPage > totalPages) appState.historyPage = totalPages;
    const startIdx = (appState.historyPage - 1) * HISTORY_PAGE_SIZE;
    const pageItems = filtered.slice(startIdx, startIdx + HISTORY_PAGE_SIZE);

    pageItems.forEach(l => {
      const dt = new Date(l.timestamp);
      const pad = n => String(n).padStart(2, "0");
      const yearBE = dt.getFullYear() + 543;
      const dtStr = `${pad(dt.getDate())}/${pad(dt.getMonth() + 1)}/${yearBE} ${pad(dt.getHours())}:${pad(dt.getMinutes())}:${pad(dt.getSeconds())} น.`;
      const msgText = cleanLogMessage(l);
      const safeMsgText = escapeHtml(msgText);
      const statusBadge = getLogStatusBadge(l);
      const tr = document.createElement("tr");
      tr.className = "history-row";
      tr.setAttribute("onclick", `toggleHistoryRow(event, ${l.id})`);
      tr.innerHTML = `
        <td class="desktop-table-cell" style="text-align:center;">
          <input type="checkbox" class="history-row-cb" value="${l.id}" onclick="event.stopPropagation()" onchange="onCheckboxStateChanged(event, ${l.id})">
        </td>
        <td class="tabular-nums desktop-table-cell" style="white-space:nowrap; font-size:12.5px;">${dtStr}</td>
        <td class="desktop-table-cell" style="word-break:break-word; font-size:13px; color:var(--text-primary);">${safeMsgText}</td>
        <td class="desktop-table-cell" style="text-align:center;">${statusBadge}</td>
        <td class="desktop-table-cell" style="text-align:center;">
          <button type="button" class="preset-u-btn danger" onclick="event.stopPropagation(); deleteHistoryLog(${l.id})" style="width:72px; height:32px; padding:0;" title="ลบรายการนี้">ลบ</button>
        </td>
        <td class="mobile-card-cell">
          <div class="mcard-top-row">
            <div class="mcard-meta">
              <input type="checkbox" class="history-row-cb" value="${l.id}" onclick="event.stopPropagation()" onchange="onCheckboxStateChanged(event, ${l.id})" style="margin-right:4px;">
              <span class="mcard-time tabular-nums">${dtStr}</span>
            </div>
            <div class="mcard-status">${statusBadge}</div>
          </div>
          <div class="mcard-details" style="margin:8px 0; font-size:13.5px; color:var(--text-primary); font-weight:500; word-break:break-word;">
            ${safeMsgText}
          </div>
          <div style="display:flex; justify-content:flex-end; padding-top:6px; border-top:1px solid var(--border-subtle);">
            <button type="button" class="preset-u-btn danger" onclick="event.stopPropagation(); deleteHistoryLog(${l.id})" style="height:32px; padding:0 14px;">ลบประวัติ</button>
          </div>
        </td>
      `;
      tbody.appendChild(tr);
    });

    if (pagBar) {
      const endIdx = Math.min(startIdx + HISTORY_PAGE_SIZE, filtered.length);
      pagBar.style.display = "flex";
      pagBar.innerHTML = `
        <span class="tabular-nums" style="font-size:12.5px; color:#475569;">แสดง <strong>${startIdx + 1}–${endIdx}</strong> จาก <strong>${filtered.length}</strong> รายการ</span>
        <div class="hv-pagination-actions">
          <button type="button" class="preset-u-btn" id="btnHistoryPrev" onclick="changeHistoryPage(-1)" ${appState.historyPage <= 1 ? "disabled" : ""} style="min-width:86px;">ก่อนหน้า</button>
          <span class="tabular-nums" style="padding:0 6px; font-weight:700; font-size:12.5px; color:#0F172A;">หน้า ${appState.historyPage} / ${totalPages}</span>
          <button type="button" class="preset-u-btn" id="btnHistoryNext" onclick="changeHistoryPage(1)" ${appState.historyPage >= totalPages ? "disabled" : ""} style="min-width:86px;">ถัดไป</button>
        </div>
      `;
    }

    updateHistorySelection();
  }

  async function loadHistoryLogs() {
    try {
      const res = await fetch("/api/logs?limit=200&days=30");
      if (!res.ok) return;
      appState.historyLogs = await res.json();
      renderHistoryTable();
    } catch (e) {}
  }

  async function deleteHistoryLog(logId) {

    showSystemModal({

      type: "danger",

      title: "ยืนยันการลบประวัติการประกาศ",

      message: "คุณต้องการลบประวัติการประกาศรายการนี้ใช่หรือไม่? เมื่อลบแล้วจะไม่สามารถกู้คืนได้",

      confirmText: "ลบประวัติ",

      cancelText: "ยกเลิก",

      onConfirm: async () => {

        await runWithLock("กำลังลบประวัติการประกาศ...", async () => {

          try {

            const res = await fetch(`/api/logs/${logId}`, { method: "DELETE" });

            if (res.ok) {

              showToast("ลบประวัติการประกาศเรียบร้อยแล้ว", "success");

              await loadHistoryLogs();

            } else {

              const err = await res.json().catch(() => ({}));

              showToast(extractErrorMessage(err, "ไม่สามารถลบประวัติการประกาศได้"), "error");

            }

          } catch (e) {

            showToast("เกิดข้อผิดพลาดในการเชื่อมต่อเพื่อลบรายการ", "error");

          }

        });

      }

    });

  }

