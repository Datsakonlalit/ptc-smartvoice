  // --- Factory Reset Handlers with 10s Confirmation Lock ---
  let factoryResetTimerInterval = null;
  let factoryResetRemainingSeconds = 10;

  function openFactoryResetModal() {
    const overlay = document.getElementById("factoryResetModalOverlay");
    const confirmBtn = document.getElementById("btnConfirmFactoryReset");
    if (!overlay || !confirmBtn) return;

    if (factoryResetTimerInterval) {
      clearInterval(factoryResetTimerInterval);
      factoryResetTimerInterval = null;
    }

    factoryResetRemainingSeconds = 10;
    confirmBtn.disabled = true;
    confirmBtn.style.opacity = "0.6";
    confirmBtn.style.cursor = "not-allowed";
    confirmBtn.innerText = `กรุณาอ่านคำเตือน... ยืนยันได้ใน ${factoryResetRemainingSeconds} วิ`;

    overlay.classList.add("active");

    factoryResetTimerInterval = setInterval(() => {
      factoryResetRemainingSeconds -= 1;
      if (factoryResetRemainingSeconds <= 0) {
        clearInterval(factoryResetTimerInterval);
        factoryResetTimerInterval = null;
        confirmBtn.disabled = false;
        confirmBtn.style.opacity = "1";
        confirmBtn.style.cursor = "pointer";
        confirmBtn.innerText = "ยืนยันล้างข้อมูลทั้งระบบทันที";
      } else {
        confirmBtn.innerText = `กรุณาอ่านคำเตือน... ยืนยันได้ใน ${factoryResetRemainingSeconds} วิ`;
      }
    }, 1000);
  }

  function closeFactoryResetModal() {
    const overlay = document.getElementById("factoryResetModalOverlay");
    if (overlay) overlay.classList.remove("active");
    if (factoryResetTimerInterval) {
      clearInterval(factoryResetTimerInterval);
      factoryResetTimerInterval = null;
    }
  }

  async function confirmFactoryReset() {
    const confirmBtn = document.getElementById("btnConfirmFactoryReset");
    if (confirmBtn && confirmBtn.disabled) return;

    closeFactoryResetModal();

    await runWithLock("กำลังล้างข้อมูลและคืนค่าระบบ กรุณารอสักครู่...", async () => {
      try {
        const res = await fetch("/api/system/factory-reset", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirm: true }),
        });
        if (res.ok) {
          showToast("ล้างข้อมูลทั้งระบบสำเร็จ รายการใหม่จะเริ่มต้นที่ 1", "success");
          if (typeof loadAllInitialData === "function") {
            await loadAllInitialData();
          } else if (typeof loadSchedules === "function") {
            await loadSchedules();
          }
        } else {
          const err = await res.json().catch(() => ({}));
          showToast(extractErrorMessage(err, "ไม่สามารถล้างข้อมูลทั้งระบบได้"), "error");
        }
      } catch (err) {
        console.error("Factory reset failed:", err);
        showToast("เกิดข้อผิดพลาดในการเชื่อมต่อเพื่อล้างข้อมูล", "error");
      }
    });
  }

