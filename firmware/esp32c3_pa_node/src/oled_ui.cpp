#include "oled_ui.h"
#include <Wire.h>
#include <stdio.h>
#include <string.h>

namespace {
constexpr uint32_t kDrawIntervalMs = 450UL;
constexpr uint32_t kPageRotateMs = 4000UL;
constexpr uint8_t kReadyPageCount = 3;

void copyTrunc(char* dst, size_t dstSize, const char* src) {
    if (!dst || dstSize == 0) {
        return;
    }
    if (!src) {
        dst[0] = '\0';
        return;
    }
    strncpy(dst, src, dstSize - 1);
    dst[dstSize - 1] = '\0';
}
}  // namespace

void OledUI::begin(uint8_t sdaPin, uint8_t sclPin) {
    Wire.begin(sdaPin, sclPin);
    _u8g2.begin();
    _u8g2.setContrast(160);
    _initialized = true;
    _lastDrawMs = 0;
    _pageStartMs = millis();
    _readyPage = 0;
}

void OledUI::drawWifiBars(int x, int y, int rssi, bool connected) {
    int bars = 0;
    if (connected) {
        if (rssi >= -55) bars = 4;
        else if (rssi >= -67) bars = 3;
        else if (rssi >= -78) bars = 2;
        else bars = 1;
    }
    for (int i = 0; i < 4; ++i) {
        const int h = (i + 1) * 2;
        const int bx = x + i * 3;
        const int by = y - h;
        if (i < bars) {
            _u8g2.drawBox(bx, by, 2, h);
        } else {
            _u8g2.drawPixel(bx, y - 1);
        }
    }
}

void OledUI::drawProgressBar(int x, int y, int w, int h, uint16_t remaining, uint16_t total) {
    _u8g2.drawFrame(x, y, w, h);
    if (total == 0) {
        return;
    }
    const uint16_t clamped = (remaining > total) ? total : remaining;
    const uint16_t elapsed = total - clamped;
    const int innerW = w - 2;
    const int fillW = (innerW * static_cast<int>(elapsed)) / static_cast<int>(total);
    if (fillW > 0) {
        _u8g2.drawBox(x + 1, y + 1, fillW, h - 2);
    }
}

void OledUI::drawSetupWifi(const OledViewModel& vm, uint32_t nowMs) {
    char top[20];
    snprintf(top, sizeof(top), "%s 1/3 WIFI", vm.zoneLabel ? vm.zoneLabel : "Z1");

    const uint8_t dots = static_cast<uint8_t>((nowMs / 400UL) % 4UL);
    char mid[16];
    snprintf(mid, sizeof(mid), "WIFI%.*s", dots, "...");

    char ssidLine[20];
    char ssidShort[14];
    copyTrunc(ssidShort, sizeof(ssidShort), vm.wifiSsid);
    snprintf(ssidLine, sizeof(ssidLine), "W:%s", ssidShort);

    char ipLine[22];
    const char* ipStr = (vm.localIp && vm.localIp[0] != '\0') ? vm.localIp : "WAIT DHCP";
    snprintf(ipLine, sizeof(ipLine), "IP:%s", ipStr);

    _u8g2.setFont(u8g2_font_4x6_tf);
    _u8g2.drawStr(0, 6, top);
    _u8g2.drawHLine(0, 8, 72);

    _u8g2.setFont(u8g2_font_7x13B_tf);
    _u8g2.drawStr(0, 23, mid);

    _u8g2.setFont(u8g2_font_4x6_tf);
    _u8g2.drawStr(0, 32, ssidLine);
    _u8g2.drawStr(0, 39, ipLine);
}

void OledUI::drawSetupMaster(const OledViewModel& vm, uint32_t nowMs) {
    const uint8_t dots = static_cast<uint8_t>((nowMs / 400UL) % 4UL);
    char top[20];
    snprintf(top, sizeof(top), "%s LINK%.*s", vm.zoneLabel ? vm.zoneLabel : "Z1", dots, "...");

    const char* ipStr = (vm.localIp && vm.localIp[0] != '\0') ? vm.localIp : "0.0.0.0";

    char hostShort[15];
    copyTrunc(hostShort, sizeof(hostShort), vm.masterHost);
    char mLine[20];
    snprintf(mLine, sizeof(mLine), "M:%s", hostShort);

    _u8g2.setFont(u8g2_font_4x6_tf);
    _u8g2.drawStr(0, 6, top);
    drawWifiBars(60, 7, vm.rssi, vm.wifiConnected);
    _u8g2.drawHLine(0, 8, 72);

    _u8g2.drawStr(0, 16, "MY IP:");
    _u8g2.setFont(strlen(ipStr) <= 14 ? u8g2_font_5x8_tf : u8g2_font_4x6_tf);
    _u8g2.drawStr(0, 28, ipStr);

    _u8g2.setFont(u8g2_font_4x6_tf);
    _u8g2.drawStr(0, 39, mLine);
}

