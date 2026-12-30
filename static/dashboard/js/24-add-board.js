  // --- เพิ่มบอร์ดใหม่ (ESP32 / Pi) ผ่าน /api/devices ---
  let addBoardTimer = null;

  function openAddBoard() {
    document.getElementById("addBoardForm").hidden = false;
    document.getElementById("addBoardForm").style.display = "grid";
    document.getElementById("addBoardResult").hidden = true;
    document.getElementById("addBoardError").hidden = true;
    document.getElementById("addBoardName").value = "";
    document.getElementById("addBoardOverlay").classList.add("active");
    document.getElementById("addBoardName").focus();
  }

  function closeAddBoard() {
    clearTimeout(addBoardTimer);
    addBoardTimer = null;
    document.getElementById("addBoardOverlay").classList.remove("active");
    document.getElementById("btnAddBoard").focus();
    loadV3ChildNodes(false);
  }

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && document.getElementById("addBoardOverlay").classList.contains("active")) closeAddBoard();
  });

  async function createBoardPairing(event) {
    event.preventDefault();
    const submit = document.getElementById("addBoardSubmit");
    const errorBox = document.getElementById("addBoardError");
    errorBox.hidden = true;
    submit.disabled = true;
    try {
      const res = await fetch("/api/devices/pairings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({
          kind: document.querySelector('input[name="addBoardKind"]:checked').value,
          name: document.getElementById("addBoardName").value.trim()
        })
      });
      const data = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(extractErrorMessage(data, "สร้างรหัสจับคู่ไม่สำเร็จ"));
      showBoardPairing(data);
    } catch (err) {
      errorBox.textContent = err.message || "เชื่อมต่อเครื่องแม่ไม่ได้";
      errorBox.hidden = false;
    } finally {
      submit.disabled = false;
    }
  }

  function showBoardPairing(data) {
    document.getElementById("addBoardForm").hidden = true;
    document.getElementById("addBoardResult").hidden = false;
    document.getElementById("addBoardCode").textContent = data.code.slice(0, 4) + "-" + data.code.slice(4);

    const steps = document.getElementById("addBoardSteps");
    steps.replaceChildren();
    const addStep = function (text, copyRows) {
      const li = document.createElement("li");
      li.append(text);
      (copyRows || []).forEach(function (row) {
        if (!row.value) return;
        const label = document.createElement("div");
        label.className = "form-label";
        label.style.marginTop = "6px";
        label.textContent = row.label;
        const wrap = document.createElement("div");
        wrap.className = "add-board-copy";
        const input = document.createElement("input");
        input.className = "form-input";
        input.readOnly = true;
        input.value = row.value;
        input.setAttribute("aria-label", row.label);
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "preset-u-btn";
        btn.textContent = "คัดลอก";
        btn.addEventListener("click", function () { copyBoardText(input); });
        wrap.append(input, btn);
        li.append(label, wrap);
      });
      steps.append(li);
    };
    const values = data.kind === "pi" ? data.install_commands : data.master_urls;
    const rows = [
      { label: "บอร์ดอยู่วง Wi-Fi/LAN เดียวกับเครื่องแม่", value: values.lan },
      { label: "บอร์ดอยู่คนละที่ (ผ่านอินเทอร์เน็ต)", value: values.remote }
    ];
    if (data.kind === "pi") {
      addStep("ต่อ Pi เข้าอินเทอร์เน็ต แล้วเปิดหน้าจอคำสั่ง (Terminal หรือ SSH) ของ Pi");
      addStep("วางคำสั่งนี้แล้วกด Enter เลือกบรรทัดที่ตรงกับที่ตั้งของบอร์ด", rows);
    } else {
      addStep("เสียบไฟบอร์ด ESP32 ที่ลงโปรแกรม PTC SmartVoice แล้ว");
      addStep("ใช้มือถือต่อ Wi-Fi ชื่อ PTC-Speaker-xxxx รหัสผ่านคือ PTC-xxxx (4 ตัวท้ายเหมือนชื่อ Wi-Fi)");
      addStep("เปิด http://192.168.4.1:8081 แล้วกรอก Wi-Fi ที่บอร์ดจะใช้ รหัสจับคู่ด้านบน และที่อยู่เครื่องแม่", rows);
    }
    if (!values.lan && !values.remote) addStep("ยังไม่พบที่อยู่ของเครื่องแม่ กรุณาต่อเครื่องแม่เข้าเครือข่ายก่อน แล้วสร้างรหัสใหม่");
    pollBoardPairing(data.code);
  }

  async function copyBoardText(input) {
    try {
      await navigator.clipboard.writeText(input.value);
    } catch (_) {
      // clipboard API needs HTTPS; on the plain LAN address use the older method
      input.select();
      if (!document.execCommand("copy")) return showToast("คัดลอกไม่ได้ กรุณาเลือกข้อความแล้วกด Ctrl+C", "error");
    }
    showToast("คัดลอกแล้ว", "success");
  }

  async function pollBoardPairing(code) {
    const box = document.getElementById("addBoardStatus");
    const show = function (state, text) { box.dataset.state = state; box.textContent = text; };
    let done = false;
    try {
      const res = await fetch("/api/devices/pairings/" + encodeURIComponent(code), { credentials: "same-origin", cache: "no-store" });
      if (res.status === 404) {
        done = true;
        show("error", "รหัสหมดอายุแล้ว กรุณาปิดหน้านี้แล้วสร้างรหัสใหม่");
      } else if (res.ok) {
        const data = await res.json();
        if (data.state === "online") {
          done = true;
          show("online", "บอร์ด " + data.name + " ออนไลน์แล้ว พร้อมรับประกาศ");
        } else if (data.state === "claimed") {
          show("claimed", "บอร์ดรับรหัสแล้ว กำลังเชื่อมต่อ...");
        } else {
          show("waiting", "กำลังรอบอร์ด... รหัสใช้ได้อีก " + Math.ceil(data.expires_in / 60) + " นาที");
        }
      } else {
        show("error", "ตรวจสถานะไม่ได้ กรุณาเข้าสู่ระบบใหม่");
      }
    } catch (_) {
      show("error", "ติดต่อเครื่องแม่ไม่ได้ กำลังลองใหม่...");
    }
    const open = document.getElementById("addBoardOverlay").classList.contains("active");
    if (!done && open) addBoardTimer = setTimeout(function () { pollBoardPairing(code); }, 3000);
  }

  // --- คำสั่งระยะไกลรายบอร์ด: ทดสอบรีเลย์ / รีบูต ---
  async function runBoardAction(nodeId, action) {
    const reboot = action === "reboot";
    if (reboot && !(await showPtcConfirmModal("ยืนยันการรีบูตบอร์ด", "บอร์ด '" + nodeId + "' จะหยุดทำงานชั่วครู่ แล้วเชื่อมต่อใหม่เอง", "รีบูต"))) return;
    try {
      const res = await fetch("/api/nodes/" + encodeURIComponent(nodeId) + "/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ action: action })
      });
      const data = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(extractErrorMessage(data, "ส่งคำสั่งไม่สำเร็จ"));
      showToast(reboot ? "ส่งคำสั่งรีบูตแล้ว" : "ส่งคำสั่งทดสอบรีเลย์แล้ว", "success");
    } catch (err) {
      showToast(err.message || "เชื่อมต่อเครื่องแม่ไม่ได้", "error");
    }
  }
