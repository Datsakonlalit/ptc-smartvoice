# สถาปัตยกรรมระบบปัจจุบัน (Current System Specification — PTC SmartVoice v3.2.0)

> เอกสารฉบับนี้อธิบาย **การทำงานของระบบจริงในปัจจุบัน (v3.2.0)** แบบสถาปัตยกรรม 3-Tier (Web Control ↔ Master Server ↔ ESP32-C3 Child Edge Nodes + Desktop Manager `PTC Voice`) แยกจากกฎการทำงานใน [`docs/rules/WORKFLOW_RULES.md`](../rules/WORKFLOW_RULES.md)

---

## 1. ภาพรวมสถาปัตยกรรม 3-Tier และโครงสร้างโฟลเดอร์

```text
orangepi-pa/
├── main.py                              # ASGI Entrypoint (export `app` จาก app.api.main)
├── app/
│   ├── core/config.py                   # ค่าคงที่ระบบ, APP_VERSION/LATEST_CHILD_FW_VERSION (3.2.0), is_version_outdated(), GPIO PA20 (Pin 37)
│   ├── db/database.py                   # SQLite WAL, Schema (schedules + profile_name/target_nodes, nodes + fw_version/mac, presets, holidays, logs)
│   ├── services/node_hub.py             # WebSocket Hub จัดการบอร์ดลูก ESP32-C3 (register, heartbeat, fw_version, dispatch, anti-collision)
│   ├── hardware/
│   │   ├── hal.py                       # Hardware Abstraction Layer รวมอินเทอร์เฟซ Audio/GPIO/RTC
│   │   ├── gpio_relay.py                # ควบคุมรีเลย์ PA20 (Pin 37, รองรับเลือกขาผ่าน GPIO_PROFILES), Watchdog 600s
│   │   ├── rtc_time.py                  # ซิงค์เวลา DS3231 RTC (/dev/rtc0) และ SNTP/HTTPS World Time Sync
│   │   └── hardware_monitor.py          # ตรวจสุขภาพ 5 จุด (TTL Cache 5.0s) แบบ Direct Sysfs/Procfs
│   ├── audio/
│   │   ├── audio_driver.py              # ALSA aplay playback (card0), Zero-PCM 0.05s DAC wake
│   │   ├── tts_thai.py                  # 3-Tier Thai TTS (Edge-TTS -> gTTS -> Offline), EBU R128, Linux RAM guard (concurrency <= 2)
│   │   └── preset_pregen.py             # เตรียมสังเคราะห์ไฟล์เสียงพรีเซ็ตล่วงหน้าแบบ Background
│   ├── scheduler/scheduler_engine.py    # Single Source of Truth (_tick_loop 1Hz), Profile Filtering, Non-blocking Pre-Synth, Serialized Queue
│   ├── api/main.py                      # FastAPI REST Endpoints, WebSocket (/ws/status, /ws/node/{id}), Safe Time Sync, Version Check
│   ├── devices/                         # เพิ่มบอร์ดใหม่ด้วยรหัสจับคู่ (/api/devices/*), ตัวติดตั้ง Pi, รายการคำสั่งที่บอร์ดรองรับ
│   └── web/page.py                      # ประกอบหน้าเว็บจาก static/dashboard/
├── static/                              # Web Dashboard (โครง index.html + ไฟล์ย่อย dashboard/) — Schedule Profiles, Multi-Zone Checkboxes, Health/Version Banner
├── firmware/esp32c3_pa_node/            # เฟิร์มแวร์บอร์ดลูก ESP32-C3 + PCM5102A I2S DAC + Relay + OLED + Fallback SoftAP (v3.2.0)
├── desktop-rust/                        # แอป Desktop `PTC Voice` (Tauri v2 + Rust + WebView2) จัดการบอร์ดแม่/ลูก + Auto Version Check
├── tools/                               # สคริปต์ Deploy, SSH Sync (`master_manager_core.py`), Bridge Worker (`pa_bridge_worker.py`)
├── setup/master-orangepi-lite/          # สคริปต์ติดตั้งบอร์ดแม่ Orange Pi (`install_master_lite.sh`)
├── scripts/                             # สคริปต์ดาวน์โหลดโมเดล Offline (`download_offline_model.py`)
└── tests/                               # ชุดทดสอบ Unit, Chaos Simulation, Contract และ Playwright E2E
```

---

## 2. การทำงานของระบบหลัก ณ ปัจจุบัน (Core Runtime Behavior)

