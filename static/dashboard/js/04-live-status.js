  // --- Real-time WebSocket & Telemetry Feed ---

  function initRealtimeFeed() {
    if (appState.wsReconnectTimer) {
      clearTimeout(appState.wsReconnectTimer);
      appState.wsReconnectTimer = null;
    }
    if (appState.ws) {
      var prevWs = appState.ws;
      appState.ws = null;
      prevWs.onopen = null;
      prevWs.onmessage = null;
      prevWs.onclose = null;
      prevWs.onerror = null;
      try {
        if (prevWs.readyState === WebSocket.OPEN || prevWs.readyState === WebSocket.CONNECTING) {
          prevWs.close();
        }
      } catch (e) {}
    }

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${protocol}//${window.location.host}/ws/status`;

    try {
      const ws = new WebSocket(wsUrl);
      appState.ws = ws;

      ws.onopen = () => {
        if (appState.ws !== ws) return;
        appState.wsCloseCount = 0;
        if (appState.pollFallbackTimer) {
          clearInterval(appState.pollFallbackTimer);
          appState.pollFallbackTimer = null;
        }
      };

      ws.onmessage = (event) => {
        if (appState.ws !== ws) return;
        appState.wsCloseCount = 0;
        try {
          const data = JSON.parse(event.data);
          if (data && data.type === "preset_audio_status") {
            if (typeof updatePresetAudioStatusDom === "function") {
              updatePresetAudioStatusDom(data);
            }
            return;
          }
          updateTelemetryUI(data);
        } catch (e) {}
      };

      ws.onclose = () => {
        if (appState.ws !== ws) return;
        appState.ws = null;
        appState.wsCloseCount = (appState.wsCloseCount || 0) + 1;
        if (appState.wsCloseCount >= 2 && !appState.pollFallbackTimer) {
          pollStatusFallback();
          appState.pollFallbackTimer = setInterval(pollStatusFallback, 3000);
        }
        if (appState.wsReconnectTimer) {
          clearTimeout(appState.wsReconnectTimer);
        }
        const backoffMs = appState.wsCloseCount >= 3 ? 10000 : 2000;
        appState.wsReconnectTimer = setTimeout(initRealtimeFeed, backoffMs);
      };

      ws.onerror = () => {
        if (appState.ws !== ws) return;
        try {
          ws.close();
        } catch (e) {}
      };
    } catch (e) {
      if (!appState.pollFallbackTimer) {
        appState.pollFallbackTimer = setInterval(pollStatusFallback, 1500);
      }
    }
  }

  async function pollStatusFallback() {

    try {

      const res = await fetch("/api/status");

      if (res.ok) {

        const data = await res.json();

        updateTelemetryUI(data);

      }

    } catch (e) {}

  }

  function updateTelemetryUI(data) {
    if (!data) return;
    appState.systemStatus = data;
    if (data.nodes_summary && typeof updateV3NodesSummaryTelemetry === "function") {
      updateV3NodesSummaryTelemetry(data.nodes_summary);
    }
    const sDate = getMasterClockDate();

    // 1. Digital Clock Synchronization (Master Clock offset)
    if (data.server_time) {
      syncMasterServerTime(data.server_time);
    }

    // 2. Hardware Telemetry Badges (PA6, PA7, ALSA, Jack)
    if (data.hardware) {
      updateHardwareStatusBadges(data.hardware);
    }

    // 3. State Machine Status Badge (Targeted DOM update)
    const rawState = data.state || (data.telemetry && data.telemetry.current_state) || "STANDBY";
    // The voice of an instant announcement is being made: nothing sounds yet, but it is on its way
    const preparing = rawState === "STANDBY" ? (data.preparing || (data.telemetry && data.telemetry.preparing) || null) : null;
    const thaiState = preparing ? "กำลังสร้างเสียง" : (THAI_STATUS_MAP[rawState] || rawState);
    const badge = document.getElementById("systemStateBadge");
    if (badge) badge.className = `state-badge state-${rawState}`;
    const badgeMob = document.getElementById("systemStateBadgeMobile");
    if (badgeMob) badgeMob.className = `state-badge state-${rawState}`;
    const stateText = document.getElementById("systemStateText");
    if (stateText) stateText.innerText = thaiState;
    const stateTextMob = document.getElementById("systemStateTextMobile");
    if (stateTextMob) stateTextMob.innerText = thaiState;
    const sideHealth = document.getElementById("sidebarHealthText");
    if (sideHealth) sideHealth.innerText = thaiState;

    // 4. Relay PA6 State
    const isRelayActive = data.relay_state === "ON";
    appState.isRelayOn = isRelayActive;
    const relayDesc = isRelayActive ? "เปิดไฟแล้ว" : "ปิดไฟอยู่";
    const sideRelay = document.getElementById("sidebarRelayText");
    if (sideRelay) {
      sideRelay.innerText = relayDesc;
      sideRelay.style.color = isRelayActive ? "var(--accent-amber)" : "var(--text-muted)";
    }
    const btnToggle = document.getElementById("btnTogglePowerText");
    if (btnToggle) {
      btnToggle.innerText = isRelayActive ? "ปิดไฟลำโพง" : "เปิดไฟลำโพง";
    }
    const settingsRelayBadge = document.getElementById("settingsRelayBadge");
    if (settingsRelayBadge) {
      settingsRelayBadge.innerText = isRelayActive ? "เปิดไฟอยู่" : "ปิดไฟอยู่";
      settingsRelayBadge.style.background = isRelayActive ? "#DCFCE7" : "#F1F5F9";
      settingsRelayBadge.style.color = isRelayActive ? "#15803D" : "#64748B";
    }
    if (typeof updateRelayReadbackUI === "function") {
      const hwRelay = (data.hardware && data.hardware.relay) ? data.hardware.relay : {};
      updateRelayReadbackUI({ relay_state: data.relay_state, ...hwRelay });
    }

    // 5. Targeted Upcoming / Active Broadcast Alert (#upcomingBroadcastAlert)
    const upcomingEl = document.getElementById("upcomingBroadcastAlert");
    if (upcomingEl) {
      if (preparing) {
        upcomingEl.innerText = `กำลังสร้างเสียง: ${preparing.text}`;
        upcomingEl.style.display = "inline-flex";
      } else if (rawState === "BROADCASTING" || rawState === "WARMING_UP") {
        const curTitle = data.telemetry?.current_job?.title || "กำลังออกอากาศ";
        upcomingEl.innerText = `📢 ${curTitle}`;
        upcomingEl.style.display = "inline-flex";
      } else if (data.telemetry?.next_job && data.telemetry.next_job.title) {
        const nextTimeRaw = data.telemetry.next_job.scheduled_time || data.telemetry.next_job.time || "";
        let nextTimeThai = nextTimeRaw;
        if (nextTimeRaw && nextTimeRaw.includes("T") && nextTimeRaw.length >= 16) {
          const dPart = nextTimeRaw.slice(0, 10);
          const tPart = nextTimeRaw.slice(11, 16);
          const beObj = typeof formatThaiDateBE === "function" ? formatThaiDateBE(dPart) : { text: dPart };
          nextTimeThai = `${beObj.text || dPart} ${tPart} น.`;
        } else if (nextTimeRaw && /^\d{2}:\d{2}/.test(nextTimeRaw)) {
          nextTimeThai = `${nextTimeRaw.slice(0, 5)} น.`;
        }
        upcomingEl.innerText = `⏳ ถัดไป: ${data.telemetry.next_job.title} ${nextTimeThai ? '(' + nextTimeThai + ')' : ''}`;
        upcomingEl.style.display = "inline-flex";
      } else {
        upcomingEl.style.display = "none";
      }
    }

    // 6. Tab 2 Instant Broadcast Status & Progress bar (only when active)
    const prog = (data.playback_progress !== undefined ? data.playback_progress : (data.telemetry && data.telemetry.playback_progress)) || 0;
    const instantStatusBox = document.getElementById("instantStatusBox");
    const instantStageLabel = document.getElementById("instantStageLabel");
    const instantProgressBar = document.getElementById("instantProgressBar");
    const instantProgressPercent = document.getElementById("instantProgressPercent");
    if (instantStatusBox && instantStageLabel && instantProgressBar && instantProgressPercent) {
      if (rawState !== "STANDBY") {
        instantStatusBox.style.display = "block";
        const skipBtn = document.getElementById("btnSkipPrewarm");
        if (rawState === "WARMING_UP") {
          const cd = data.remaining_prewarm_sec ?? data.countdown_seconds ?? data.telemetry?.remaining_prewarm_sec ?? data.telemetry?.countdown_seconds ?? data.telemetry?.prewarm_countdown ?? 10;
          const cdInt = Math.ceil(Number(cd));
          instantStageLabel.innerText = `กำลังจ่ายไฟเปิดแอมป์... เริ่มประกาศใน ${cdInt} วิ`;
          if (skipBtn) skipBtn.style.display = "flex";
          const totalPrewarm = Number(data.total_prewarm_sec ?? data.telemetry?.total_prewarm_sec ?? 10);
          const prewarmPercent = totalPrewarm > 0 ? Math.min(100, Math.max(0, ((totalPrewarm - cd) / totalPrewarm) * 100)) : 0;
          instantProgressBar.style.width = `${prewarmPercent.toFixed(1)}%`;
          instantProgressPercent.innerText = `${prewarmPercent.toFixed(0)}%`;
        } else {
          if (skipBtn) skipBtn.style.display = "none";
          if (rawState === "BROADCASTING") {
            instantStageLabel.innerText = "กำลังเล่นเสียงประกาศ...";
          } else if (rawState === "COOLDOWN") {
            instantStageLabel.innerText = "กำลังปิดระบบเสียง (ถนอมอุปกรณ์)...";
          }
          instantProgressBar.style.width = `${Math.min(100, Math.max(0, prog))}%`;
          instantProgressPercent.innerText = `${prog.toFixed(0)}%`;
        }
      } else if (preparing) {
        instantStatusBox.style.display = "block";
        instantStageLabel.innerText = `กำลังสร้างเสียง ${preparing.seconds} วินาทีแล้ว เสร็จแล้วจะประกาศเอง ไม่ต้องกดซ้ำ`;
        instantProgressBar.style.width = "0%";
        instantProgressPercent.innerText = "";
      } else {
        instantStatusBox.style.display = "none";
        const skipBtn = document.getElementById("btnSkipPrewarm");
        if (skipBtn) skipBtn.style.display = "none";
      }
    }

    // 7. Move current time marker on Day view
    updateCurrentTimeLine();

    // 7.5 Lock/unlock PA broadcast buttons based on live board state to prevent overlapping broadcasts
    updatePlaybackBusyUI(rawState);

    // 8. State transitions: ONLY re-render calendar when state changes between active broadcast and standby
    const lastState = appState._lastState;
    appState._lastState = rawState;
    if (lastState && (lastState === "BROADCASTING" || lastState === "WARMING_UP" || lastState === "COOLDOWN") && (rawState === "STANDBY" || rawState === "IDLE")) {
      // Announcement finished: re-fetch schedules from DB to reflect auto-disabled 'once' schedules
      if (!appState.currentTab || appState.currentTab === "calendar") {
        loadCalendarEvents();
      }
    } else if (lastState && (lastState === "STANDBY" || lastState === "IDLE") && (rawState === "WARMING_UP" || rawState === "BROADCASTING")) {
      // Announcement started: re-render to update active card styling
      if (!appState.currentTab || appState.currentTab === "calendar") {
        renderCalendar();
        if (document.getElementById("dailyDetailPanel") && !document.getElementById("dailyDetailPanel").classList.contains("collapsed")) {
          renderDailyDetailPanel();
        }
      }
    }

    // 9. Minute-by-minute calendar refresh for live elapsed time (ONLY when minute changes)
    const curMinute = sDate.getHours() * 60 + sDate.getMinutes();
    if (appState._lastRenderedMinute !== undefined && appState._lastRenderedMinute !== curMinute) {
      appState._lastRenderedMinute = curMinute;
      const pad2 = n => String(n).padStart(2, "0");
      const calD = appState.calendarDate;
      const curCalDateStr = `${calD.getFullYear()}-${pad2(calD.getMonth() + 1)}-${pad2(calD.getDate())}`;
      const serverDateStr = `${sDate.getFullYear()}-${pad2(sDate.getMonth() + 1)}-${pad2(sDate.getDate())}`;
      if (curCalDateStr === serverDateStr && (!appState.currentTab || appState.currentTab === "calendar")) {
        renderCalendar();
        if (document.getElementById("dailyDetailPanel") && !document.getElementById("dailyDetailPanel").classList.contains("collapsed")) {
          renderDailyDetailPanel();
        }
      }
    } else if (appState._lastRenderedMinute === undefined) {
      appState._lastRenderedMinute = curMinute;
    }
  }

