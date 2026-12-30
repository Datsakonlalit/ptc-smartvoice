// PTC SmartVoice — ทดสอบฮาร์ดแวร์ ESP32-C3 + PCM5102A + รีเลย์ โดยไม่ใช้ Wi-Fi และเครื่องแม่
// วนซ้ำ: เสียงซ้าย -> เสียงขวา -> เสียงสองข้าง -> รีเลย์ ON 1 วินาที -> รีเลย์ OFF
// ขาทั้งหมดตรงกับ firmware/esp32c3_pa_node/src/config.h

#include <Arduino.h>
#include <ESP_I2S.h>
#include <U8g2lib.h>
#include <Wire.h>
#include <driver/gpio.h>
#include <math.h>

constexpr int kBck = 4, kLck = 3, kDin = 1;
constexpr int kProbe = 0;  // สายวัด: แตะได้เฉพาะ XSMT, SCK, FMT, GND, 3V3 ห้ามแตะ 5V/VIN
constexpr int kRelay = 7;
constexpr bool kRelayActiveLow = true;
constexpr int kSda = 5, kScl = 6;
constexpr uint32_t kRate = 44100;
constexpr float kAmplitude = 0.25f * 2147483647.0f;  // 25% ของสัญญาณเต็ม

I2SClass i2s;
U8G2_SSD1306_72X40_ER_F_HW_I2C oled(U8G2_R0, U8X8_PIN_NONE);
bool i2sOk = false;

const char* line1Text = "";
const char* line2Text = "";
const char* probeText = "?";

// ดึงขาขึ้นและลงด้วยตัวต้านทานในชิป: ถ้าค่าเปลี่ยนตามแปลว่าขาลอย
const char* readLevel(int pin) {
    pinMode(pin, INPUT_PULLUP);
    delayMicroseconds(200);
    const bool up = digitalRead(pin);
    pinMode(pin, INPUT_PULLDOWN);
    delayMicroseconds(200);
    const bool down = digitalRead(pin);
    if (up && down) return "3.3V";
    if (!up && !down) return "GND";
    return "OPEN";
}

void draw() {
    char probe[16];
    snprintf(probe, sizeof(probe), "G0:%s", probeText);
    oled.clearBuffer();
    oled.setFont(u8g2_font_6x12_tf);
    oled.drawStr(0, 10, line1Text);
    oled.drawStr(0, 23, line2Text);
    oled.drawStr(0, 37, probe);
    oled.sendBuffer();
}

void pollProbe() {
    const char* now = readLevel(kProbe);
    if (strcmp(now, probeText) == 0) return;
    probeText = now;
    Serial.printf("[PROBE] GPIO0 = %s\n", probeText);
    draw();
}

void show(const char* line1, const char* line2) {
    Serial.printf("[TEST] %s %s | GPIO0=%s\n", line1, line2, probeText);
    line1Text = line1;
    line2Text = line2;
    draw();
}

void waitMs(uint32_t ms) {
    const uint32_t start = millis();
    while (millis() - start < ms) {
        pollProbe();
        delay(50);
    }
}

// แรงดัน (mV) ขณะดึงขึ้นด้วยตัวต้านทานในชิป (ราว 45k): ~0 = ลัด GND ตรง, 200-900 = ผ่านไดโอดของชิปที่ไม่มีไฟเลี้ยง
int pullupMilliVolts(int pin) {
    analogReadMilliVolts(pin);  // ครั้งแรกตั้งขาเป็น ADC ซึ่งปิดตัวดึงขึ้น
    gpio_pullup_en(static_cast<gpio_num_t>(pin));
    delay(2);
    const int mv = analogReadMilliVolts(pin);
    gpio_pullup_dis(static_cast<gpio_num_t>(pin));
    return mv;
}

