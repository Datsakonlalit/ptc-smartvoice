  // --- Tab 4: Settings & Hardware Control ---

  function openRelayConfirmModal() {

    const nextDesc = appState.isRelayOn ? "ปิดไฟลำโพง" : "เปิดไฟลำโพง";

    document.getElementById("relayModalPrompt").innerText = `คุณต้องการสั่ง '${nextDesc}' เพาเวอร์แอมป์ด้วยตนเองใช่หรือไม่?`;

    document.getElementById("relayModalOverlay").classList.add("active");

  }

  function closeRelayModal() {

    document.getElementById("relayModalOverlay").classList.remove("active");

  }

  function renderSpeakerVisualState(pinNameOverride) {
    const stage = document.getElementById("speakerVisualStage");
    if (!stage) return;
    const isOn = Boolean(appState.isRelayOn);
    const hasError = Boolean(appState.isRelayError);
    const jackKnown = (typeof appState.isJackConnected === "boolean");
    const jackOk = (appState.isJackConnected === true);
    const { pinName } = getRelayPinMeta(pinNameOverride);

    stage.classList.toggle("is-error", hasError);
    stage.classList.toggle("is-on", isOn && !hasError);
    stage.classList.toggle("is-jack-ok", jackKnown && jackOk && !hasError);
    stage.classList.toggle("is-jack-missing", jackKnown && !jackOk && !hasError);

    const pinLbl = document.getElementById("speakerVisualPinLabel");
    if (pinLbl) pinLbl.textContent = `รีเลย์ ${pinName}`;

    const hwTitle = document.getElementById("hwRelayCardTitle");
    if (hwTitle) hwTitle.textContent = `รีเลย์ไฟ (${pinName})`;

    const boxRect = document.getElementById("speakerRelayBoxRect");
    const bolt = document.getElementById("speakerRelayBolt");
    if (boxRect) boxRect.setAttribute("stroke", hasError ? "#DC2626" : (isOn ? "#16A34A" : "#CBD5E1"));
    if (bolt) bolt.setAttribute("fill", hasError ? "#DC2626" : (isOn ? "#16A34A" : "#94A3B8"));

    const bodyRect = document.getElementById("speakerBodyRect");
    const conePath = document.getElementById("speakerConePath");
    const rim = document.getElementById("speakerRimEllipse");
    if (bodyRect) bodyRect.setAttribute("fill", hasError ? "#DC2626" : (isOn ? "#800020" : "#94A3B8"));
    if (conePath) conePath.setAttribute("fill", hasError ? "#EF4444" : (isOn ? "#16A34A" : "#64748B"));
    if (rim) rim.setAttribute("fill", hasError ? "#FCA5A5" : (isOn ? "#86EFAC" : "#CBD5E1"));

    const wireBadge = document.getElementById("speakerVisualWireBadge");
    const jackSub = document.getElementById("speakerVisualJackSub");
    const stateLbl = document.getElementById("speakerVisualStateLabel");
    if (wireBadge) {
      if (hasError) {
        wireBadge.textContent = "⚠ รีเลย์ไม่ตอบสนอง / สถานะไม่ตรงกัน";
      } else if (!jackKnown) {
        wireBadge.textContent = "◌ กำลังตรวจสายลำโพง...";
      } else {
        wireBadge.textContent = jackOk
          ? (isOn ? "⚡ จ่ายไฟ & เชื่อมต่อปกติ" : "● เชื่อมต่อสายลำโพงปกติ")
          : "✕ ไม่ได้เสียบสายลำโพง";
      }
    }
    if (jackSub) {
      jackSub.textContent = hasError ? "ตรวจสอบฮาร์ดแวร์" : (!jackKnown ? "รอสัญญาณตรวจวัด" : (jackOk ? "แจ็ค 3.5 มม. พร้อม" : "ตรวจสอบสาย 3.5 มม."));
    }
    if (stateLbl) stateLbl.textContent = hasError ? "ข้อผิดพลาดฮาร์ดแวร์" : (isOn ? "ลำโพงเปิดทำงาน" : "ลำโพงปิดอยู่");
  }

  function updateRelayReadbackUI(data) {
    if (!data) return;
    const rb = data.readback || data;
    const rbOk = (rb.ok !== false) && (data.match !== false) && (rb.state !== "ERROR");
    const isOn = rbOk && (data.relay_state === "ON" || data.actual === "ON" || rb.state === "ON");
    appState.isRelayOn = isOn;
    appState.isRelayError = !rbOk;
    const selPin = document.getElementById("settingRelayPin")?.value;
    const isPendingPinEdit = Boolean(selPin && lastSavedSystemSettings && selPin !== lastSavedSystemSettings.relay_pin);
    const hwPin = data.pin || rb.pin || selPin || "PA20";
    const meta = getRelayPinMeta(isPendingPinEdit ? selPin : hwPin);
    const pinName = meta.pinName;
    const physPin = isPendingPinEdit ? meta.physicalPin : (data.physical_pin || rb.physical_pin || meta.physicalPin);

    updateRelayPinLabels(pinName, physPin);
    renderSpeakerVisualState(pinName);

    const relayBadge = document.getElementById("settingsRelayBadge");
    if (relayBadge) {
      if (!rbOk) {
        relayBadge.textContent = "ฮาร์ดแวร์ผิดพลาด";
        relayBadge.style.background = "#FEE2E2";
        relayBadge.style.color = "#B91C1C";
      } else {
        relayBadge.textContent = isOn ? "เปิดไฟอยู่" : "ปิดไฟอยู่";
        relayBadge.style.background = isOn ? "#DCFCE7" : "#F1F5F9";
        relayBadge.style.color = isOn ? "#15803D" : "#64748B";
      }
    }

    const btnText = document.getElementById("btnTogglePowerText");
    if (btnText) btnText.textContent = isOn ? "ปิดไฟลำโพง" : "เปิดไฟลำโพง";

    const rbEl = document.getElementById("settingsRelayReadbackBadge");
    if (rbEl) {
      const modeStr = rb.mode || "OUT";
      const valNum = isOn ? 1 : 0;
      rbEl.classList.toggle("on", rbOk && isOn);
      rbEl.classList.toggle("err", !rbOk);
      if (!rbOk) {
        rbEl.textContent = `⚠ ยืนยันฮาร์ดแวร์ไม่สำเร็จ: ${rb.error || "สถานะขาไม่ตรงคำสั่ง"}`;
      } else {
        rbEl.textContent = isOn
          ? `ยืนยันจากฮาร์ดแวร์: ไฟติดจริง (${hwPin} ${modeStr} = ${valNum})`
          : `ยืนยันจากฮาร์ดแวร์: ไฟดับอยู่ (${hwPin} ${modeStr} = ${valNum})`;
      }
    }

    const cdEl = document.getElementById("settingsAutoOffCountdown");
    const rem = Number(data.auto_off_remaining || 0);
    if (cdEl) {
      if (isOn && rem > 0) {
        cdEl.style.display = "block";
        cdEl.textContent = `⏱ ตั้งเวลาปิดอัตโนมัติ: เหลืออีก ${rem} วินาที`;
      } else {
        cdEl.style.display = "none";
        cdEl.textContent = "";
      }
    }
  }

  function switchSettingsCategory(cat) {
    const activeCat = (cat === "system") ? "system" : "power";
    const btnPower = document.getElementById("btnSettingsCatPower");
    const btnSystem = document.getElementById("btnSettingsCatSystem");
    if (btnPower) btnPower.classList.toggle("active", activeCat === "power");
    if (btnSystem) btnSystem.classList.toggle("active", activeCat === "system");
    document.querySelectorAll("#screen-settings [data-settings-cat]").forEach(el => {
      el.classList.toggle("settings-cat-hidden", el.getAttribute("data-settings-cat") !== activeCat);
    });
  }

  async function confirmRelayToggle() {

    closeRelayModal();

    const nextState = !appState.isRelayOn;
    const autoOffSec = nextState ? parseInt(document.getElementById("settingManualAutoOffSeconds")?.value || "0", 10) : 0;

    await runWithLock("กำลังส่งคำสั่งควบคุมไฟลำโพง...", async () => {

      try {

        const res = await fetch("/api/relay/manual", {

          method: "POST",

          headers: { "Content-Type": "application/json" },

          body: JSON.stringify({ state: nextState, auto_off_seconds: autoOffSec })

        });

        if (res.ok) {

          const data = await res.json();
          updateRelayReadbackUI(data);
          if (data.success && (!data.readback || data.readback.ok !== false)) {
            showToast(nextState ? "เปิดไฟเพาเวอร์แอมป์ลำโพงเรียบร้อยแล้ว" : "ปิดไฟเพาเวอร์แอมป์ลำโพงเรียบร้อยแล้ว", "info");
          } else {
            showToast(data.error || "คำสั่งไม่สำเร็จ: ฮาร์ดแวร์ไม่ตอบสนองหรือสถานะไม่ตรงกัน", "error");
          }

        } else {

          showToast("ไม่สามารถสั่งงานไฟลำโพงได้", "error");

        }

      } catch (e) {

        showToast("ไม่สามารถสั่งงานไฟลำโพงได้", "error");

      }

    });

  }

  async function syncWorldTimeToSystem() {
    await runWithLock("กำลังซิงค์เวลามาตรฐานโลกจากอินเทอร์เน็ต (UTC+7)...", async () => {
      try {
        const ask = (body) => fetch("/api/time/sync", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body)
        });
        let res = await ask({ client_timestamp: "", source: "world" });
        let data = await res.json().catch(() => ({}));
        // Without internet, this computer or phone still knows the time
        const fromHere = !res.ok || data.applied === false;
        if (fromHere) {
          res = await ask({ client_timestamp: new Date().toISOString(), source: "client" });
          data = await res.json().catch(() => ({}));
        }
        if (res.ok && data.applied !== false) {
          if (data.server_time) {
            if (typeof syncMasterServerTime === "function") {
              syncMasterServerTime(data.server_time);
            }
            const parsed = new Date(data.server_time);
            if (!isNaN(parsed.getTime())) {
              const el = document.getElementById("settingsBoardTime");
              if (el) el.textContent = parsed.toLocaleTimeString("th-TH", { hour12: false });
            }
          }
          showToast(fromHere ? "ต่ออินเทอร์เน็ตไม่ได้ จึงตั้งเวลาจากเครื่องที่เปิดหน้านี้แทน" : "ซิงค์เวลามาตรฐานโลก (UTC+7) เรียบร้อยแล้ว", "success");
        } else {
          showToast("ไม่สามารถเชื่อมต่อเวลาโลกได้ กรุณาตรวจสอบอินเทอร์เน็ตของบอร์ด", "error");
        }
      } catch (e) {
        showToast("เกิดข้อผิดพลาดในการซิงค์เวลามาตรฐานโลก", "error");
      }
    });
  }

  async function syncBrowserTimeToSystem() {
    return syncWorldTimeToSystem();
  }

