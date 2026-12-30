  // --- Bootstrap on Load ---

  window.addEventListener("DOMContentLoaded", async () => {

    initTheme();
    initCalendarResizer();
    initMinuteOptions();
    updateClock();

    setInterval(updateClock, 1000);

    initRealtimeFeed();

    const dateInput = document.getElementById("schedSpecificDateInput");

    if (dateInput) {

      const _bootD = new Date();
      const todayStr = `${_bootD.getFullYear()}-${String(_bootD.getMonth() + 1).padStart(2, "0")}-${String(_bootD.getDate()).padStart(2, "0")}`;

      dateInput.min = todayStr;

      if (!dateInput.value) dateInput.value = todayStr;

    }

    await loadAllInitialData();

    onStudioTextInput();

    updatePreSaveSummary();

    setTimeout(() => scrollToRedLine(false), 80);

    initV3AuthSession();
    loadV3ChildNodes(false);
    if (typeof loadScheduleProfiles === "function") loadScheduleProfiles();
    if (typeof loadWebRemoteShareInfo === "function") loadWebRemoteShareInfo(false);
    if (typeof pollSystemHealthBanner === "function") {
      pollSystemHealthBanner(false);
      if (!window.__sysHealthBannerTimer) {
        window.__sysHealthBannerTimer = setInterval(function () {
          pollSystemHealthBanner(false);
        }, 20000);
      }
    }

  });

  function _buildWebOfflineQrSvg(text, sizePx = 102) {
    const bytes = Array.from(new TextEncoder().encode(String(text || location.origin))).slice(0, 78);
    const N = 33;
    const bits = [];
    const pushBits = (v, len) => { for (let i = len - 1; i >= 0; i--) bits.push((v >>> i) & 1); };
    pushBits(0b0100, 4);
    pushBits(bytes.length, 8);
    bytes.forEach(b => pushBits(b, 8));
    pushBits(0, Math.min(4, 640 - bits.length));
    while (bits.length % 8 !== 0) bits.push(0);
    const dataCw = [];
    for (let i = 0; i < bits.length; i += 8) {
      let b = 0;
      for (let j = 0; j < 8; j++) b = (b << 1) | bits[i + j];
      dataCw.push(b);
    }
    const padBytes = [0xEC, 0x11];
    for (let p = 0; dataCw.length < 80; p++) dataCw.push(padBytes[p & 1]);
    const gfExp = new Uint8Array(512), gfLog = new Uint8Array(256);
    let x = 1;
    for (let i = 0; i < 255; i++) { gfExp[i] = x; gfLog[x] = i; x <<= 1; if (x & 0x100) x ^= 0x11D; }
    for (let i = 255; i < 512; i++) gfExp[i] = gfExp[i - 255];
    const gfMul = (a, b) => (a && b) ? gfExp[gfLog[a] + gfLog[b]] : 0;
    let gen = [1];
    for (let i = 0; i < 20; i++) {
      const next = new Array(gen.length + 1).fill(0);
      for (let j = 0; j < gen.length; j++) { next[j] ^= gen[j]; next[j + 1] ^= gfMul(gen[j], gfExp[i]); }
      gen = next;
    }
    const rem = new Uint8Array(20);
    for (const cw of dataCw) {
      const factor = cw ^ rem[0];
      for (let i = 0; i < 19; i++) rem[i] = rem[i + 1] ^ gfMul(gen[i + 1], factor);
      rem[19] = gfMul(gen[20], factor);
    }
    const allCw = dataCw.concat(Array.from(rem));
    const mat = Array.from({ length: N }, () => new Int8Array(N).fill(-1));
    const res = Array.from({ length: N }, () => new Uint8Array(N));
    const setMod = (r, c, v) => { if (r >= 0 && r < N && c >= 0 && c < N) { mat[r][c] = v ? 1 : 0; res[r][c] = 1; } };
    const drawFinder = (r0, c0) => {
      for (let r = -1; r <= 7; r++) for (let c = -1; c <= 7; c++) {
        const inside = r >= 0 && r <= 6 && c >= 0 && c <= 6;
        setMod(r0 + r, c0 + c, inside && (r === 0 || r === 6 || c === 0 || c === 6 || (r >= 2 && r <= 4 && c >= 2 && c <= 4)));
      }
    };
    drawFinder(0, 0); drawFinder(0, N - 7); drawFinder(N - 7, 0);
    for (let r = -2; r <= 2; r++) for (let c = -2; c <= 2; c++) setMod(26 + r, 26 + c, Math.max(Math.abs(r), Math.abs(c)) !== 1);
    for (let i = 8; i < N - 8; i++) { setMod(6, i, (i & 1) === 0); setMod(i, 6, (i & 1) === 0); }
    setMod(N - 8, 8, 1);
    for (let i = 0; i < 9; i++) { if (i !== 6) { res[8][i] = 1; res[i][8] = 1; } }
    for (let i = 0; i < 8; i++) { res[8][N - 1 - i] = 1; res[N - 1 - i][8] = 1; }
    let bitIdx = 0;
    const totalBits = allCw.length * 8;
    for (let col = N - 1; col > 0; col -= 2) {
      if (col === 6) col--;
      const up = ((N - 1 - col) & 2) === 0;
      for (let step = 0; step < N; step++) {
        const r = up ? (N - 1 - step) : step;
        for (let dx = 0; dx < 2; dx++) {
          const c = col - dx;
          if (res[r][c]) continue;
          let b = 0;
          if (bitIdx < totalBits) { b = (allCw[bitIdx >> 3] >>> (7 - (bitIdx & 7))) & 1; bitIdx++; }
          if (((r + c) & 1) === 0) b ^= 1;
          mat[r][c] = b;
        }
      }
    }
    const fmt = 0x77C4;
    const f1 = [[8,0],[8,1],[8,2],[8,3],[8,4],[8,5],[8,7],[8,8],[7,8],[5,8],[4,8],[3,8],[2,8],[1,8],[0,8]];
    const f2 = [[N-1,8],[N-2,8],[N-3,8],[N-4,8],[N-5,8],[N-6,8],[N-7,8],[8,N-8],[8,N-7],[8,N-6],[8,N-5],[8,N-4],[8,N-3],[8,N-2],[8,N-1]];
    for (let i = 0; i < 15; i++) { const bit = (fmt >>> (14 - i)) & 1; mat[f1[i][0]][f1[i][1]] = bit; mat[f2[i][0]][f2[i][1]] = bit; }
    let rects = "";
    for (let r = 0; r < N; r++) for (let c = 0; c < N; c++) if (mat[r][c] === 1) rects += `<rect x="${c + 2}" y="${r + 2}" width="1" height="1"/>`;
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${N + 4} ${N + 4}" width="${sizePx}" height="${sizePx}" shape-rendering="crispEdges"><rect width="${N + 4}" height="${N + 4}" fill="#ffffff"/><g fill="#111827">${rects}</g></svg>`;
  }

  async function loadWebRemoteShareInfo(forceRefresh = false) {
    try {
      const r = await fetch("/api/network/remote-share" + (forceRefresh ? "?refresh=true" : ""));
      if (!r.ok) return;
      const d = await r.json();
      const shareUrl = d.share_url || d.funnel_url || d.lan_url || location.origin;
      const inp = document.getElementById("webRemoteShareUrl");
      if (inp) inp.value = shareUrl;
      const qr = document.getElementById("webRemoteShareQr");
      if (qr && shareUrl) qr.innerHTML = _buildWebOfflineQrSvg(shareUrl, 102);
      const badge = document.getElementById("webRemoteShareStatusBadge");
      if (badge) {
        if (d.funnel_active && d.funnel_url) {
          badge.style.background = "#DCFCE7";
          badge.style.color = "#15803D";
          badge.textContent = "Tailscale Funnel เปิดใช้งานอยู่";
        } else {
          badge.style.background = "#FEF3C7";
          badge.style.color = "#92400E";
          badge.textContent = "โหมด LAN ภายใน";
        }
      }
      const meta = document.getElementById("webRemoteShareMeta");
      if (meta) {
        const ssidTxt = d.active_ssid ? `Wi-Fi: ${d.active_ssid}` : "Wi-Fi: -";
        const lanTxt = d.lan_url ? `LAN: ${d.lan_url}` : "";
        const savedCnt = Array.isArray(d.saved_wifis) ? d.saved_wifis.length : 0;
        meta.textContent = `${ssidTxt}${lanTxt ? " · " + lanTxt : ""}${savedCnt ? ` · จำไว้ ${savedCnt} Wi-Fi` : ""}`;
      }
    } catch (_) {}
  }

  async function copyWebRemoteShareUrl() {
    const inp = document.getElementById("webRemoteShareUrl");
    const val = (inp && inp.value || "").trim();
    if (!val) return;
    try {
      await navigator.clipboard.writeText(val);
      if (typeof showToast === "function") showToast("คัดลอกลิงก์ควบคุมระยะไกลแล้ว", "success");
    } catch (_) {
      if (inp) { inp.select(); document.execCommand("copy"); }
    }
  }

  (function () {
    var nativeFetch = window.fetch;
    if (typeof nativeFetch === "function" && !window.__v3FetchWrapped) {
      window.__v3FetchWrapped = true;
      window.fetch = function (input, init) {
        var reqUrl = typeof input === "string" ? input : (input && input.url ? input.url : "");
        var opts = init ? Object.assign({}, init) : {};
        var controller = null;
        var timerId = null;
        if (!opts.signal && typeof AbortController !== "undefined") {
          var isLongAudioOp =
            reqUrl.indexOf("/tts/") !== -1 ||
            reqUrl.indexOf("/audio") !== -1 ||
            reqUrl.indexOf("/upload") !== -1 ||
            reqUrl.indexOf("/regenerate") !== -1 ||
            reqUrl.indexOf("/broadcast/") !== -1 ||
            reqUrl.indexOf("/factory-reset") !== -1 ||
            reqUrl.indexOf("/test-speaker") !== -1;
          var timeoutMs = isLongAudioOp ? 60000 : 10000;
          controller = new AbortController();
          opts.signal = controller.signal;
          timerId = window.setTimeout(function () {
            controller.abort();
          }, timeoutMs);
        }
        return nativeFetch.call(this, input, opts).then(function (res) {
          if (timerId !== null) window.clearTimeout(timerId);
          if (res && res.status === 401 && reqUrl.indexOf("/api/") !== -1 && reqUrl.indexOf("/api/auth/") === -1) {
            window.location.assign("/login");
          }
          return res;
        }).catch(function (err) {
          if (timerId !== null) window.clearTimeout(timerId);
          throw err;
        });
      };
    }
  })();

  window.__v3NodesCache = [];
  window.__v3NodesRenderHash = "";
  window.__v3LastOnlineCount = -1;

  function escapeV3Html(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  async function initV3AuthSession() {
    try {
      var res = await fetch("/api/auth/me", { credentials: "same-origin", cache: "no-store" });
      if (!res.ok) return;
      var data = await res.json();
      if (data && data.authenticated) {
        var controls = document.getElementById("v3AuthControls");
        var userEl = document.getElementById("v3AuthUsername");
        var mobileBtn = document.getElementById("btnV3LogoutMobile");
        if (userEl) userEl.textContent = data.username || "admin";
        if (controls) controls.classList.add("is-visible");
        if (mobileBtn) mobileBtn.classList.add("is-visible");
      }
    } catch (e) {}
  }

  async function triggerV3Logout() {
    try {
      await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
    } catch (e) {}
    window.location.assign("/landing");
  }

  function updateV3NodesBadges(online, total) {
    var onlineNum = Number(online) || 0;
    var totalNum = Number(total) || 0;
    var settingsBadge = document.getElementById("settingsNodesOnlineBadge");
    if (settingsBadge) {
      settingsBadge.textContent = "ออนไลน์ " + onlineNum + " / " + totalNum + " โซน";
    }
    var studioBadge = document.getElementById("studioZoneSummaryBadge");
    if (studioBadge) {
      studioBadge.textContent = "ออนไลน์ " + onlineNum + " โซน";
    }
    var schedBadge = document.getElementById("scheduleZoneSummaryBadge");
    if (schedBadge) {
      schedBadge.textContent = "ออนไลน์ " + onlineNum + " โซน";
    }
    var headerBadge = document.getElementById("v3HeaderNodesBadge");
    if (headerBadge) {
      var ratioEl = document.getElementById("v3HeaderNodesRatio");
      if (ratioEl) {
        ratioEl.textContent = onlineNum + "/" + totalNum;
      } else {
        headerBadge.textContent = "บอร์ด " + onlineNum + "/" + totalNum;
      }
      headerBadge.title = "บอร์ดลูกออนไลน์ " + onlineNum + " จากทั้งหมด " + totalNum + " บอร์ด (คลิกเพื่อดูรายการ)";
      headerBadge.classList.remove("is-partial", "is-offline");
      if (totalNum > 0) {
        headerBadge.classList.add("is-visible");
        if (onlineNum === 0) {
          headerBadge.classList.add("is-offline");
        } else if (onlineNum < totalNum) {
          headerBadge.classList.add("is-partial");
        }
      } else {
        headerBadge.classList.remove("is-visible");
      }
    }
  }

  function updateV3NodesSummaryTelemetry(summary) {
    if (!summary || typeof summary !== "object") return;
    var online = Number(summary.online) || 0;
    var total = Number(summary.total) || 0;
    updateV3NodesBadges(online, total);
    if (window.__v3LastOnlineCount !== -1 && window.__v3LastOnlineCount !== online) {
      loadV3ChildNodes(false);
    }
    window.__v3LastOnlineCount = online;
  }

  window.__zoneSelectionState = {
    instant: null,
    schedule: null
  };

  function parseTargetNodesValue(raw) {
    if (!raw) return null;
    if (Array.isArray(raw)) {
      var cleaned = raw.map(function (x) { return String(x || "").trim(); }).filter(Boolean);
      return cleaned.length > 0 ? cleaned : null;
    }
    if (typeof raw === "string") {
      var trimmed = raw.trim();
      if (!trimmed || trimmed === "__all__" || trimmed === "[]") return null;
      try {
        var parsed = JSON.parse(trimmed);
        if (Array.isArray(parsed)) {
          var arr = parsed.map(function (x) { return String(x || "").trim(); }).filter(Boolean);
          return arr.length > 0 ? arr : null;
        }
      } catch (_) {}
      var parts = trimmed.split(",").map(function (x) { return x.trim(); }).filter(Boolean);
      return parts.length > 0 ? parts : null;
    }
    return null;
  }

  function renderZoneCheckboxesForScope(scope, nodes) {
    var containerId = scope === "schedule" ? "scheduleZoneCheckboxes" : "studioInstantZoneCheckboxes";
    var allId = scope === "schedule" ? "scheduleZoneAll" : "instantZoneAll";
    var container = document.getElementById(containerId);
    if (!container) return;

    var selected = window.__zoneSelectionState[scope];
    var isAll = !Array.isArray(selected) || selected.length === 0;
    var selectedSet = {};
    if (!isAll) {
      for (var k = 0; k < selected.length; k += 1) {
        selectedSet[selected[k]] = true;
      }
    }

    var html = ''
      + '<label class="v3-zone-check-item' + (isAll ? ' is-checked' : '') + '">'
      + '<input type="checkbox" id="' + allId + '" value="__all__"' + (isAll ? ' checked' : '') + ' onchange="handleZoneCheckboxChange(\'' + scope + '\', \'__all__\', this.checked)">'
      + '<span>ทุกโซน (ทั้งหมด)</span>'
      + '</label>';

    var list = Array.isArray(nodes) ? nodes : [];
    for (var i = 0; i < list.length; i += 1) {
      var n = list[i];
      var nodeId = String(n.node_id || "").trim();
      if (!nodeId) continue;
      var label = (n.name || nodeId);
      var isChecked = !isAll && !!selectedSet[nodeId];
      var dotCls = n.online ? "online" : "offline";
      html += ''
        + '<label class="v3-zone-check-item' + (isChecked ? ' is-checked' : '') + '" title="' + escapeV3Html(label + (n.online ? " (ออนไลน์)" : " (ออฟไลน์)")) + '">'
        + '<input type="checkbox" data-zone-scope="' + scope + '" value="' + escapeV3Html(nodeId) + '"' + (isChecked ? ' checked' : '') + ' onchange="handleZoneCheckboxChange(\'' + scope + '\', this.value, this.checked)">'
        + '<span class="v3-zone-dot ' + dotCls + '"></span>'
        + '<span>' + escapeV3Html(label) + '</span>'
        + '</label>';
    }
    container.innerHTML = html;
  }

  function handleZoneCheckboxChange(scope, value, checked) {
    var containerId = scope === "schedule" ? "scheduleZoneCheckboxes" : "studioInstantZoneCheckboxes";
    var allId = scope === "schedule" ? "scheduleZoneAll" : "instantZoneAll";
    var container = document.getElementById(containerId);
    if (!container) return;

    var allCb = document.getElementById(allId);
    var nodeCbs = container.querySelectorAll('input[type="checkbox"][data-zone-scope="' + scope + '"]');

    if (value === "__all__") {
      if (checked) {
        window.__zoneSelectionState[scope] = null;
        for (var i = 0; i < nodeCbs.length; i += 1) {
          nodeCbs[i].checked = false;
          if (nodeCbs[i].parentElement) nodeCbs[i].parentElement.classList.remove("is-checked");
        }
        if (allCb && allCb.parentElement) allCb.parentElement.classList.add("is-checked");
      } else {
        // Prevent unchecking "All" when no specific node is selected
        var anyChecked = false;
        for (var j = 0; j < nodeCbs.length; j += 1) {
          if (nodeCbs[j].checked) { anyChecked = true; break; }
        }
        if (!anyChecked && allCb) {
          allCb.checked = true;
          if (allCb.parentElement) allCb.parentElement.classList.add("is-checked");
          window.__zoneSelectionState[scope] = null;
        }
      }
      return;
    }

    var picked = [];
    for (var m = 0; m < nodeCbs.length; m += 1) {
      var cb = nodeCbs[m];
      if (cb.checked) {
        picked.push(cb.value);
        if (cb.parentElement) cb.parentElement.classList.add("is-checked");
      } else {
        if (cb.parentElement) cb.parentElement.classList.remove("is-checked");
      }
    }

    if (picked.length === 0) {
      window.__zoneSelectionState[scope] = null;
      if (allCb) {
        allCb.checked = true;
        if (allCb.parentElement) allCb.parentElement.classList.add("is-checked");
      }
    } else {
      window.__zoneSelectionState[scope] = picked;
      if (allCb) {
        allCb.checked = false;
        if (allCb.parentElement) allCb.parentElement.classList.remove("is-checked");
      }
    }
  }

  function syncStudioTargetNodesSelect(nodes) {
    renderZoneCheckboxesForScope("instant", nodes);
    renderZoneCheckboxesForScope("schedule", nodes);
  }

  function getSelectedStudioTargetNodes() {
    var sel = window.__zoneSelectionState.instant;
    return (Array.isArray(sel) && sel.length > 0) ? sel.slice() : null;
  }

  function getSelectedScheduleTargetNodes() {
    var sel = window.__zoneSelectionState.schedule;
    return (Array.isArray(sel) && sel.length > 0) ? sel.slice() : null;
  }

  function setSelectedScheduleTargetNodes(targetNodes) {
    window.__zoneSelectionState.schedule = parseTargetNodesValue(targetNodes);
    renderZoneCheckboxesForScope("schedule", window.__v3NodesCache || []);
  }