// ตรวจก่อนเปิด I2S: ขาเสียงต้องไม่ลัดลง GND / 3.3V และไม่ติดกันเอง
// ตรวจไม่ได้ว่าสายหลุด เพราะขาเข้าของ PCM5102A มีความต้านทานสูงเหมือนขาลอย
String wireReport;
bool wiresOk = true;
void checkWires() {
    wireReport = "";
    wiresOk = true;
    const int pins[] = {kBck, kLck, kDin};
    const char* names[] = {"BCK", "LCK", "DIN"};
    bool isFree[3];
    for (int i = 0; i < 3; ++i) {
        const char* level = readLevel(pins[i]);
        isFree[i] = strcmp(level, "OPEN") == 0;
        wireReport += String(names[i]) + "(GPIO" + pins[i] + ")=" + (isFree[i] ? "no-short" : level) + "/" + pullupMilliVolts(pins[i]) + "mV ";
        wiresOk = wiresOk && isFree[i];
    }
    // ขาที่ว่างจริงไว้เทียบ: ขาเสียงที่แรงดันเท่ากันอาจไม่ได้ต่อถึงบอร์ดเสียง
    wireReport += String("REF(GPIO0)=") + pullupMilliVolts(kProbe) + "mV ";
    for (int a = 0; a < 3; ++a) {
        for (int b = a + 1; b < 3; ++b) {
            if (!isFree[a] || !isFree[b]) continue;
            pinMode(pins[b], INPUT_PULLUP);
            pinMode(pins[a], OUTPUT);
            digitalWrite(pins[a], LOW);
            delayMicroseconds(200);
            if (!digitalRead(pins[b])) {
                wireReport += String(names[a]) + "+" + names[b] + "=BRIDGED ";
                wiresOk = false;
            }
            pinMode(pins[a], INPUT);
            pinMode(pins[b], INPUT);
        }
    }
}

void relay(bool on) {
    digitalWrite(kRelay, on != kRelayActiveLow ? HIGH : LOW);
}

// hz = 0 เล่นความเงียบ
void playTone(float hz, bool left, bool right, uint32_t ms) {
    int32_t buf[256];
    float phase = 0.0f;
    const float step = 2.0f * PI * hz / kRate;
    for (uint32_t sent = 0; sent < kRate * ms / 1000; sent += 128) {
        for (int i = 0; i < 128; ++i) {
            const int32_t s = static_cast<int32_t>(sinf(phase) * kAmplitude);
            buf[i * 2] = left ? s : 0;
            buf[i * 2 + 1] = right ? s : 0;
            phase += step;
            if (phase > 2.0f * PI) phase -= 2.0f * PI;
        }
        if (i2s.write(reinterpret_cast<const uint8_t*>(buf), sizeof(buf)) != sizeof(buf)) {
            i2sOk = false;
            return;
        }
        if (sent % (128 * 32) == 0) pollProbe();
    }
}

void setup() {
    gpio_set_level(static_cast<gpio_num_t>(kRelay), kRelayActiveLow ? 1 : 0);
    pinMode(kRelay, OUTPUT);
    relay(false);

    Serial.begin(115200);
    delay(300);
    Wire.begin(kSda, kScl);
    oled.begin();
}

void loop() {
    // ตรวจสายใหม่ทุกรอบ เพื่อให้เห็นผลทันทีหลังขยับสาย
    i2s.end();
    checkWires();
    Serial.printf("[WIRE] %s\n", wireReport.c_str());
    if (!wiresOk) {
        // ไม่ส่งสัญญาณเข้าขาที่ลัดอยู่
        show("WIRE SHORT", "SEE SERIAL");
        waitMs(1500);
        return;
    }
    i2s.setPins(kBck, kLck, kDin);
    // สล็อต 32 บิต: BCK = 64 x 44100 = 2.82 MHz อยู่ในช่วงที่ PCM5102A รองรับเมื่อ SCK ลง GND
    i2sOk = i2s.begin(I2S_MODE_STD, kRate, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO);
    if (!i2sOk) {
        show("I2S ERROR", "SEE SERIAL");
        delay(2000);
        return;
    }
    show("1 LEFT", "440 Hz");
    playTone(440.0f, true, false, 1500);
    show("2 RIGHT", "660 Hz");
    playTone(660.0f, false, true, 1500);
    show("3 BOTH", "880 Hz");
    playTone(880.0f, true, true, 1500);
    playTone(0.0f, true, true, 300);
    show("4 RELAY", "ON");
    relay(true);
    waitMs(1000);
    show("5 RELAY", "OFF");
    relay(false);
    waitMs(2000);
}