void OledUI::drawReadyPage(const OledViewModel& vm, uint8_t page) {
    if (page == 0) {
        // Page 1/3 (shown FIRST): Prominent Board IP + READY status + Wi-Fi Signal
        char top[20];
        snprintf(top, sizeof(top), "%s READY", vm.zoneLabel ? vm.zoneLabel : "Z1");

        const char* ipStr = (vm.localIp && vm.localIp[0] != '\0') ? vm.localIp : "0.0.0.0";
        char hostShort[15];
        copyTrunc(hostShort, sizeof(hostShort), vm.masterHost);
        char mLine[22];
        snprintf(mLine, sizeof(mLine), "M:%s", hostShort);

        _u8g2.setFont(u8g2_font_4x6_tf);
        _u8g2.drawStr(0, 6, top);
        drawWifiBars(60, 7, vm.rssi, vm.wifiConnected);
        _u8g2.drawHLine(0, 8, 72);

        _u8g2.drawStr(0, 16, "IP:");
        _u8g2.setFont(strlen(ipStr) <= 14 ? u8g2_font_5x8_tf : u8g2_font_4x6_tf);
        _u8g2.drawStr(0, 28, ipStr);

        _u8g2.setFont(u8g2_font_4x6_tf);
        _u8g2.drawStr(0, 39, mLine);
    } else if (page == 1) {
        // Page 2/3: Network & Master Connection Info
        char ipLine[22];
        snprintf(ipLine, sizeof(ipLine), "IP:%s", vm.localIp ? vm.localIp : "-");

        char hostShort[15];
        copyTrunc(hostShort, sizeof(hostShort), vm.masterHost);
        char mLine[22];
        snprintf(mLine, sizeof(mLine), "M:%s", hostShort);

        char pLine[22];
        snprintf(pLine, sizeof(pLine), "P:%u %s", vm.masterPort, vm.masterTls ? "TLS" : "LAN");

        _u8g2.setFont(u8g2_font_4x6_tf);
        _u8g2.drawStr(0, 6, vm.wsConnected ? "NET  WS:OK" : "NET  WS:ERR");
        _u8g2.drawStr(60, 6, "2/3");
        _u8g2.drawHLine(0, 8, 72);

        _u8g2.drawStr(0, 17, ipLine);
        _u8g2.drawStr(0, 27, mLine);
        _u8g2.drawStr(0, 37, pLine);
    } else {
        // Page 3/3: Relay, Volume, SSID, Temp & Uptime
        char rLine[22];
        snprintf(rLine, sizeof(rLine), "R:%s  V:%d%%", vm.relayOn ? "ON " : "OFF", vm.volume);

        char ssidShort[15];
        copyTrunc(ssidShort, sizeof(ssidShort), vm.wifiSsid);
        char wLine[22];
        snprintf(wLine, sizeof(wLine), "W:%s", ssidShort);

        const uint32_t mins = vm.uptimeSec / 60UL;
        const uint32_t hrs = mins / 60UL;
        char tLine[22];
        snprintf(tLine, sizeof(tLine), "T:%dC UP:%02lu:%02lu",
                 static_cast<int>(vm.cpuTempC + 0.5f),
                 static_cast<unsigned long>(hrs % 100UL),
                 static_cast<unsigned long>(mins % 60UL));

        _u8g2.setFont(u8g2_font_4x6_tf);
        _u8g2.drawStr(0, 6, "SYS  STATUS");
        _u8g2.drawStr(60, 6, "3/3");
        _u8g2.drawHLine(0, 8, 72);

        _u8g2.drawStr(0, 17, rLine);
        _u8g2.drawStr(0, 27, wLine);
        _u8g2.drawStr(0, 37, tLine);
    }
}

void OledUI::drawActiveCountdown(const OledViewModel& vm, const char* prefix) {
    char top[20];
    snprintf(top, sizeof(top), "%s R:%s V:%d",
             vm.zoneLabel ? vm.zoneLabel : "Z1",
             vm.relayOn ? "ON" : "OFF",
             vm.volume);

    char mid[16];
    snprintf(mid, sizeof(mid), "%s %us", prefix, static_cast<unsigned int>(vm.countdownSec));

    _u8g2.setFont(u8g2_font_4x6_tf);
    _u8g2.drawStr(0, 6, top);
    _u8g2.drawHLine(0, 8, 72);

    _u8g2.setFont(u8g2_font_7x13B_tf);
    _u8g2.drawStr(0, 25, mid);

    drawProgressBar(0, 31, 72, 8, vm.countdownSec, vm.countdownTotalSec);
}

