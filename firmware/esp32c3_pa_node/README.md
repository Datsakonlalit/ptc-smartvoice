# PTC SmartVoice — ESP32-C3 + PCM5102A + Relay Child Edge Node

เฟิร์มแวร์สำหรับ **ESP32-C3 SuperMini (รุ่นมีจอ OLED 0.42" ในตัว)** + **PCM5102A (I2S DAC 3.5mm)** + **โมดูลรีเลย์ 5V** เพื่อทำหน้าที่เป็นบอร์ดตัวลูก (Child Node) รับคำสั่งและสตรีมเสียงประกาศจากเครื่องแม่ **Orange Pi Master** ได้ทั้งในวง LAN เดียวกัน (`ws://`) และข้ามสถานที่ผ่านอินเทอร์เน็ต (`wss://` ผ่าน Cloudflare Tunnel)

---

## 1. ผังการต่อสาย (Verified Wiring)

> ภาพ: [1. ต่อสาย](../../docs/manuals/esp32c3-pcm5102-1-wiring.png) · [2. การทำงาน](../../docs/manuals/esp32c3-pcm5102-2-how-it-works.png) · [3. ลำดับทดสอบ](../../docs/manuals/esp32c3-pcm5102-3-test-steps.png)
>
> **ด้านหลัง PCM5102A (บอร์ดม่วง):** H1L=L, H2L=L, **H3L=H (XSMT เปิดเสียง)**, H4L=L ถ้า XSMT ไม่ได้ 3.3V จะไม่มีเสียง
>
> **ทดสอบเสียงก่อนใช้ Wi-Fi:** `python -m platformio run -d firmware/esp32c3_hw_test -t upload` (รันจากโฟลเดอร์หลักของโปรเจกต์)

| ขาบน ESP32-C3 | ต่อเข้ากับ | ชื่อขาปลายทาง | หมายเหตุ |
| :---: | :---: | :---: | :--- |
| **`V5` (5V)** | PCM5102A + Relay 5V | `VIN` / `VCC` | ใช้อะแดปเตอร์ USB-C **5V ≥ 2A** |
| **`GD` (GND)** | PCM5102A + Relay 5V | `GND` + **`SCK`** | **จำเป็นมาก:** จัมพ์ขา `SCK` บน PCM5102A ลง `GND` ไม่งั้นเสียงไม่ออก |
| **`GPIO 4`** | PCM5102A | `BCK` | I2S Bit Clock |
| **`GPIO 3`** | PCM5102A | `LCK` | I2S Word Select (LRCK / WS) |
| **`GPIO 1`** | PCM5102A | `DIN` | I2S Audio Data |
| **`GPIO 7`** | Relay 5V Module | `IN` | คุมรีเลย์ (ไม่ใช่ strapping pin, ไม่กระพริบตอนบูต) |
| `GPIO 5` / `6` | *(จอ OLED ในตัว)* | `SDA` / `SCL` | **สงวนไว้ให้จอ OLED 0.42" ห้ามต่ออุปกรณ์อื่น** |

- **ฝั่งไฟบ้าน 220VAC:** ตัดเฉพาะ **สาย L (เส้นที่มีไฟ)** เข้าขั้ว **`COM` → `NO`** ของรีเลย์ไปปลั๊กแอมป์ PA *(เมื่อไฟดับหรือบอร์ดค้าง รีเลย์ตัดไฟแอมป์อัตโนมัติ)*
- **ฝั่งเสียง:** ต่อสาย **3.5mm** จาก **PCM5102A** เข้าช่อง **AUX / Line-In ของแอมป์ PA** *(ห้ามต่อดอกลำโพงเปล่าโดยตรง)*

---

## 2. การตั้งค่า `src/config.h` (LAN vs ระยะไกลข้าม LAN)

คัดลอกไฟล์ `src/config.h.example` เป็น `src/config.h` แล้วแก้ไขค่าตามลักษณะเครือข่าย:

### กรณี A: อยู่ในวง LAN / Wi-Fi องค์กรเดียวกัน
```cpp
#define WIFI_SSID       "School_WiFi_2.4G"
#define WIFI_PASSWORD   "your_password"
#define MASTER_HOST     "192.168.137.191"   // IP ของ Orange Pi เครื่องแม่
#define MASTER_PORT     8000
#define MASTER_USE_TLS  false
#define NODE_ID         "esp32-zone-1"
#define NODE_TOKEN      "ค่าเดียวกับ NODE_TOKEN บน Orange Pi"
```

### กรณี B: อยู่ไกลคนละที่ / คนละวง LAN (ผ่าน Cloudflare Tunnel)
1. ฝั่ง **Orange Pi (เครื่องแม่)** รัน `cloudflared tunnel` ชี้โดเมน HTTPS เช่น `https://pa.your-domain.com` เข้ามาที่ `http://127.0.0.1:8000`
2. ฝั่ง **ESP32-C3 (ตัวลูก)** เกาะ Wi-Fi ที่จุดติดตั้ง หรือ **Router ใส่ซิม 4G/5G** แล้วตั้งค่าใน `src/config.h`:
```cpp
#define WIFI_SSID       "4G_Router_PointB"
#define WIFI_PASSWORD   "your_password"
#define MASTER_HOST     "pa.your-domain.com"
#define MASTER_PORT     443
#define MASTER_USE_TLS  true
#define NODE_ID         "esp32-zone-2"
#define NODE_TOKEN      "ค่าเดียวกับ NODE_TOKEN บน Orange Pi"
```

---

## 3. วิธีคอมไพล์และอัปโหลด (Flash) ลง ESP32-C3

### วิธีที่ 1: PlatformIO บน VS Code (แนะนำ)
1. ติดตั้ง Extension **PlatformIO IDE** ใน VS Code
2. เปิดโฟลเดอร์ `firmware/esp32c3_pa_node`
3. คัดลอก `src/config.h.example` → `src/config.h` และกรอกค่าให้ครบ
4. เสียบสาย USB-C เข้า ESP32-C3 แล้วกดปุ่ม **Upload (→)** (หรือรัน `pio run -t upload && pio device monitor`)

### วิธีที่ 2: Arduino IDE
1. ติดตั้งบอร์ด **esp32 by Espressif Systems** (เลือกบอร์ด `ESP32C3 Dev Module`, เปิด `USB CDC On Boot: Enabled`)
2. ติดตั้งไลบรารีผ่าน Library Manager:
   - `WebSockets` by Markus Sattler (`links2004`)
   - `ArduinoJson` v7 by Benoit Blanchon
   - `U8g2` by olikraus
3. คัดลอกไฟล์ใน `src/` เข้าโฟลเดอร์ Sketch (เปลี่ยนชื่อ `main.cpp` เป็น `esp32c3_pa_node.ino`) แล้วกด Upload

---

## 4. การแก้ปัญหาเบื้องต้น (Troubleshooting)

| อาการ | สาเหตุที่พบบ่อย | วิธีแก้ |
| :--- | :--- | :--- |
| **เสียงไม่ออกเลย ทั้งที่ต่อสายครบ** | `H3L` (XSMT) ไม่ได้อยู่ที่ H ชิปจึงปิดเสียง | บัดกรี `H3L` ไปที่ `H` แล้ววัด XSMT เทียบ GND ให้ได้ประมาณ 3.3V |
| **เสียงไม่ออกเลย แต่รีเลย์ทำงาน** | ลืมจัมพ์ขา `SCK` ของ PCM5102A ลง `GND` | ต่อสายจัมพ์ `SCK` → `GND` ที่แถวพินของ PCM5102A |
| **รีเลย์ทำงานกลับด้าน (สั่งเปิดแต่ปิด)** | โมดูลรีเลย์เป็นแบบ Active-HIGH | เปลี่ยน `#define RELAY_ACTIVE_LOW false` ใน `src/config.h` |
| **บอร์ดรีบูตเองตอนรีเลย์ดีด** | ไฟเลี้ยง 5V กระแสไม่พอ (เช่น เสียบจากพอร์ต USB เก่า) | เปลี่ยนเป็นอะแดปเตอร์ **5V ≥ 2A** |
| **จอ OLED ขึ้น `OFFLINE` ตลอด** | `NODE_TOKEN` ไม่ตรงกับเครื่องแม่ หรือ `MASTER_HOST`/`MASTER_PORT` ผิด | ดู Serial Monitor (115200) และเช็ก `node_token` บนเครื่องแม่ |
| **ต่อ Wi-Fi ไม่ได้** | เราเตอร์ปล่อยเฉพาะคลื่น 5GHz | ESP32-C3 รองรับเฉพาะ **Wi-Fi 2.4GHz** |
