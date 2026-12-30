  // --- Emergency Stop Controller ---

  async function triggerEmergencyStop() {

    showSystemModal({

      type: "danger",

      title: "ยืนยันคำสั่งหยุดการทำงานฉุกเฉิน",

      message: "ระบบจะตัดสัญญาณเสียงและตัดไฟเพาเวอร์แอมป์ลำโพงทันที คุณต้องการดำเนินการใช่หรือไม่?",

      confirmText: "หยุดฉุกเฉินทันที",

      cancelText: "ยกเลิก",

      onConfirm: async () => {
        // ตัดเสียงตัวอย่างในเบราว์เซอร์ทันทีด้วย (รวม detached Audio ของ Preset)
        try {
          if (typeof resetStudioPreviewAudio === "function") resetStudioPreviewAudio();
          if (typeof _stopAllPresetBrowserAudio === "function") _stopAllPresetBrowserAudio();
          document.querySelectorAll("audio").forEach(a => { try { a.pause(); a.currentTime = 0; } catch (_) {} });
        } catch (_) {}

        try {

          const res = await fetch("/api/emergency-stop", { method: "POST", cache: "no-store", keepalive: true });

          if (res.ok) {

            showToast("ส่งคำสั่งหยุดฉุกเฉินเรียบร้อยแล้ว ระบบตัดเสียงและไฟทันที", "error");
            if (typeof pollStatusFallback === "function") pollStatusFallback();

          } else {

            showToast("เกิดข้อผิดพลาดในการส่งคำสั่งหยุดฉุกเฉิน", "error");

          }

        } catch (e) {

          showToast("เกิดข้อผิดพลาดในการส่งคำสั่งหยุดฉุกเฉิน", "error");

        }

      }

    });

  }

