  // ==================== Storage Lifecycle Manager + In-App Modal + Transparent Lock Banner ====================
  var __ptcBusyReason = "";
  var __ptcStorageLoading = false;

  function showPtcConfirmModal(title, message, confirmLabel) {
    return new Promise(function (resolve) {
      var overlay = document.getElementById("ptcInAppConfirmOverlay");
      if (!overlay) {
        overlay = document.createElement("div");
        overlay.id = "ptcInAppConfirmOverlay";
        overlay.style.cssText = "position:fixed;inset:0;z-index:10050;background:rgba(15,23,42,0.52);backdrop-filter:blur(2px);display:none;align-items:center;justify-content:center;padding:16px;";
        overlay.innerHTML =
          '<div style="width:100%;max-width:410px;background:#FFFFFF;border-radius:16px;box-shadow:0 24px 60px rgba(15,23,42,0.28);border:1px solid #E2E8F0;overflow:hidden;">' +
            '<div style="padding:16px 20px;border-bottom:1px solid #F1F5F9;display:flex;align-items:center;gap:10px;">' +
              '<span style="width:32px;height:32px;border-radius:10px;background:#FEF2F2;color:#940B2F;display:inline-flex;align-items:center;justify-content:center;font-weight:800;font-size:16px;">!</span>' +
              '<div id="ptcModalTitle" style="font-size:15px;font-weight:700;color:#0F172A;"></div>' +
            '</div>' +
            '<div id="ptcModalMsg" style="padding:16px 20px;font-size:13.5px;line-height:1.6;color:#334155;"></div>' +
            '<div style="padding:12px 20px;background:#F8FAFC;border-top:1px solid #F1F5F9;display:flex;justify-content:flex-end;gap:10px;">' +
              '<button type="button" id="ptcModalCancelBtn" class="preset-u-btn" style="height:36px;padding:0 16px;">ยกเลิก</button>' +
              '<button type="button" id="ptcModalOkBtn" class="preset-u-btn primary" style="height:36px;padding:0 18px;background:#940B2F;border-color:#940B2F;color:#FFF;"></button>' +
            '</div>' +
          '</div>';
        document.body.appendChild(overlay);
      }
      document.getElementById("ptcModalTitle").textContent = title || "ยืนยันการดำเนินการ";
      document.getElementById("ptcModalMsg").textContent = message || "";
      document.getElementById("ptcModalOkBtn").textContent = confirmLabel || "ยืนยัน";
      overlay.style.display = "flex";

      function cleanup(ans) {
        overlay.style.display = "none";
        document.removeEventListener("keydown", onKey);
        resolve(ans);
      }
      function onKey(ev) {
        if (ev.key === "Escape") cleanup(false);
      }
      document.getElementById("ptcModalCancelBtn").onclick = function () { cleanup(false); };
      document.getElementById("ptcModalOkBtn").onclick = function () { cleanup(true); };
      overlay.onclick = function (ev) { if (ev.target === overlay) cleanup(false); };
      document.addEventListener("keydown", onKey);
    });
  }

  function setPtcBusyBanner(reasonText) {
    __ptcBusyReason = String(reasonText || "").trim();
    var banner = document.getElementById("ptcGlobalBusyBanner");
    if (!banner) {
      banner = document.createElement("div");
      banner.id = "ptcGlobalBusyBanner";
      banner.style.cssText = "position:fixed;right:18px;bottom:18px;z-index:9999;max-width:420px;padding:11px 16px;border-radius:12px;background:#0F172A;color:#F8FAFC;font-size:13px;font-weight:600;box-shadow:0 10px 28px rgba(15,23,42,0.28);display:none;align-items:center;gap:10px;border:1px solid #334155;";
      document.body.appendChild(banner);
    }
    var lockTargets = ["btnSavePowerSettings", "btnSaveSystemSettings", "btnPruneCache", "btnPruneExpired", "btnRefreshStorage"];
    lockTargets.forEach(function (id) {
      var el = document.getElementById(id);
      if (!el) return;
      if (__ptcBusyReason) {
        el.disabled = true;
        el.title = "ยังกดไม่ได้: " + __ptcBusyReason;
        el.style.opacity = "0.55";
      } else {
        el.disabled = false;
        el.title = "";
        el.style.opacity = "";
      }
    });
    if (__ptcBusyReason) {
      banner.innerHTML = '<span style="width:10px;height:10px;border-radius:50%;background:#F59E0B;display:inline-block;flex-shrink:0;"></span><span>กำลังทำงาน: ' + escapeV3Html(__ptcBusyReason) + '</span>';
      banner.style.display = "flex";
    } else {
      banner.style.display = "none";
    }
  }

  async function loadBoardStorageManager(showBusy) {
    if (__ptcStorageLoading) return;
    __ptcStorageLoading = true;
    if (showBusy) setPtcBusyBanner("กำลังตรวจสอบพื้นที่และรายการไฟล์บนบอร์ดแม่...");
    try {
      var res = await fetch("/api/system/storage", { credentials: "same-origin" });
      if (!res.ok) return;
      var data = await res.json();
      var d = data.disk || {};
      var s = data.summary || {};
      var sumEl = document.getElementById("storageSummaryBar");
      if (sumEl) {
        var pct = Math.min(100, Math.max(0, Number(d.used_pct || 0)));
        var barColor = pct > 85 ? "#DC2626" : (pct > 65 ? "#D97706" : "#059669");
        sumEl.innerHTML =
          '<div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:6px;">' +
            '<span><strong>พื้นที่ดิสก์บอร์ดแม่:</strong> ว่าง <strong style="color:#059669;">' + (d.free_mb || 0) + ' MB</strong> / ทั้งหมด ' + (d.total_mb || 0) + ' MB (' + pct + '%)</span>' +
            '<span>แคชเสียง TTS: <strong>' + (s.cache_mb || 0) + ' / ' + (s.cache_limit_mb || 200) + ' MB</strong> (' + (s.cache_count || 0) + ' ไฟล์) • พรีเซ็ต: <strong>' + (s.presets_mb || 0) + ' MB</strong> (' + (s.presets_count || 0) + ' ไฟล์)</span>' +
          '</div>' +
          '<div style="height:8px;background:#E2E8F0;border-radius:999px;overflow:hidden;">' +
            '<div style="height:100%;width:' + pct + '%;background:' + barColor + ';transition:width .3s;"></div>' +
          '</div>';
      }
      var listEl = document.getElementById("storageFileList");
      var files = Array.isArray(data.files) ? data.files : [];
      if (listEl) {
        if (!files.length) {
          listEl.innerHTML = '<div style="padding:16px;text-align:center;font-size:12.5px;color:#64748B;">ยังไม่มีไฟล์แคชหรือไฟล์พรีเซ็ตในบอร์ด (พื้นที่ว่างเต็มที่)</div>';
        } else {
          listEl.innerHTML = files.map(function (f) {
            var autoDel = f.auto_delete !== false;
            var badgeBg = !autoDel ? "#ECFDF5" : (f.category === "preset_temp" ? "#FEF3C7" : "#EFF6FF");
            var badgeFg = !autoDel ? "#047857" : (f.category === "preset_temp" ? "#B45309" : "#1D4ED8");
            var statusLabel = !autoDel ? "ล็อกเก็บถาวร" : escapeV3Html(f.retention_label || "ลบอัตโนมัติ");
            var safeKey = escapeV3Html(f.file_key || "");
            var encodedKey = encodeURIComponent(f.file_key || "").replace(/'/g, "%27");
            var safeTitle = escapeV3Html(f.title || f.name);
            var previewHtml = f.preview_text && f.preview_text !== f.title
              ? '<div style="font-size:11.5px;color:#475569;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">เนื้อหา: ' + escapeV3Html(f.preview_text) + '</div>'
              : '';
            return '<div style="display:flex;justify-content:space-between;align-items:center;gap:12px;padding:10px 14px;border-bottom:1px solid #F1F5F9;font-size:12.5px;flex-wrap:wrap;">' +
              '<div style="min-width:220px;flex:1;">' +
                '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">' +
                  '<span style="font-weight:700;color:#0F172A;">' + safeTitle + '</span>' +
                  '<span style="padding:1px 7px;border-radius:6px;font-size:10.5px;font-weight:600;background:#F1F5F9;color:#475569;">' + escapeV3Html(f.source_label || "ระบบ") + '</span>' +
                '</div>' +
                previewHtml +
                '<div style="font-size:11.5px;color:#64748B;margin-top:3px;">สถานะ: <strong>' + escapeV3Html(f.usage_label || "พร้อมใช้งาน") + '</strong> • สร้างเมื่อ ' + escapeV3Html(f.age_label || "-") + ' • ' + (f.size_kb || 0) + ' KB</div>' +
              '</div>' +
              '<div style="display:flex;align-items:center;gap:10px;flex-shrink:0;flex-wrap:wrap;">' +
                '<span style="padding:3px 10px;border-radius:999px;font-size:11px;font-weight:700;background:' + badgeBg + ';color:' + badgeFg + ';">' + statusLabel + '</span>' +
                '<label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;font-size:11.5px;font-weight:700;color:' + (autoDel ? '#1D4ED8' : '#64748B') + ';user-select:none;" title="เปิด/ปิด การลบอัตโนมัติ">' +
                  '<span class="preset-switch-wrap" style="transform:scale(0.88);transform-origin:center;">' +
                    '<input type="checkbox" ' + (autoDel ? 'checked' : '') + ' onchange="toggleBoardStorageLock(decodeURIComponent(\'' + encodedKey + '\'), this.checked)">' +
                    '<span class="preset-switch-slider"></span>' +
                  '</span>' +
                  '<span style="min-width:22px;">' + (autoDel ? 'เปิด' : 'ปิด') + '</span>' +
                '</label>' +
                '<button type="button" class="preset-u-btn" style="height:28px;padding:0 10px;font-size:11.5px;color:#B91C1C;border-color:#FECACA;" onclick="deleteBoardStorageFile(decodeURIComponent(\'' + encodedKey + '\'))">ลบ</button>' +
              '</div>' +
            '</div>';
          }).join("");
        }
      }
    } catch (e) {
    } finally {
      __ptcStorageLoading = false;
      if (showBusy) setPtcBusyBanner("");
    }
  }

  async function toggleBoardStorageLock(fileKey, nextAutoDelete) {
    if (!fileKey || __ptcBusyReason) return;
    setPtcBusyBanner(nextAutoDelete ? "กำลังเปิดการลบอัตโนมัติ..." : "กำลังล็อกไฟล์ป้องกันการลบ...");
    try {
      var res = await fetch("/api/system/storage/toggle-lock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ file_key: fileKey, auto_delete: Boolean(nextAutoDelete) })
      });
      if (res.ok && typeof showToast === "function") {
        showToast(nextAutoDelete ? "เปิดการลบอัตโนมัติสำหรับไฟล์นี้แล้ว" : "ล็อกไฟล์เก็บถาวรแล้ว (จะไม่ถูกลบอัตโนมัติ)", "success");
      }
    } finally {
      setPtcBusyBanner("");
      loadBoardStorageManager(false);
    }
  }

  async function deleteBoardStorageFile(fileKey) {
    if (!fileKey || __ptcBusyReason) return;
    var ok = await showPtcConfirmModal("ยืนยันการลบไฟล์", "ต้องการลบไฟล์นี้ออกจากบอร์ดแม่เพื่อเพิ่มพื้นที่ว่างใช่หรือไม่?", "ลบไฟล์นี้");
    if (!ok) return;
    setPtcBusyBanner("กำลังลบไฟล์ " + fileKey + "...");
    try {
      var res = await fetch("/api/system/storage/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ file_key: fileKey })
      });
      if (res.ok) {
        var d = await res.json();
        if (typeof showToast === "function") showToast("ลบไฟล์สำเร็จ คืนพื้นที่ " + (d.freed_kb || 0) + " KB", "success");
      } else if (typeof showToast === "function") {
        showToast("ไม่สามารถลบไฟล์ได้", "error");
      }
    } finally {
      setPtcBusyBanner("");
      loadBoardStorageManager(false);
    }
  }

  async function pruneBoardStorage(mode) {
    if (__ptcBusyReason) return;
    var title = mode === "expired" ? "ลบไฟล์หมดอายุทั้งหมด" : "ล้างแคชเสียง TTS ทั้งหมด";
    var msg = mode === "expired"
      ? "ระบบจะลบเฉพาะไฟล์ชั่วคราวที่หมดอายุแล้ว (ไฟล์ที่ล็อกปิดการลบไว้จะไม่ถูกลบ)"
      : "ระบบจะล้างแคชเสียง TTS ที่เปิดการลบอัตโนมัติไว้เพื่อคืนพื้นที่ว่าง (ไฟล์ที่ล็อกไว้จะยังอยู่ครบ)";
    var ok = await showPtcConfirmModal(title, msg, "ยืนยันดำเนินการ");
    if (!ok) return;
    setPtcBusyBanner("กำลัง" + title + "...");
    try {
      var res = await fetch("/api/system/storage/prune", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ mode: mode })
      });
      if (res.ok) {
        var d = await res.json();
        var extra = d.skipped_locked ? " (ข้ามไฟล์ที่ล็อกไว้ " + d.skipped_locked + " ไฟล์)" : "";
        if (typeof showToast === "function") showToast("ลบแล้ว " + (d.deleted_count || 0) + " ไฟล์ คืนพื้นที่ " + (d.freed_mb || 0) + " MB" + extra, "success");
      }
    } finally {
      setPtcBusyBanner("");
      loadBoardStorageManager(false);
    }
  }

  // Auto-attach X-Request-Id (Idempotency) on broadcast POSTs & show transparent busy banner
  (function () {
    var origFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
      var url = typeof input === "string" ? input : (input && input.url ? input.url : "");
      var opts = init ? Object.assign({}, init) : {};
      var method = String(opts.method || "GET").toUpperCase();
      var isBroadcast = method === "POST" && (url.indexOf("/api/broadcast/instant") !== -1 || url.indexOf("/api/broadcast/now") !== -1 || url.indexOf("/api/broadcast/test-pa") !== -1);
      if (isBroadcast) {
        var headers = new Headers(opts.headers || {});
        if (!headers.has("X-Request-Id")) {
          headers.set("X-Request-Id", "req-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8));
        }
        opts.headers = headers;
        setPtcBusyBanner("กำลังสร้างเสียงและส่งคำสั่งประกาศไปยังบอร์ด...");
        return origFetch(input, opts).finally(function () {
          setTimeout(function () { setPtcBusyBanner(""); }, 600);
        });
      }
      return origFetch(input, opts);
    };
    window.addEventListener("load", function () {
      setTimeout(function () { loadBoardStorageManager(false); }, 800);
    });
  })();

