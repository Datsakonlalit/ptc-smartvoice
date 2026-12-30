#pragma once

#include <Arduino.h>
#include <U8g2lib.h>

enum class OledMode : uint8_t {
    BOOT,
    WIFI_CONNECT,
    WS_CONNECT,
    READY,
    PRE_WARM,
    PLAYING,
    COOLDOWN,
    ALERT
};

struct OledViewModel {
    OledMode mode = OledMode::BOOT;
    const char* zoneLabel = "Z1";
    const char* wifiSsid = "";
    const char* localIp = "0.0.0.0";
    const char* masterHost = "";
    uint16_t masterPort = 8000;
    bool masterTls = false;
    bool wifiConnected = false;
    bool wsConnected = false;
    int rssi = 0;
    bool relayOn = false;
    int volume = 80;
    float cpuTempC = 0.0f;
    uint32_t uptimeSec = 0;
    uint16_t countdownSec = 0;
    uint16_t countdownTotalSec = 0;
    const char* alertText = nullptr;
};

class OledUI {
public:
    void begin(uint8_t sdaPin, uint8_t sclPin);
    void render(const OledViewModel& vm, bool force = false);

private:
    void drawWifiBars(int x, int y, int rssi, bool connected);
    void drawProgressBar(int x, int y, int w, int h, uint16_t remaining, uint16_t total);
    void drawSetupWifi(const OledViewModel& vm, uint32_t nowMs);
    void drawSetupMaster(const OledViewModel& vm, uint32_t nowMs);
    void drawReadyPage(const OledViewModel& vm, uint8_t page);
    void drawActiveCountdown(const OledViewModel& vm, const char* prefix);
    void drawPlaying(const OledViewModel& vm, uint32_t nowMs);
    void drawAlert(const OledViewModel& vm);

    U8G2_SSD1306_72X40_ER_F_HW_I2C _u8g2{U8G2_R0, U8X8_PIN_NONE};
    bool _initialized = false;
    uint32_t _lastDrawMs = 0;
    uint32_t _pageStartMs = 0;
    uint32_t _standbySinceMs = 0;
    uint8_t _readyPage = 0;
    bool _isDimmed = false;
};
