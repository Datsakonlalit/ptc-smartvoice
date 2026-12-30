  // --- Tab Navigation (5 Main Tabs & Mobile Bottom Nav) ---

  async function switchMainTab(tabId, skipUnsavedCheck = false) {

    if (isSystemLocked) {
      if (typeof showToast === "function") {
        showToast("ระบบกำลังโหลดหรือบันทึกข้อมูลอยู่ กรุณารอสักครู่...", "warning");
      }
      return;
    }

    if (!skipUnsavedCheck && appState.currentTab === "settings" && tabId !== "settings" && typeof hasUnsavedSystemSettings === "function" && hasUnsavedSystemSettings()) {
      openUnsavedSettingsModal(tabId);
      return;
    }

    appState.currentTab = tabId;

    updateHeroSection(tabId);

    document.querySelectorAll(".app-screen").forEach(el => el.classList.remove("active"));

    document.querySelectorAll(".nav-item").forEach(el => el.classList.remove("active"));

    document.querySelectorAll(".bottom-nav-item").forEach(el => el.classList.remove("active"));

    const screenEl = document.getElementById(`screen-${tabId}`);

    if (screenEl) screenEl.classList.add("active");

    const navEl = document.getElementById(`nav-tab-${tabId}`) || document.getElementById(`tab-nav-${tabId}`);

    if (navEl) navEl.classList.add("active");

    const bnavEl = document.getElementById(`bnav-tab-${tabId}`);

    if (bnavEl) bnavEl.classList.add("active");

    // สลับแท็บทันทีแบบไม่ล็อกหน้าจอ (Instant Non-Blocking Tab Switch + Silent Background Refresh)
    if (!appState._tabLastFetched) appState._tabLastFetched = {};
    const nowTs = Date.now();
    const TAB_REFRESH_COOLDOWN_MS = 4000;
    const isStale = (nowTs - (appState._tabLastFetched[tabId] || 0)) > TAB_REFRESH_COOLDOWN_MS;

    if (tabId === "calendar") {
      initCalendarResizer();
      if (isStale) {
        appState._tabLastFetched[tabId] = nowTs;
        loadCalendarEvents().then(() => setTimeout(() => scrollToRedLine(true), 50)).catch(() => {});
      } else {
        setTimeout(() => scrollToRedLine(true), 50);
      }
    } else if (tabId === "presets") {
      if (Array.isArray(appState.presets) && appState.presets.length > 0 && typeof renderPresetsList === "function") {
        renderPresetsList();
      }
      if (isStale) {
        appState._tabLastFetched[tabId] = nowTs;
        loadPresetsList().catch(() => {});
      }
    } else if (tabId === "holidays") {
      resetScreenHolidayForm();
      if (isStale) {
        appState._tabLastFetched[tabId] = nowTs;
        loadHolidaysList().catch(() => {});
      }
    } else if (tabId === "studio") {
      updatePreSaveSummary();
      if (isStale) {
        appState._tabLastFetched[tabId] = nowTs;
        loadStudioPresetChips().catch(() => {});
      }
    } else if (tabId === "history") {
      if (isStale) {
        appState._tabLastFetched[tabId] = nowTs;
        loadHistoryLogs().catch(() => {});
      }
    } else if (tabId === "settings") {
      if (isStale) {
        appState._tabLastFetched[tabId] = nowTs;
        loadMasterPauseStatus().catch(() => {});
      }
    }

  }