### 2.1 Scheduler & Broadcast Pipeline (`app/scheduler/scheduler_engine.py`)
- **Single Source of Truth (`_tick_loop` 1Hz):** ตรวจสอบตารางเวลาจาก SQLite ทุก 1 วินาที โดยกรองเฉพาะรายการที่ตรงกับ `active_schedule_profile` (เช่น `ตารางเรียนปกติ`, `ตารางสอบ`, `วันกีฬาสี` หรือโปรไฟล์ที่สร้างเอง)
- **Non-blocking Pre-Synthesis:** เมื่อเข้าหน้าต่าง Pre-warm (`T - PREWARM_SECONDS`) หากไฟล์ WAV หาย จะแตกงานสังเคราะห์เป็น background task (`_spawn_presynth_task`, deduped ต่อ `schedule_id`) เพื่อไม่ให้บล็อก `_tick_loop`
- **Multi-Zone Dispatch & Dispatch-Only Mode:** รองรับการกำหนด `target_nodes` รายตารางเวลาและประกาศด่วน ส่งคำสั่ง `play_now` ผ่าน WebSocket (`NodeHub`) ไปยังบอร์ดลูก ESP32-C3 เฉพาะโซนที่เลือก (หรือทุกโซนที่เปิดใช้งานหากเว้นว่าง)
- **Deadlock & Emergency Stop Protection:**
  - ครอบ `_process_queued_broadcast` ด้วย `except Exception` เพื่อตัดรีเลย์ (`relay.turn_off()`), ปลดล็อกสถานะกลับ `STANDBY` และ resolve future เสมอแม้ TTS ออฟไลน์ล้มเหลว
  - ตรวจ `emergency_epoch` ก่อน dispatch และก่อนเข้าคิว, ใช้ `_broadcast_submit_lock` + in-flight `x-request-id` (`"in_progress"` → HTTP 409) ป้องกันการกดเบิ้ลและ Race Condition
  - เลื่อนการซิงก์เวลา OS (`date -s`) ออกไปอัตโนมัติเมื่อระบบไม่ได้อยู่ในสถานะ `STANDBY`
- **Boot Recovery & Safety Watchdog:** บันทึก `boot_recovered_at` ทุกครั้งที่ `recover_on_boot()` ทำงาน และมี Watchdog ตัดไฟรีเลย์อัตโนมัติหากเปิดค้างเกิน `600s` (`MAX_RELAY_ON_SECONDS`)

### 2.2 ระบบเสียงและ Thai TTS (`app/audio/tts_thai.py` & `app/audio/audio_driver.py`)
- **3-Tier Failover:** Tier 1 Microsoft Edge-TTS (`th-TH-PremwadeeNeural` / `th-TH-NiwatNeural`) → Tier 2 Google TTS (`gTTS`) → Tier 3 Offline Fallback (`Piper` / `espeak-ng` / `SAPI`)
- **512MB RAM Guard:** บน Linux จำกัด `tts_max_concurrency` สูงสุดไม่เกิน `2` และคำนวณ SHA-256 แบบ streaming ทีละ 64KB
- **Audio Mastering & Fast-Path:** ทำ EBU R128 (`loudnorm=I=-16:TP=-1.5:LRA=11`) พร้อม Highpass 85Hz และ EQ 2.8kHz; รองรับการรีแซมเปิล 22.05kHz พื้นหลังให้บอร์ดลูก ESP32-C3

### 2.3 ฐานข้อมูลและ REST/WebSocket API (`app/db/database.py` & `app/api/main.py`)
- **SQLite WAL Mode:** ตารางหลัก `schedules` (`profile_name`, `target_nodes`), `nodes` (`fw_version`, `mac`, `volume`, `enabled`), `presets`, `holidays`, `broadcast_logs`, `audit_logs`, `system_state`
- **Endpoints หลักที่ให้บริการจริง:**
  - `GET /api/health` & `GET /api/remote/summary` — สถานะระบบ, `boot_recovered_at`, `offline_nodes`, `active_schedule_profile`, `app_version`, `latest_child_fw_version`, `outdated_nodes`
  - `GET /api/nodes` — รายการบอร์ดลูกพร้อมสถานะออนไลน์, Telemetry สด, `fw_version`, `latest_fw_version`, `update_available`
  - `GET /api/schedule-profiles` & `POST /api/schedule-profiles/activate` — ดูและสลับชุดโปรไฟล์ตารางเวลา
  - `GET /api/init` — รวมข้อมูลเริ่มต้นทั้งระบบ (`get_init_bundle()`) พร้อมโปรไฟล์ตารางเวลา
  - `GET/POST/PUT/DELETE /api/schedules` & `GET /api/schedules/calendar` — จัดการตารางประกาศพร้อม `profile_name` และ `target_nodes`
  - `POST /api/broadcast/instant` (`/api/broadcast/now`) & `POST /api/broadcast/test-pa` — สั่งประกาศด่วน (รองรับหลายโซน) และทดสอบเสียง PA พร้อม Anti-overlap Guard
  - `WS /ws/status` & `WS /ws/node/{node_id}` — Telemetry 1Hz และช่องทางสั่งงานบอร์ดลูกแบบ Real-time