void OledUI::drawPlaying(const OledViewModel& vm, uint32_t nowMs) {
    char top[20];
    snprintf(top, sizeof(top), "%s ON-AIR V:%d",
             vm.zoneLabel ? vm.zoneLabel : "Z1",
             vm.volume);

    _u8g2.setFont(u8g2_font_4x6_tf);
    _u8g2.drawStr(0, 6, top);
    _u8g2.drawHLine(0, 8, 72);

    _u8g2.setFont(u8g2_font_7x13B_tf);
    _u8g2.drawStr(0, 25, "PLAY");

    // Simple animated 5-bar audio meter on the right
    const uint8_t phase = static_cast<uint8_t>((nowMs / 160UL) % 5UL);
    for (int i = 0; i < 5; ++i) {
        const int level = ((i * 2 + phase) % 4) + 1;
        const int h = level * 3;
        _u8g2.drawBox(46 + i * 5, 25 - h, 3, h);
    }

    _u8g2.setFont(u8g2_font_4x6_tf);
    _u8g2.drawStr(0, 38, vm.localIp ? vm.localIp : "");
}

void OledUI::drawAlert(const OledViewModel& vm) {
    _u8g2.drawFrame(0, 0, 72, 40);
    _u8g2.setFont(u8g2_font_4x6_tf);
    _u8g2.drawStr(4, 9, vm.zoneLabel ? vm.zoneLabel : "Z1");

    _u8g2.setFont(u8g2_font_7x13B_tf);
    _u8g2.drawStr(4, 26, vm.alertText ? vm.alertText : "ALERT");

    _u8g2.setFont(u8g2_font_4x6_tf);
    _u8g2.drawStr(4, 36, vm.localIp ? vm.localIp : "");
}

void OledUI::render(const OledViewModel& vm, bool force) {
    if (!_initialized) {
        return;
    }
    const uint32_t now = millis();
    if (!force && (now - _lastDrawMs) < kDrawIntervalMs) {
        return;
    }
    _lastDrawMs = now;

    if (vm.mode == OledMode::READY) {
        if (_standbySinceMs == 0) {
            _standbySinceMs = now;
        }
        // Auto-dim OLED after 60s of idle standby to reduce heat and prevent burn-in
        if (!_isDimmed && (now - _standbySinceMs) >= 60000UL) {
            _u8g2.setContrast(15);
            _isDimmed = true;
        }
        if ((now - _pageStartMs) >= kPageRotateMs) {
            _pageStartMs = now;
            _readyPage = static_cast<uint8_t>((_readyPage + 1) % kReadyPageCount);
        }
    } else {
        _readyPage = 0;
        _pageStartMs = now;
        _standbySinceMs = 0;
        if (_isDimmed) {
            _u8g2.setContrast(160);
            _isDimmed = false;
        }
    }

    _u8g2.clearBuffer();
    switch (vm.mode) {
        case OledMode::WIFI_CONNECT:
            drawSetupWifi(vm, now);
            break;
        case OledMode::WS_CONNECT:
            drawSetupMaster(vm, now);
            break;
        case OledMode::READY:
            drawReadyPage(vm, _readyPage);
            break;
        case OledMode::PRE_WARM:
            drawActiveCountdown(vm, "WARM");
            break;
        case OledMode::PLAYING:
            drawPlaying(vm, now);
            break;
        case OledMode::COOLDOWN:
            drawActiveCountdown(vm, "COOL");
            break;
        case OledMode::ALERT:
            drawAlert(vm);
            break;
        case OledMode::BOOT:
        default: {
            char bootIpLine[22];
            const char* bootIp = (vm.localIp && vm.localIp[0] != '\0') ? vm.localIp : "DHCP...";
            snprintf(bootIpLine, sizeof(bootIpLine), "IP:%s", bootIp);
            _u8g2.setFont(u8g2_font_4x6_tf);
            _u8g2.drawStr(0, 6, "PTC SmartVoice");
            _u8g2.drawHLine(0, 8, 72);
            _u8g2.setFont(u8g2_font_7x13B_tf);
            _u8g2.drawStr(0, 25, "BOOT..");
            _u8g2.setFont(u8g2_font_4x6_tf);
            _u8g2.drawStr(0, 38, bootIpLine);
            break;
        }
    }
    _u8g2.sendBuffer();
}
