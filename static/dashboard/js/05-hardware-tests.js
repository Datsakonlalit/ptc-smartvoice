  // --- Hardware Diagnostics & Audio File Controls ---

  function updateHardwareStatusBadges(hw) {
    if (!hw) return;
    const elRelay = document.getElementById("hwStatusRelayPA6");
    const elAmp = document.getElementById("hwStatusAmpPA7");
    const elAlsa = document.getElementById("hwStatusAlsaCard");
    const elJack = document.getElementById("hwStatusJackSense");
    const elOverall = document.getElementById("hwOverallBadge");

    const relayData = hw.relay || hw.relay_pa6;
    if (elRelay && relayData) {
      const match = relayData.match;
      const state = relayData.actual || relayData.actual_state;
      elRelay.innerHTML = `<span style="display:inline-block; width:7px; height:7px; border-radius:50%; background:${match ? (state === 'ON' ? '#059669' : '#64748B') : '#DC2626'};"></span> ${state === 'ON' ? 'เปิด' : 'ปกติ (ปิด)'}${match ? '' : ' [ไม่ตรงกัน!]'}`;
      elRelay.style.color = match ? (state === 'ON' ? '#059669' : '#1E293B') : '#DC2626';
    }

    const ampData = hw.amp_power || hw.amp_power_pa7;
    if (elAmp && ampData) {
      const src = ampData.source;
      const state = ampData.actual_state || (ampData.detected ? 'ON' : 'OFF');
      const label = (src === "sensor_pa7" || src === "PA7_sensor") ? `เซนเซอร์ (${state === 'ON' ? 'เปิด' : 'ปิด'})` : `อ้างอิงรีเลย์ (${state === 'ON' ? 'เปิด' : 'ปิด'})`;
      elAmp.innerHTML = `<span style="display:inline-block; width:7px; height:7px; border-radius:50%; background:${state === 'ON' ? '#059669' : '#64748B'};"></span> ${label}`;
    }

    const alsaData = hw.soundcard || hw.soundcard_alsa;
    if (elAlsa && alsaData) {
      const ok = (alsaData.ready !== undefined) ? alsaData.ready : alsaData.card0_present;
      elAlsa.innerHTML = `<span style="display:inline-block; width:7px; height:7px; border-radius:50%; background:${ok ? '#059669' : '#DC2626'};"></span> ${ok ? 'การ์ดเสียง 0 พร้อม' : 'ไม่พบการ์ดเสียง'}`;
      elAlsa.style.color = ok ? '#059669' : '#DC2626';
    }

    if (elJack && hw.speaker_jack) {
      const conn = hw.speaker_jack.connected;
      appState.isJackConnected = Boolean(conn);
      elJack.innerHTML = `<span style="display:inline-block; width:7px; height:7px; border-radius:50%; background:${conn ? '#059669' : '#D97706'};"></span> ${conn ? 'เสียบสายแล้ว' : 'ไม่ได้เสียบสาย'}`;
      elJack.style.color = conn ? '#059669' : '#D97706';
    }
    if (typeof renderSpeakerVisualState === "function") {
      renderSpeakerVisualState();
    }
  }

  async function testHardwareRelay() {
    const btn = document.getElementById("btnTestRelay");
    if (!btn) return;
    const { pinName } = getRelayPinMeta();
    btn.disabled = true;
    btn.innerHTML = `<svg class="icon icon-sm spin" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" stroke-width="4" stroke="currentColor" fill="none"/></svg> กำลังทดสอบ...`;
    try {
      const res = await fetch("/api/hardware/test-relay", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ duration: 3.0 })
      });
      const data = await res.json();
      const testedPin = data.pin || pinName;
      if (res.ok && data.success) {
        showToast(`ทดสอบรีเลย์ ${testedPin} สำเร็จ: เปิด 3 วินาทีแล้วคืนสถานะเรียบร้อย`, "success");
      } else {
        showToast(extractErrorMessage(data, `ทดสอบรีเลย์ ${testedPin} ล้มเหลว`), "error");
      }
    } catch (e) {
      showToast("เกิดข้อผิดพลาดในการสั่งทดสอบรีเลย์", "error");
    } finally {
      btn.disabled = false;
      const curPin = getRelayPinMeta().pinName;
      btn.innerHTML = `<svg class="icon icon-sm" viewBox="0 0 24 24"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"></polygon></svg><span>ทดสอบรีเลย์ ${curPin} (3 วิ)</span>`;
    }
  }

  async function testHardwareSpeaker() {
    const btn = document.getElementById("btnTestSpeaker");
    if (!btn) return;
    btn.disabled = true;
    btn.innerHTML = `<svg class="icon icon-sm spin" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" stroke-width="4" stroke="currentColor" fill="none"/></svg> กำลังส่งสัญญาณเสียง...`;
    try {
      const res = await fetch("/api/hardware/test-speaker", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ duration: 1.5, frequency: 880.0 })
      });
      const data = await res.json();
      if (res.ok && data.success) {
        showToast(data.message || "ส่งสัญญาณทดสอบเสียง 880Hz ออกลำโพงสำเร็จ", "success");
      } else {
        showToast(extractErrorMessage(data, data.message || "ทดสอบเสียงลำโพงล้มเหลว"), "error");
      }
    } catch (e) {
      showToast("เกิดข้อผิดพลาดในการทดสอบเสียงลำโพง", "error");
    } finally {
      btn.disabled = false;
      btn.innerHTML = `<svg class="icon icon-sm" viewBox="0 0 24 24"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path></svg><span>ทดสอบเสียงลำโพง (880Hz)</span>`;
    }
  }

  async function runHardwareSelfCheck() {
    const btn = document.getElementById("btnSelfCheck");
    const resultBox = document.getElementById("hwTestResultBox");
    if (!btn) return;
    btn.disabled = true;
    btn.innerHTML = `<svg class="icon icon-sm spin" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" stroke-width="4" stroke="currentColor" fill="none"/></svg> กำลังตรวจ...`;
    try {
      const res = await fetch("/api/hardware/self-check");
      const data = await res.json();
      if (res.ok && resultBox) {
        resultBox.style.display = "block";
        const pts = data.checks || data.points || {};
        const overall = data.status || data.overall_status || "ERROR";
        const { pinName } = getRelayPinMeta();
        const relayCheck = pts.gpio_relay || pts.gpio_pa6;
        const relayLabel = relayCheck?.name || `รีเลย์ (${pinName})`;
        resultBox.innerHTML = `
          <div style="font-weight:600; margin-bottom:6px; color:${overall === 'OK' ? '#059669' : '#D97706'};">
            ผลตรวจความพร้อม 5 จุด: ${overall === 'OK' ? 'ผ่านทุกจุด (ปกติ)' : 'ต้องตรวจสอบ'} (ตรวจเมื่อ ${new Date().toLocaleTimeString('th-TH')})
          </div>
          <ul style="margin:0; padding-left:18px; line-height:1.7; color:#475569;">
            <li>${escapeHtml(relayLabel)}: <b style="color:${relayCheck?.status === 'OK' ? '#059669' : '#DC2626'};">${relayCheck?.status === 'OK' ? 'ปกติ' : 'ผิดปกติ'}</b>${relayCheck?.detail ? ` — <span style="font-size:11.5px; color:#64748B;">${escapeHtml(relayCheck.detail)}</span>` : ''}</li>
            <li>การ์ดเสียงของระบบ: <b style="color:${pts.alsa_card?.status === 'OK' ? '#059669' : '#DC2626'};">${pts.alsa_card?.status === 'OK' ? 'ปกติ' : 'ผิดปกติ'}</b>${pts.alsa_card?.detail ? ` — <span style="font-size:11.5px; color:#64748B;">${escapeHtml(pts.alsa_card.detail)}</span>` : ''}</li>
            <li>สายแจ็คลำโพง: <b style="color:${pts.speaker_jack?.status === 'OK' ? '#059669' : '#D97706'};">${pts.speaker_jack?.status === 'OK' ? 'ปกติ' : 'ไม่ได้เสียบ'}</b>${pts.speaker_jack?.detail ? ` — <span style="font-size:11.5px; color:#64748B;">${escapeHtml(pts.speaker_jack.detail)}</span>` : ''}</li>
            <li>ตัวแปลงสัญญาณเสียง: <b style="color:${pts.ffmpeg?.status === 'OK' ? '#059669' : '#DC2626'};">${pts.ffmpeg?.status === 'OK' ? 'พร้อมใช้งาน' : 'ไม่พบ'}</b></li>
            <li>พื้นที่บันทึกข้อมูล: <b style="color:${pts.disk_space?.status === 'OK' ? '#059669' : '#D97706'};">${pts.disk_space?.status === 'OK' ? 'เพียงพอ' : 'ใกล้เต็ม'}</b>${pts.disk_space?.detail ? ` — <span style="font-size:11.5px; color:#64748B;">${escapeHtml(pts.disk_space.detail)}</span>` : ''}</li>
          </ul>
        `;
        showToast("ตรวจความพร้อม 5 จุดเรียบร้อย", overall === "OK" ? "success" : "warning");
      }
    } catch (e) {
      showToast("เกิดข้อผิดพลาดในการตรวจสอบตัวเอง", "error");
    } finally {
      btn.disabled = false;
      btn.innerHTML = `<svg class="icon icon-sm" viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg><span>ตรวจสอบความพร้อม 5 จุด</span>`;
    }
  }

  async function uploadCustomAudioPreset() {
    const fileInput = document.getElementById("presetAudioFileInput");
    const titleInput = document.getElementById("presetAudioTitleInput");
    const btn = document.getElementById("btnUploadAudioPreset");
    if (!fileInput || !fileInput.files.length) {
      showToast("กรุณาเลือกไฟล์เสียงที่ต้องการอัปโหลด (.wav, .mp3)", "warning");
      return;
    }
    const file = fileInput.files[0];
    const title = (titleInput && titleInput.value.trim()) ? titleInput.value.trim() : file.name.replace(/\.[^/.]+$/, "");

    const formData = new FormData();
    formData.append("file", file);
    formData.append("title", title);

    await runWithLock("กำลังอัปโหลดและแปลงไฟล์เสียงเป็นมาตรฐาน PA กรุณารอสักครู่...", async () => {
      try {
        const res = await fetch("/api/presets/upload", {
          method: "POST",
          body: formData,
        });
        const data = await res.json();
        if (res.ok) {
          showToast(`อัปโหลดไฟล์เสียง '${title}' สำเร็จ`, "success");
          fileInput.value = "";
          if (titleInput) titleInput.value = "";
          if (typeof loadPresetsList === "function") await loadPresetsList();
        } else {
          showToast(extractErrorMessage(data, "อัปโหลดไฟล์เสียงล้มเหลว"), "error");
        }
      } catch (e) {
        showToast("เกิดข้อผิดพลาดในการเชื่อมต่ออัปโหลดไฟล์เสียง", "error");
      }
    });
  }