### 2.4 ส่วนติดต่อผู้ใช้ Web Dashboard (`static/index.html`) และแอป Desktop (`PTC Voice`)
- **Web Dashboard (`static/index.html`):** Single-Page Dashboard รองรับ Schedule Profile Switcher, Multi-Zone Checkboxes (ทั้งประกาศด่วนและตารางเวลา), แบนเนอร์แจ้งเตือนสุขภาพระบบ (โหนดออฟไลน์ / กู้คืนหลังไฟดับ / บอร์ดลูกเวอร์ชันเก่า) และแสดงเวอร์ชันของบอร์ดแม่/บอร์ดลูก
- **Desktop Manager `PTC Voice` (`desktop-rust/`):** แอป Tauri v2 สำหรับติดตั้ง/จัดการบอร์ดแม่ผ่าน SSH, แฟลชเฟิร์มแวร์บอร์ดลูกผ่าน USB-C, สแกนบอร์ดลูกใน LAN (`:8081`), และตรวจสอบเวอร์ชันอัตโนมัติพร้อมปุ่มอัปเดตในคลิกเดียว

---

## 3. ฮาร์ดแวร์และการ Deploy (`Orange Pi PC Plus` + `ESP32-C3`)

- **บอร์ดแม่ (Orange Pi PC Plus / Master Lite):**
  - 40-Pin Header: ค่าเริ่มต้น **`PA20` (Pin 37 / `gpiochip0` line 20)** ควบคุมรีเลย์ Active-High (เปลี่ยนขาได้ผ่านตั้งค่า `GPIO_PROFILES`), `Pin 3/5 (I2C0)` เชื่อมต่อ `DS3231 RTC`
  - ติดตั้งครั้งแรกผ่าน `setup/master-orangepi-lite/install_master_lite.sh` และอัปเดตโค้ดผ่าน `PTC Voice` (`tools/master_manager_core.py`)
- **บอร์ดลูก (ESP32-C3 Edge Node — `firmware/esp32c3_pa_node/`):**
  - ใช้โมดูลเสียง **PCM5102A I2S DAC** + รีเลย์ควบคุมเพาเวอร์แอมป์ + จอ OLED แสดงสถานะ/IP
  - เชื่อมต่อบอร์ดแม่ผ่าน WebSocket (`/ws/node/{node_id}`) พร้อมรายงาน `fw_version` ใน `register`, `heartbeat` และ HTTP `:8081/api/info`
  - **Fallback SoftAP:** หากต่อ Wi-Fi ไม่ได้ จะเปิด Hotspot (`PTC-Speaker-XXXX`) พร้อมหน้าเว็บตั้งค่า Wi-Fi/Master IP ภาษาไทยบน `GET /` (`POST /api/config`) เพื่อกู้คืนการเชื่อมต่อจากมือถือได้ทันที

### ตารางอ้างอิงพาธโมดูลหลัก
| พาธโมดูล | หน้าที่รับผิดชอบ |
| :--- | :--- |
| `main.py` | Root ASGI Entrypoint |
| `app/core/config.py` | ค่าคงที่ระบบ, `APP_VERSION`/`LATEST_CHILD_FW_VERSION` (`3.2.0`), `is_version_outdated()`, GPIO `PA20` |
| `app/db/database.py` | SQLite WAL, Schema Migrations และ CRUD |
| `app/services/node_hub.py` | WebSocket Hub จัดการบอร์ดลูก ESP32-C3 และติดตาม `fw_version` |
| `app/hardware/gpio_relay.py` | ควบคุมรีเลย์ `PA20` (Pin 37) และ Safety Watchdog 600s |
| `app/hardware/rtc_time.py` | ซิงค์เวลา DS3231 RTC และ SNTP/HTTPS World Time |
| `app/audio/tts_thai.py` | 3-Tier Thai TTS, EBU R128 และ Linux RAM Concurrency Guard |
| `app/scheduler/scheduler_engine.py` | `_tick_loop`, Profile Filtering, Non-blocking Pre-Synth, Boot Recovery |
| `app/api/main.py` | FastAPI REST Endpoints, WebSocket, Version Check และ Anti-Collision Guards |
| `firmware/esp32c3_pa_node/` | เฟิร์มแวร์ ESP32-C3 + PCM5102A + Fallback SoftAP (`v3.2.0`) |
| `desktop-rust/` | แอป Desktop `PTC Voice` (Tauri v2) + Auto Version Check & 1-Click Update |
