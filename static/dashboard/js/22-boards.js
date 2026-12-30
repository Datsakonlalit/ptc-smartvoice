  function drawV3DitherBoardCanvas(canvas, isOnline, isActive, relayOn) {
    if (!canvas) return;
    var W = 106, H = 68;
    canvas.width = W;
    canvas.height = H;
    var ctx = canvas.getContext("2d");
    var img = ctx.createImageData(W, H);
    var buf = img.data;

    var bayer4 = [
       0,  8,  2, 10,
      12,  4, 14,  6,
       3, 11,  1,  9,
      15,  7, 13,  5
    ];

    var BG      = [251, 251, 249];
    var INK     = [22, 22, 21];
    var SLATE   = [96, 94, 90];
    var MAROON  = [128, 0, 32];
    var GOLD    = [234, 179, 8];
    var EMERALD = [16, 185, 129];
    var AMBER   = [217, 119, 6];
    var RED     = [220, 38, 38];

    var pcbCol = isOnline ? INK : SLATE;
    var ledCol = !isOnline ? RED : (isActive ? AMBER : EMERALD);
    var relCol = (isOnline && relayOn) ? EMERALD : SLATE;

    for (var y = 0; y < H; y++) {
      var by = (y & 3) << 2;
      for (var x = 0; x < W; x++) {
        var p = (y * W + x) << 2;
        var th = (bayer4[by + (x & 3)] + 0.5) / 16.0;
        var col = BG;

        if (x >= 11 && x <= 97 && y >= 11 && y <= 61) {
          if (0.18 > th) col = SLATE;
        }

        var inPcb = (x >= 8 && x <= 94 && y >= 8 && y <= 58);
        if (inPcb) {
          var onBorder = (x === 8 || x === 94 || y === 8 || y === 58 || x === 9 || x === 93 || y === 9 || y === 57);
          if (onBorder) {
            col = INK;
          } else {
            var shade = (isOnline ? 0.68 : 0.34) + ((x + y) / (W + H)) * 0.22;
            if (((x - y + 120) % 10 === 0) && x > 14 && x < 88) shade += 0.14;
            col = (shade > th) ? pcbCol : BG;
          }

          if (
            Math.hypot(x - 13, y - 13) < 2.2 || Math.hypot(x - 89, y - 13) < 2.2 ||
            Math.hypot(x - 13, y - 53) < 2.2 || Math.hypot(x - 89, y - 53) < 2.2
          ) {
            col = BG;
          }

          if (x >= 20 && x <= 68 && y >= 12 && y <= 19) {
            col = INK;
            if ((y === 14 || y === 17) && ((x - 22) % 4 === 0) && x <= 66) col = GOLD;
          }

          if (x >= 28 && x <= 52 && y >= 25 && y <= 47) {
            if (x === 28 || x === 52 || y === 25 || y === 47) {
              col = BG;
            } else if (x >= 32 && x <= 48 && y >= 29 && y <= 43) {
              var cSh = 0.55 + ((x - 32) / 16) * 0.35;
              col = (cSh > th) ? (isOnline ? MAROON : SLATE) : INK;
            } else {
              col = INK;
            }
          }

          if (x >= 62 && x <= 80 && y >= 27 && y <= 47) {
            if (x === 62 || x === 80 || y === 27 || y === 47) col = BG;
            else col = INK;
            if (Math.hypot(x - 71, y - 37) <= 3.3) col = relCol;
          }

          if (Math.hypot(x - 17, y - 44) <= 3.6) {
            col = (Math.hypot(x - 17, y - 44) > 2.6) ? BG : ledCol;
          }
        }

        if (x >= 91 && x <= 100 && ((y >= 15 && y <= 26) || (y >= 33 && y <= 48))) {
          col = (x === 100 || y === 15 || y === 26 || y === 33 || y === 48) ? INK : ((0.25 > th) ? SLATE : BG);
        }
        if (x >= 3 && x <= 10 && y >= 24 && y <= 36) {
          col = (x === 3 || y === 24 || y === 36) ? INK : ((0.25 > th) ? SLATE : BG);
        }

        buf[p] = col[0]; buf[p + 1] = col[1]; buf[p + 2] = col[2]; buf[p + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
  }

  window.__v3EditingNodeId = null;

  function startRenameV3ChildNode(nodeId) {
    window.__v3EditingNodeId = nodeId;
    window.__v3NodesRenderHash = "";
    renderV3ChildNodes(window.__v3NodesCache || []);
    setTimeout(function () {
      var inp = document.getElementById("v3RenameInput-" + nodeId);
      if (inp) { inp.focus(); inp.select(); }
    }, 20);
  }

  function cancelRenameV3ChildNode() {
    window.__v3EditingNodeId = null;
    window.__v3NodesRenderHash = "";
    renderV3ChildNodes(window.__v3NodesCache || []);
  }

  async function submitRenameV3ChildNode(nodeId) {
    var inp = document.getElementById("v3RenameInput-" + nodeId);
    if (!inp) return;
    var newName = (inp.value || "").trim();
    if (!newName) {
      if (typeof showToast === "function") showToast("กรุณาระบุชื่อบอร์ด", "error");
      inp.focus();
      return;
    }
    try {
      var res = await fetch("/api/nodes/" + encodeURIComponent(nodeId) + "/rename", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ name: newName })
      });
      if (res.ok) {
        window.__v3EditingNodeId = null;
        window.__v3NodesRenderHash = "";
        if (typeof showToast === "function") {
          showToast("เปลี่ยนชื่อบอร์ดเป็น \"" + newName + "\" แล้ว", "success");
        }
        await loadV3ChildNodes(false);
      } else {
        var err = {};
        try { err = await res.json(); } catch (_) {}
        if (typeof showToast === "function") {
          showToast(err.detail || "ไม่สามารถเปลี่ยนชื่อบอร์ดได้", "error");
        }
      }
    } catch (_) {
      if (typeof showToast === "function") {
        showToast("เกิดข้อผิดพลาดในการเชื่อมต่อเซิร์ฟเวอร์", "error");
      }
    }
  }

  function renderV3ChildNodes(nodes) {
    var container = document.getElementById("v3ChildNodesContainer");
    if (!container) return;
    if (!nodes || nodes.length === 0) {
      container.innerHTML =
        '<div class="v3-nodes-empty">' +
        'ยังไม่มีบอร์ดลูกเชื่อมต่อในขณะนี้ — เมื่อบอร์ดลูกเชื่อมต่อผ่านเครือข่ายจะแสดงสถานะและการควบคุมที่นี่โดยอัตโนมัติ' +
        '</div>';
      return;
    }
    var html = '';
    var hasConflict = nodes.some(function (x) { return Boolean(x.id_conflict || x.ip_conflict); });
    var verSet = {};
    var outdatedNodesCount = 0;
    for (var vi = 0; vi < nodes.length; vi += 1) {
      var fv = String(nodes[vi].fw_version || "").trim() || "__legacy__";
      verSet[fv] = true;
      if (nodes[vi].update_available === true || !String(nodes[vi].fw_version || "").trim()) {
        outdatedNodesCount += 1;
      }
    }
    var hasMixedVersions = Object.keys(verSet).length > 1;
    if (hasConflict) {
      html +=
        '<div style="margin-bottom:10px;padding:10px 14px;border-radius:10px;background:#FEF2F2;border:1px solid #FCA5A5;color:#991B1B;font-size:12.5px;line-height:1.5;">' +
        '<strong>พบบอร์ดลูกรหัสโซนหรือ IP ชนกัน!</strong> หากมีบอร์ดลูก 2 ตัวใช้รหัสโซนเดียวกัน (เช่น <span style="font-family:monospace;">esp32-zone-1</span>) ระบบจะเตะกันเองและแสดงได้เพียง 1 โซน — กรุณาเปิดแอป <strong>PTC Voice → แก้ไขบอร์ดลูก</strong> เพื่อเปลี่ยนรหัสโซนให้ไม่ซ้ำกัน' +
        '</div>';
    }
    if (hasMixedVersions || outdatedNodesCount > 0) {
      html +=
        '<div style="margin-bottom:10px;padding:9px 14px;border-radius:10px;background:#FFFBEB;border:1px solid #FDE68A;color:#92400E;font-size:12.5px;line-height:1.5;">' +
        '<strong>' + (hasMixedVersions ? 'ตรวจพบบอร์ดลูกหลายเวอร์ชันทำงานร่วมกัน' : 'พบบอร์ดลูกเวอร์ชันเก่า (' + outdatedNodesCount + ' โซน)') + ':</strong> บอร์ดรุ่นเก่าและรุ่นใหม่ยังคงรับเสียงประกาศและควบคุมร่วมกันได้ปกติ (โหมดรองรับรุ่นเก่า) โดยบอร์ดรุ่นเก่าอาจแสดงข้อมูลบางช่องเป็น “—” แนะนำอัปเดตให้เป็นเวอร์ชันเดียวกันผ่านแอป PTC Voice' +
        '</div>';
    }
    html += '<div class="v3-nodes-grid">';
    for (var i = 0; i < nodes.length; i += 1) {
      var n = nodes[i];
      var isOnline = Boolean(n.online);
      var isEnabled = n.enabled === undefined ? true : Boolean(n.enabled);
      var relayOn = isOnline && Boolean(n.relay_state);
      var rawState = String(n.state || "STANDBY").toUpperCase();
      var isEsp32 =
        String(n.app_version || "").toLowerCase().indexOf("esp32") !== -1 ||
        String(n.node_id || "").toLowerCase().indexOf("esp32") === 0 ||
        String(n.gpio_pin || "").toLowerCase().indexOf("gpio") === 0;
      var isActive = isOnline && (rawState === "PLAYING" || rawState === "BROADCASTING" || rawState === "PREWARM" || rawState === "PRE_WARMING");
      var tempText = isOnline && typeof n.cpu_temp === "number" && !isNaN(n.cpu_temp)
        ? n.cpu_temp.toFixed(1) + " °C"
        : "—";
      var diskLabel = isEsp32 ? "หน่วยความจำ" : "พื้นที่ว่าง";
      var diskText = isEsp32
        ? (isOnline && typeof n.disk_free_mb === "number" && n.disk_free_mb > 0
            ? "สตรีมสด (" + Math.round(n.disk_free_mb) + " KB)"
            : (isOnline ? "สตรีมสด (ว่าง 100%)" : "—"))
        : (isOnline && typeof n.disk_free_mb === "number" && !isNaN(n.disk_free_mb)
            ? Math.round(n.disk_free_mb) + " MB"
            : "—");
      var ipText = n.ip ? n.ip : "—";
      var activityText = !isOnline
        ? "ขาดการเชื่อมต่อ"
        : (rawState === "PLAYING" || rawState === "BROADCASTING")
        ? "กำลังออกอากาศ"
        : (rawState === "PREWARM" || rawState === "PRE_WARMING")
        ? "กำลังอุ่นเครื่อง"
        : rawState === "COOLDOWN"
        ? "หน่วงปิดไฟแอมป์"
        : "พร้อมใช้งาน";
      var relayText = !isOnline ? "—" : (relayOn ? "เปิดอยู่" : "ปิดอยู่");
      var volVal = typeof n.volume === "number" && !isNaN(n.volume)
        ? Math.max(0, Math.min(100, Math.round(n.volume)))
        : 80;
      var safeId = escapeV3Html(n.node_id);
      var safeName = escapeV3Html(n.name || n.node_id);
      var encodedId = encodeURIComponent(n.node_id).replace(/'/g, "%27");
      var isEditing = window.__v3EditingNodeId === n.node_id;
      var fwVer = n.fw_version ? String(n.fw_version).trim() : "";
      var verStatus = String(n.version_status || "").toLowerCase();
      var isOutdatedFw = verStatus === "outdated" || verStatus === "unknown" || (!verStatus && ((n.update_available === true) || !fwVer));
      var isAheadFw = verStatus === "ahead";
      var verPillText = isOutdatedFw
        ? (fwVer ? ("เวอร์ชันเก่า (v" + fwVer + ")") : "เวอร์ชันเก่า (โหมดรองรับรุ่นเก่า)")
        : (isAheadFw ? ("v" + fwVer + " (ใหม่กว่าบอร์ดแม่)") : ("v" + fwVer));
      var verPillTitle = isOutdatedFw
        ? "เฟิร์มแวร์เวอร์ชันเก่า — ใช้งานร่วมกับบอร์ดรุ่นใหม่ได้ปกติ แนะนำเปิดแอป PTC Voice เพื่ออัปเดต"
        : (isAheadFw ? "เฟิร์มแวร์บอร์ดลูกใหม่กว่าบอร์ดแม่ — แนะนำอัปเดตบอร์ดแม่ในแอป PTC Voice" : "เฟิร์มแวร์ล่าสุด");
      var verPillHtml = '<span class="v3-ver-pill ' + (isOutdatedFw ? "is-outdated" : "is-ok") + ' tabular-nums" title="' + escapeV3Html(verPillTitle) + '">' + escapeV3Html(verPillText) + '</span>';
      var conflictBadgesHtml = '';
      if (n.id_conflict) {
        var cIpHint = n.conflict_ip ? (' ชนกับ ' + n.conflict_ip) : '';
        conflictBadgesHtml += '<span class="v3-ver-pill is-outdated" title="พบบอร์ดลูก 2 ตัวใช้รหัสโซน ' + safeId + ' ซ้ำกัน' + escapeV3Html(cIpHint) + ' — เปิดแอป PTC Voice เพื่อเปลี่ยนรหัสโซน">รหัสโซนชนกัน!' + escapeV3Html(cIpHint) + '</span>';
      }
      if (n.ip_conflict) {
        var cIpNodes = Array.isArray(n.conflict_ip_nodes) && n.conflict_ip_nodes.length ? (' (' + n.conflict_ip_nodes.join(', ') + ')') : '';
        conflictBadgesHtml += '<span class="v3-ver-pill is-outdated" title="พบบอร์ดลูกใช้ IP เดียวกัน' + escapeV3Html(cIpNodes) + '">IP ซ้ำ!</span>';
      }

      var titleBlock = isEditing
        ? '<div class="v3-rename-form">' +
            '<input type="text" class="v3-rename-input" id="v3RenameInput-' + safeId + '" value="' + safeName + '" maxlength="80" placeholder="ระบุชื่อบอร์ด/โซน" onkeydown="if(event.key===\'Enter\'){event.preventDefault();submitRenameV3ChildNode(decodeURIComponent(\'' + encodedId + '\'));}else if(event.key===\'Escape\'){cancelRenameV3ChildNode();}">' +
            '<button type="button" class="v3-relay-btn is-on" style="height:30px;" onclick="submitRenameV3ChildNode(decodeURIComponent(\'' + encodedId + '\'))">บันทึก</button>' +
            '<button type="button" class="v3-relay-btn" style="height:30px;" onclick="cancelRenameV3ChildNode()">ยกเลิก</button>' +
          '</div>'
        : '<div class="v3-node-title-row">' +
            '<span class="v3-node-title">' + safeName + '</span>' +
            '<span class="v3-node-status ' + (isOnline ? "online" : "offline") + '">' + (isOnline ? ("ออนไลน์ · " + activityText) : "ออฟไลน์") + '</span>' +
            verPillHtml +
            conflictBadgesHtml +
            '<button type="button" class="v3-rename-btn" title="แก้ไขชื่อบอร์ด" onclick="startRenameV3ChildNode(decodeURIComponent(\'' + encodedId + '\'))">' +
              '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"></path><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path></svg>' +
              '<span>แก้ไขชื่อ</span>' +
            '</button>' +
          '</div>';

      html +=
        '<div class="v3-node-card ' + (isOnline ? "is-online" : "") + '">' +
          '<div class="v3-node-top">' +
            '<div class="v3-node-head">' +
              '<div class="v3-node-board-wrap">' +
                '<canvas class="v3-node-dither-canvas" data-online="' + (isOnline ? "1" : "0") + '" data-active="' + (isActive ? "1" : "0") + '" data-relay="' + (relayOn ? "1" : "0") + '" aria-hidden="true"></canvas>' +
              '</div>' +
              '<div>' +
                titleBlock +
                '<div class="v3-node-id">รหัสโซน: ' + safeId + ' · IP: ' + escapeV3Html(ipText) + '</div>' +
              '</div>' +
            '</div>' +
            '<div class="v3-node-meta-grid">' +
              '<div class="v3-node-meta-pill"><span>ไฟแอมป์</span><span style="' + (relayOn ? "color:#059669;" : "") + '">' + escapeV3Html(relayText) + '</span></div>' +
              '<div class="v3-node-meta-pill"><span>ระดับเสียง</span><span class="tabular-nums">' + volVal + '%</span></div>' +
              '<div class="v3-node-meta-pill"><span>อุณหภูมิบอร์ด</span><span class="tabular-nums">' + escapeV3Html(tempText) + '</span></div>' +
              '<div class="v3-node-meta-pill"><span>' + escapeV3Html(diskLabel) + '</span><span class="tabular-nums">' + escapeV3Html(diskText) + '</span></div>' +
            '</div>' +
          '</div>' +
          '<div class="v3-node-controls">' +
            '<div class="v3-node-vol-box">' +
              '<span style="font-size:12px; font-weight:600; color:#475569; white-space:nowrap;">เสียงบอร์ด</span>' +
              '<button type="button" class="v3-relay-btn" style="padding:0 9px; height:28px;" ' + (isOnline ? "" : "disabled") + ' onclick="controlV3ChildNodeVolume(decodeURIComponent(\'' + encodedId + '\'), ' + Math.max(0, volVal - 10) + ')">−</button>' +
              '<input type="range" min="0" max="100" step="5" value="' + volVal + '" ' + (isOnline ? "" : "disabled") + ' oninput="this.nextElementSibling.textContent=this.value+\'%\'" onchange="controlV3ChildNodeVolume(decodeURIComponent(\'' + encodedId + '\'), Number(this.value))">' +
              '<span class="tabular-nums" style="font-size:12px; font-weight:700; min-width:36px; text-align:right; color:#0F172A;">' + volVal + '%</span>' +
              '<button type="button" class="v3-relay-btn" style="padding:0 9px; height:28px;" ' + (isOnline ? "" : "disabled") + ' onclick="controlV3ChildNodeVolume(decodeURIComponent(\'' + encodedId + '\'), ' + Math.min(100, volVal + 10) + ')">+</button>' +
            '</div>' +
            '<div class="v3-node-actions-right">' +
              '<div class="v3-node-toggle-group">' +
                '<label class="preset-switch-wrap">' +
                  '<input type="checkbox" ' + (isEnabled ? "checked" : "") + ' onchange="toggleV3ChildNode(decodeURIComponent(\'' + encodedId + '\'), this.checked)">' +
                  '<span class="preset-switch-slider"></span>' +
                '</label>' +
                '<span>' + (isEnabled ? "เปิดรับประกาศ" : "ปิดรับประกาศ") + '</span>' +
              '</div>' +
              '<div class="v3-node-relay-btns">' +
                '<button type="button" class="v3-relay-btn ' + (relayOn ? "is-on" : "") + '" ' + (isOnline ? "" : "disabled") + ' onclick="controlV3ChildNodeRelay(decodeURIComponent(\'' + encodedId + '\'), 1)">เปิดไฟแอมป์</button>' +
                '<button type="button" class="v3-relay-btn" ' + (isOnline ? "" : "disabled") + ' onclick="controlV3ChildNodeRelay(decodeURIComponent(\'' + encodedId + '\'), 0)">ปิดไฟแอมป์</button>' +
                (isOnline ? (n.actions || []).map(function (a) {
                  return '<button type="button" class="v3-relay-btn" onclick="runBoardAction(decodeURIComponent(\'' + encodedId + '\'), \'' + a + '\')">' + (a === "reboot" ? "รีบูต" : "ทดสอบรีเลย์") + '</button>';
                }).join('') : '') +
                (!isOnline ? '<button type="button" class="v3-relay-btn is-danger" onclick="deleteV3ChildNode(decodeURIComponent(\'' + encodedId + '\'))">ลบบอร์ด</button>' : '') +
              '</div>' +
            '</div>' +
          '</div>' +
        '</div>';
    }
    html += '</div>';
    container.innerHTML = html;
    container.querySelectorAll(".v3-node-dither-canvas").forEach(function (cv) {
      drawV3DitherBoardCanvas(
        cv,
        cv.getAttribute("data-online") === "1",
        cv.getAttribute("data-active") === "1",
        cv.getAttribute("data-relay") === "1"
      );
    });
  }

  async function loadV3ChildNodes(showFeedback) {
    try {
      var res = await fetch("/api/nodes", { credentials: "same-origin", cache: "no-store" });
      if (!res.ok) return;
      var data = await res.json();
      var rawNodes = Array.isArray(data.nodes) ? data.nodes : [];
      var nodes = rawNodes.filter(function (x) {
        return String(x.ip || "").trim().toLowerCase() !== "testclient";
      });
      window.__v3NodesCache = nodes;
      var onlineCount = nodes.filter(function (x) { return x.online; }).length;
      var totalCount = nodes.length;
      window.__v3LastOnlineCount = onlineCount;
      updateV3NodesBadges(onlineCount, totalCount);
      var snapshotHash = JSON.stringify(nodes.map(function (x) {
        return [x.node_id, x.name, x.ip, Boolean(x.online), String(x.state || ""), Number(x.relay_state || 0), Number(x.volume || 80), x.enabled === undefined ? 1 : Number(x.enabled), Boolean(x.id_conflict), String(x.conflict_ip || ""), Boolean(x.ip_conflict), String(x.fw_version || ""), String(x.version_status || ""), Boolean(x.update_available), x.actions];
      }));
      if (!window.__v3EditingNodeId && snapshotHash !== window.__v3NodesRenderHash) {
        window.__v3NodesRenderHash = snapshotHash;
        renderV3ChildNodes(nodes);
        syncStudioTargetNodesSelect(nodes);
      }
      if (showFeedback && typeof showToast === "function") {
        showToast("อัปเดตสถานะโซนบอร์ดลูกแล้ว (" + onlineCount + "/" + totalCount + " ออนไลน์)", "success");
      }
    } catch (e) {
      if (showFeedback && typeof showToast === "function") {
        showToast("ไม่สามารถโหลดข้อมูลบอร์ดลูกได้", "error");
      }
    }
  }

  async function toggleV3ChildNode(nodeId, enabled) {
    try {
      var res = await fetch("/api/nodes/" + encodeURIComponent(nodeId) + "/toggle", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ enabled: Boolean(enabled) })
      });
      if (res.ok) {
        if (typeof showToast === "function") {
          showToast((enabled ? "เปิด" : "ปิด") + "รับประกาศโซน " + nodeId + " แล้ว", "success");
        }
        await loadV3ChildNodes(false);
      } else {
        if (typeof showToast === "function") {
          showToast("ไม่สามารถเปลี่ยนสถานะโซน " + nodeId + " ได้", "error");
        }
        await loadV3ChildNodes(false);
      }
    } catch (e) {
      if (typeof showToast === "function") {
        showToast("เกิดข้อผิดพลาดในการเชื่อมต่อโซน " + nodeId, "error");
      }
      await loadV3ChildNodes(false);
    }
  }

  async function controlV3ChildNodeRelay(nodeId, state) {
    try {
      var res = await fetch("/api/nodes/" + encodeURIComponent(nodeId) + "/relay", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ state: state ? 1 : 0 })
      });
      if (res.ok) {
        if (typeof showToast === "function") {
          showToast("ส่งคำสั่ง" + (state ? "เปิด" : "ปิด") + "รีเลย์โซน " + nodeId + " แล้ว", "success");
        }
        setTimeout(function () { loadV3ChildNodes(false); }, 400);
      } else {
        if (typeof showToast === "function") {
          showToast("ไม่สามารถสั่งรีเลย์โซน " + nodeId + " ได้", "error");
        }
      }
    } catch (e) {
      if (typeof showToast === "function") {
        showToast("เกิดข้อผิดพลาดในการสั่งรีเลย์โซน " + nodeId, "error");
      }
    }
  }

  async function controlV3ChildNodeVolume(nodeId, volume) {
    var vol = Math.max(0, Math.min(100, Math.round(Number(volume) || 0)));
    try {
      var res = await fetch("/api/nodes/" + encodeURIComponent(nodeId) + "/volume", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ volume: vol })
      });
      if (res.ok) {
        if (typeof showToast === "function") {
          showToast("ปรับเสียงบอร์ด " + nodeId + " เป็น " + vol + "% แล้ว", "success");
        }
        setTimeout(function () { loadV3ChildNodes(false); }, 400);
      } else if (typeof showToast === "function") {
        showToast("ไม่สามารถปรับเสียงบอร์ด " + nodeId + " ได้", "error");
      }
    } catch (e) {
      if (typeof showToast === "function") {
        showToast("เกิดข้อผิดพลาดในการปรับเสียงบอร์ด " + nodeId, "error");
      }
    }
  }

  async function deleteV3ChildNode(nodeId) {
    var ok = await showPtcConfirmModal(
      "ยืนยันการลบบอร์ดลูก",
      "คุณต้องการลบบอร์ด '" + nodeId + "' ออกจากรายการใช่หรือไม่?",
      "ลบบอร์ด"
    );
    if (!ok) return;
    try {
      var res = await fetch("/api/nodes/" + encodeURIComponent(nodeId), {
        method: "DELETE",
        credentials: "same-origin"
      });
      if (res.ok) {
        if (typeof showToast === "function") {
          showToast("ลบบอร์ด " + nodeId + " ออกจากรายการแล้ว", "success");
        }
        await loadV3ChildNodes(false);
      } else if (typeof showToast === "function") {
        showToast("ไม่สามารถลบบอร์ด " + nodeId + " ได้", "error");
      }
    } catch (e) {
      if (typeof showToast === "function") showToast("เชื่อมต่อเซิร์ฟเวอร์ไม่สำเร็จ", "error");
    }
  }

