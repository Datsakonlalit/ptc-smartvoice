#include <Arduino.h>
#include <ArduinoJson.h>
#include <Preferences.h>
#include <Update.h>
#include <WebSocketsClient.h>
#include <WiFi.h>
#include <esp_wifi.h>

#if __has_include("config.h")
#include "config.h"
#else
#warning "Using config.h.example — copy src/config.h.example to src/config.h and set your Wi-Fi/Master settings!"
#include "config.h.example"
#endif

#ifndef FW_VERSION
#define FW_VERSION "3.2.0"
#endif

#include "oled_ui.h"
#include "pairing.h"
#include "relay_ctrl.h"
#include "setup_page.h"
#include "wav_streamer.h"

enum class NodeState {
    WIFI_CONNECT,
    WS_CONNECT,
    STANDBY,
    PRE_WARM,
    STREAMING,
    COOLDOWN
};

struct PlayJob {
    bool valid = false;
    String jobId;
    String sha256;
    String audioUrl;
    int64_t epoch = 0;
    uint16_t prewarmSec = PRE_WARM_SEC;
    uint16_t cooldownSec = COOLDOWN_SEC;
};

constexpr size_t kMaxWifiProfiles = 4;

struct WifiProfile {
    String ssid;
    String pass;
    String masterHost;
    uint16_t masterPort = MASTER_PORT;
};

struct RuntimeConfig {
    String wifiSsid = WIFI_SSID;
    String wifiPass = WIFI_PASSWORD;
    String masterHost = MASTER_HOST;
    uint16_t masterPort = MASTER_PORT;
    String wifiMode = "auto";      // "auto" (strongest known SSID) or "manual" (pin preferredSsid)
    String preferredSsid = "";     // Target SSID when wifiMode == "manual"
    WifiProfile wifiProfiles[kMaxWifiProfiles];
    uint8_t wifiProfileCount = 0;
    String nodeId = NODE_ID;
    String nodeName = NODE_NAME;
    String oledLabel = OLED_ZONE_LABEL;
    String nodeToken = NODE_TOKEN;
    String ipMode = "dhcp";  // "dhcp" or "static"
    String staticIp = "";
    String gateway = "";
    String subnet = "255.255.255.0";
    String dns = "8.8.8.8";
    bool staticPending = false;
    String pairCode = "";  // one-time code waiting to be traded for nodeId/nodeToken
};

namespace {
constexpr uint16_t kLocalInfoPort = 8081;
constexpr uint32_t kStaticRollbackTimeoutMs = 30000UL;
constexpr const char* kFwVersion = FW_VERSION;

Preferences prefs;
RuntimeConfig cfg;
RelayController relay;
OledUI oled;
WavStreamer audio;
WebSocketsClient ws;
WiFiServer infoServer(kLocalInfoPort);
bool infoServerStarted = false;

NodeState nodeState = NodeState::WIFI_CONNECT;
PlayJob activeJob;
PlayJob pendingJob;
PlayJob nextPendingJob;
String lastCompletedJobId;

bool wsConnected = false;
volatile bool abortRequested = false;
int64_t lastEmergencyEpoch = 0;

uint32_t bootMs = 0;
uint32_t stateEnteredMs = 0;
uint32_t lastHeartbeatMs = 0;
uint32_t lastWifiAttemptMs = 0;
uint32_t lastOledRefreshMs = 0;
uint16_t currentPrewarmSec = PRE_WARM_SEC;
uint16_t currentCooldownSec = COOLDOWN_SEC;
float cachedCpuTempC = 0.0f;
char cachedIpStr[16] = "0.0.0.0";
String serialRxLine;
String activeConnectedSsid = "";
String lastWsMasterHost = "";
uint16_t lastWsMasterPort = 0;
bool wifiReconnectRequested = false;
uint32_t lastPairAttemptMs = 0;

// A new board still carries the placeholder values from config.h
bool isPaired() {
    return cfg.nodeToken.length() > 0 && cfg.nodeToken != "REPLACE_WITH_MASTER_NODE_TOKEN";
}

bool hasWifiSettings() {
    return cfg.wifiSsid.length() > 0 && cfg.wifiSsid != "YOUR_WIFI_SSID";
}

bool masterUsesTls() {
    return (cfg.masterPort == 443) || MASTER_USE_TLS;
}

String sanitizeMasterHost(String raw) {
    raw.trim();
    const String low = raw;
    if (raw.startsWith("http://") || raw.startsWith("HTTP://")) raw = raw.substring(7);
    else if (raw.startsWith("https://") || raw.startsWith("HTTPS://")) raw = raw.substring(8);
    else if (raw.startsWith("ws://") || raw.startsWith("WS://")) raw = raw.substring(5);
    else if (raw.startsWith("wss://") || raw.startsWith("WSS://")) raw = raw.substring(6);
    const int slashIdx = raw.indexOf('/');
    if (slashIdx >= 0) raw = raw.substring(0, slashIdx);
    const int colonIdx = raw.indexOf(':');
    if (colonIdx >= 0) raw = raw.substring(0, colonIdx);
    raw.trim();
    (void)low;
    return raw;
}

bool isValidWpaPassword(const String& pass) {
    return pass.length() == 0 || pass.length() >= 8;
}

void ensurePrimarySlotInProfiles() {
    if (cfg.wifiSsid.length() == 0) return;
    for (uint8_t i = 0; i < cfg.wifiProfileCount; ++i) {
        if (cfg.wifiProfiles[i].ssid == cfg.wifiSsid) {
            if (cfg.wifiPass.length() > 0) cfg.wifiProfiles[i].pass = cfg.wifiPass;
            if (cfg.masterHost.length() > 0 && cfg.wifiProfiles[i].masterHost.length() == 0) {
                cfg.wifiProfiles[i].masterHost = cfg.masterHost;
                cfg.wifiProfiles[i].masterPort = cfg.masterPort;
            }
            return;
        }
    }
    if (cfg.wifiProfileCount < kMaxWifiProfiles) {
        WifiProfile& p = cfg.wifiProfiles[cfg.wifiProfileCount++];
        p.ssid = cfg.wifiSsid;
        p.pass = cfg.wifiPass;
        p.masterHost = cfg.masterHost;
        p.masterPort = cfg.masterPort;
    }
}

void loadConfigFromNvs() {
    prefs.begin("ptcpa", true);
    cfg.wifiSsid = prefs.getString("wifi_ssid", WIFI_SSID);
    cfg.wifiPass = prefs.getString("wifi_pass", WIFI_PASSWORD);
    cfg.masterHost = sanitizeMasterHost(prefs.getString("master_host", MASTER_HOST));
    cfg.masterPort = prefs.getUShort("master_port", MASTER_PORT);
    cfg.wifiMode = prefs.getString("wifi_mode", "auto");
    if (cfg.wifiMode != "manual") cfg.wifiMode = "auto";
    cfg.preferredSsid = prefs.getString("pref_ssid", "");
    const uint8_t savedCnt = prefs.getUChar("w_cnt", 0);
    cfg.wifiProfileCount = 0;
    const uint8_t maxLoad = savedCnt > kMaxWifiProfiles ? kMaxWifiProfiles : savedCnt;
    for (uint8_t i = 0; i < maxLoad; ++i) {
        char key[8];
        snprintf(key, sizeof(key), "w%u_s", static_cast<unsigned int>(i));
        String s = prefs.getString(key, "");
        if (s.length() == 0) continue;
        WifiProfile& p = cfg.wifiProfiles[cfg.wifiProfileCount++];
        p.ssid = s;
        snprintf(key, sizeof(key), "w%u_p", static_cast<unsigned int>(i));
        p.pass = prefs.getString(key, "");
        snprintf(key, sizeof(key), "w%u_m", static_cast<unsigned int>(i));
        p.masterHost = sanitizeMasterHost(prefs.getString(key, cfg.masterHost));
        snprintf(key, sizeof(key), "w%u_t", static_cast<unsigned int>(i));
        p.masterPort = prefs.getUShort(key, cfg.masterPort);
    }
    cfg.nodeId = prefs.getString("node_id", NODE_ID);
    cfg.nodeName = prefs.getString("node_name", NODE_NAME);
    cfg.oledLabel = prefs.getString("oled_label", OLED_ZONE_LABEL);
    cfg.nodeToken = prefs.getString("node_token", NODE_TOKEN);
    cfg.ipMode = prefs.getString("ip_mode", "dhcp");
    cfg.staticIp = prefs.getString("static_ip", "");
    cfg.gateway = prefs.getString("gateway", "");
    cfg.subnet = prefs.getString("subnet", "255.255.255.0");
    cfg.dns = prefs.getString("dns", "8.8.8.8");
    cfg.staticPending = prefs.getBool("static_pend", false);
    cfg.pairCode = prefs.getString("pair_code", "");
    prefs.end();
    ensurePrimarySlotInProfiles();
}

void saveConfigToNvs() {
    ensurePrimarySlotInProfiles();
    prefs.begin("ptcpa", false);
    prefs.putString("wifi_ssid", cfg.wifiSsid);
    prefs.putString("wifi_pass", cfg.wifiPass);
    prefs.putString("master_host", cfg.masterHost);
    prefs.putUShort("master_port", cfg.masterPort);
    prefs.putString("wifi_mode", cfg.wifiMode);
    prefs.putString("pref_ssid", cfg.preferredSsid);
    prefs.putUChar("w_cnt", cfg.wifiProfileCount);
    for (uint8_t i = 0; i < kMaxWifiProfiles; ++i) {
        char key[8];
        if (i < cfg.wifiProfileCount) {
            snprintf(key, sizeof(key), "w%u_s", static_cast<unsigned int>(i));
            prefs.putString(key, cfg.wifiProfiles[i].ssid);
            snprintf(key, sizeof(key), "w%u_p", static_cast<unsigned int>(i));
            prefs.putString(key, cfg.wifiProfiles[i].pass);
            snprintf(key, sizeof(key), "w%u_m", static_cast<unsigned int>(i));
            prefs.putString(key, cfg.wifiProfiles[i].masterHost);
            snprintf(key, sizeof(key), "w%u_t", static_cast<unsigned int>(i));
            prefs.putUShort(key, cfg.wifiProfiles[i].masterPort);
        } else {
            snprintf(key, sizeof(key), "w%u_s", static_cast<unsigned int>(i));
            prefs.remove(key);
            snprintf(key, sizeof(key), "w%u_p", static_cast<unsigned int>(i));
            prefs.remove(key);
            snprintf(key, sizeof(key), "w%u_m", static_cast<unsigned int>(i));
            prefs.remove(key);
            snprintf(key, sizeof(key), "w%u_t", static_cast<unsigned int>(i));
            prefs.remove(key);
        }
    }
    prefs.putString("node_id", cfg.nodeId);
    prefs.putString("node_name", cfg.nodeName);
    prefs.putString("oled_label", cfg.oledLabel);
    prefs.putString("node_token", cfg.nodeToken);
    prefs.putString("ip_mode", cfg.ipMode);
    prefs.putString("static_ip", cfg.staticIp);
    prefs.putString("gateway", cfg.gateway);
    prefs.putString("subnet", cfg.subnet);
    prefs.putString("dns", cfg.dns);
    prefs.putBool("static_pend", cfg.staticPending);
    prefs.putString("pair_code", cfg.pairCode);
    prefs.end();
}

void appendWifiProfilesSummary(JsonDocument& doc) {
    doc["wifi_mode"] = cfg.wifiMode;
    doc["preferred_ssid"] = cfg.preferredSsid;
    doc["active_ssid"] = (WiFi.status() == WL_CONNECTED && activeConnectedSsid.length() > 0)
        ? activeConnectedSsid
        : cfg.wifiSsid;
    JsonArray arr = doc["wifi_profiles"].to<JsonArray>();
    for (uint8_t i = 0; i < cfg.wifiProfileCount; ++i) {
        JsonObject pObj = arr.add<JsonObject>();
        pObj["ssid"] = cfg.wifiProfiles[i].ssid;
        pObj["master_host"] = cfg.wifiProfiles[i].masterHost;
        pObj["master_port"] = cfg.wifiProfiles[i].masterPort;
        pObj["has_pass"] = cfg.wifiProfiles[i].pass.length() > 0;
    }
}

void updateCachedIp() {
    if (WiFi.status() == WL_CONNECTED) {
        const IPAddress ip = WiFi.localIP();
        snprintf(cachedIpStr, sizeof(cachedIpStr), "%u.%u.%u.%u", ip[0], ip[1], ip[2], ip[3]);
    } else {
        strcpy(cachedIpStr, "0.0.0.0");
    }
}

void setLowPowerMode(bool lowPower) {
    WiFi.setSleep(lowPower ? WIFI_PS_MIN_MODEM : WIFI_PS_NONE);
}

const char* stateToProtocolName(NodeState st) {
    switch (st) {
        case NodeState::PRE_WARM:  return "PRE_WARMING";
        case NodeState::STREAMING: return "BROADCASTING";
        case NodeState::COOLDOWN:  return "COOLDOWN";
        default:                   return "STANDBY";
    }
}

OledMode stateToOledMode(NodeState st) {
    switch (st) {
        case NodeState::WIFI_CONNECT: return OledMode::WIFI_CONNECT;
        case NodeState::WS_CONNECT:   return OledMode::WS_CONNECT;
        case NodeState::STANDBY:      return OledMode::READY;
        case NodeState::PRE_WARM:     return OledMode::PRE_WARM;
        case NodeState::STREAMING:    return OledMode::PLAYING;
        case NodeState::COOLDOWN:     return OledMode::COOLDOWN;
        default:                      return OledMode::BOOT;
    }
}

uint32_t wifiDisconnectedSinceMs = 0;
bool softApActive = false;
volatile uint8_t lastWifiDisconnectReason = 0;
bool wifiEventRegistered = false;
uint8_t wifiRetryCount = 0;

void onWiFiEvent(WiFiEvent_t event, WiFiEventInfo_t info) {
    if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) {
        lastWifiDisconnectReason = info.wifi_sta_disconnected.reason;
        Serial.printf("[WIFI] Disconnected (reason=%u)\n", static_cast<unsigned int>(lastWifiDisconnectReason));
    } else if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
        lastWifiDisconnectReason = 0;
        Serial.printf("[WIFI] Got IP: %s (RSSI=%d dBm, Ch=%d)\n",
                      WiFi.localIP().toString().c_str(), WiFi.RSSI(), WiFi.channel());
    }
}

void refreshOled(bool force = false, const char* alertText = nullptr) {
    const uint32_t now = millis();
    const uint32_t minIntervalMs = (nodeState == NodeState::STANDBY) ? 1000UL : 500UL;
    if (!force && !alertText && (now - lastOledRefreshMs) < minIntervalMs) {
        return;
    }
    lastOledRefreshMs = now;

    const bool wifiOk = (WiFi.status() == WL_CONNECTED);
    if (wifiOk) {
        if (strcmp(cachedIpStr, "0.0.0.0") == 0) {
            updateCachedIp();
        }
    } else {
        strcpy(cachedIpStr, "0.0.0.0");
    }

    OledViewModel vm;
    vm.mode = alertText ? OledMode::ALERT : stateToOledMode(nodeState);
    vm.zoneLabel = cfg.oledLabel.c_str();
    vm.wifiSsid = cfg.wifiSsid.c_str();
    if (wifiOk) {
        vm.localIp = cachedIpStr;
    } else if (softApActive) {
        vm.localIp = "192.168.4.1";
    } else if (cfg.ipMode == "static" && cfg.staticIp.length() > 0) {
        vm.localIp = cfg.staticIp.c_str();
    } else {
        vm.localIp = "WAIT DHCP";
    }
    vm.masterHost = cfg.masterHost.c_str();
    vm.masterPort = cfg.masterPort;
    vm.masterTls = masterUsesTls();
    vm.wifiConnected = wifiOk;
    vm.wsConnected = wsConnected;
    vm.rssi = wifiOk ? WiFi.RSSI() : 0;
    vm.relayOn = relay.isOn();
    vm.volume = audio.getVolume();
    vm.cpuTempC = cachedCpuTempC;
    vm.uptimeSec = now / 1000UL;
    vm.alertText = alertText;

    const uint32_t elapsedSec = (now - stateEnteredMs) / 1000UL;
    if (nodeState == NodeState::PRE_WARM) {
        vm.countdownTotalSec = currentPrewarmSec;
        vm.countdownSec = (elapsedSec < currentPrewarmSec) ? static_cast<uint16_t>(currentPrewarmSec - elapsedSec) : 0;
    } else if (nodeState == NodeState::COOLDOWN) {
        vm.countdownTotalSec = currentCooldownSec;
        vm.countdownSec = (elapsedSec < currentCooldownSec) ? static_cast<uint16_t>(currentCooldownSec - elapsedSec) : 0;
    }

    oled.render(vm, force || alertText != nullptr);
}

void sendJsonEvent(const JsonDocument& doc) {
    if (!wsConnected) {
        return;
    }
    String out;
    serializeJson(doc, out);
    ws.sendTXT(out);
}

void sendRegister() {
    updateCachedIp();
    JsonDocument doc;
    doc["event"] = "register";
    doc["name"] = cfg.nodeName;
    doc["gpio_pin"] = String("GPIO") + String(RELAY_PIN);
    doc["ip"] = cachedIpStr;
    doc["mac"] = WiFi.macAddress();
    doc["ip_mode"] = cfg.ipMode;
    doc["app_version"] = String("esp32c3-") + kFwVersion;
    doc["fw_version"] = FW_VERSION;
    doc["cached_hashes"].to<JsonArray>();
    sendJsonEvent(doc);
}

void sendHeartbeat() {
    cachedCpuTempC = roundf(temperatureRead() * 10.0f) / 10.0f;
    updateCachedIp();
    JsonDocument doc;
    doc["event"] = "heartbeat";
    doc["state"] = stateToProtocolName(nodeState);
    doc["relay"] = relay.isOn() ? 1 : 0;
    doc["cpu_temp"] = cachedCpuTempC;
    doc["disk_free_mb"] = static_cast<int>(ESP.getFreeHeap() / 1024UL);
    doc["ip"] = cachedIpStr;
    doc["rssi"] = (WiFi.status() == WL_CONNECTED) ? WiFi.RSSI() : 0;
    doc["ip_mode"] = cfg.ipMode;
    doc["volume"] = audio.getVolume();
    doc["fw_version"] = FW_VERSION;
    sendJsonEvent(doc);
    lastHeartbeatMs = millis();
}

void sendSimpleEvent(const char* eventName, const String& jobId = "", const char* detail = nullptr) {
    JsonDocument doc;
    doc["event"] = eventName;
    if (jobId.length() > 0) {
        doc["job_id"] = jobId;
    }
    if (detail != nullptr) {
        doc["detail"] = detail;
    }
    doc["epoch"] = lastEmergencyEpoch;
    sendJsonEvent(doc);
}

void applyConfigPatch(const JsonDocument& doc, bool isNetworkPatch) {
    bool hostPatched = false;
    bool portPatched = false;
    if (doc["wifi_ssid"].is<const char*>()) {
        const String v = String(doc["wifi_ssid"].as<const char*>());
        if (v.length() > 0) cfg.wifiSsid = v;
    }
    if (doc["wifi_pass"].is<const char*>()) {
        const String wp = String(doc["wifi_pass"].as<const char*>());
        if (isValidWpaPassword(wp)) {
            cfg.wifiPass = wp;
        } else {
            Serial.printf("[WIFI] Ignored invalid WPA2 password (<8 chars, len=%u)\n", static_cast<unsigned int>(wp.length()));
        }
    }
    if (doc["master_host"].is<const char*>()) {
        const String v = sanitizeMasterHost(String(doc["master_host"].as<const char*>()));
        if (v.length() > 0 && v != "192.168.100.254") {
            cfg.masterHost = v;
            hostPatched = true;
        }
    }
    if (doc["master_port"].is<int>()) {
        const int p = doc["master_port"].as<int>();
        if (p > 0 && p <= 65535) {
            cfg.masterPort = static_cast<uint16_t>(p);
            portPatched = true;
        }
    }
    if ((hostPatched || portPatched) && !doc["wifi_profiles"].is<JsonArrayConst>()) {
        // The remembered Wi-Fi slot overrides cfg.masterHost on every connect, so it must follow the new Master
        const String slotSsid = (doc["wifi_ssid"].is<const char*>() || activeConnectedSsid.length() == 0)
            ? cfg.wifiSsid
            : activeConnectedSsid;
        for (uint8_t i = 0; i < cfg.wifiProfileCount; ++i) {
            if (cfg.wifiProfiles[i].ssid != slotSsid) continue;
            if (hostPatched) cfg.wifiProfiles[i].masterHost = cfg.masterHost;
            if (portPatched) cfg.wifiProfiles[i].masterPort = cfg.masterPort;
        }
    }
    if (doc["wifi_mode"].is<const char*>()) {
        String wm = String(doc["wifi_mode"].as<const char*>());
        wm.toLowerCase();
        if (wm == "auto" || wm == "manual") cfg.wifiMode = wm;
    }
    if (doc["preferred_ssid"].is<const char*>()) {
        cfg.preferredSsid = String(doc["preferred_ssid"].as<const char*>());
        cfg.preferredSsid.trim();
    }
    if (doc["wifi_profiles"].is<JsonArrayConst>()) {
        JsonArrayConst arr = doc["wifi_profiles"].as<JsonArrayConst>();
        WifiProfile nextList[kMaxWifiProfiles];
        uint8_t nextCnt = 0;
        for (JsonObjectConst item : arr) {
            if (nextCnt >= kMaxWifiProfiles) break;
            String s = String(item["ssid"] | "");
            s.trim();
            if (s.length() == 0) continue;
            // Keep existing password if caller omitted "pass" when updating metadata/mode
            String p = "";
            bool hasPassKey = item["pass"].is<const char*>() || item["wifi_pass"].is<const char*>();
            if (item["pass"].is<const char*>()) p = String(item["pass"].as<const char*>());
            else if (item["wifi_pass"].is<const char*>()) p = String(item["wifi_pass"].as<const char*>());
            if (!hasPassKey || p.length() == 0) {
                for (uint8_t j = 0; j < cfg.wifiProfileCount; ++j) {
                    if (cfg.wifiProfiles[j].ssid == s) {
                        p = cfg.wifiProfiles[j].pass;
                        break;
                    }
                }
                if (p.length() == 0 && s == cfg.wifiSsid) p = cfg.wifiPass;
            } else if (!isValidWpaPassword(p)) {
                Serial.printf("[WIFI] Skipped invalid WPA2 password for slot %s\n", s.c_str());
                continue;
            }
            String mh = sanitizeMasterHost(String(item["master_host"] | cfg.masterHost.c_str()));
            if (mh == "192.168.100.254") continue;
            if (mh.length() == 0) mh = cfg.masterHost;
            uint16_t mp = cfg.masterPort;
            if (item["master_port"].is<int>()) {
                const int rawP = item["master_port"].as<int>();
                if (rawP > 0 && rawP <= 65535) mp = static_cast<uint16_t>(rawP);
            }
            nextList[nextCnt].ssid = s;
            nextList[nextCnt].pass = p;
            nextList[nextCnt].masterHost = mh;
            nextList[nextCnt].masterPort = mp;
            nextCnt++;
        }
        if (nextCnt > 0) {
            cfg.wifiProfileCount = nextCnt;
            for (uint8_t i = 0; i < nextCnt; ++i) cfg.wifiProfiles[i] = nextList[i];
            // Keep primary legacy fields aligned with slot 0
            cfg.wifiSsid = cfg.wifiProfiles[0].ssid;
            cfg.wifiPass = cfg.wifiProfiles[0].pass;
            cfg.masterHost = cfg.wifiProfiles[0].masterHost;
            cfg.masterPort = cfg.wifiProfiles[0].masterPort;
        }
    }
    if (doc["node_id"].is<const char*>()) {
        const String v = String(doc["node_id"].as<const char*>());
        if (v.length() > 0) cfg.nodeId = v;
    }
    if (doc["node_name"].is<const char*>()) {
        const String v = String(doc["node_name"].as<const char*>());
        if (v.length() > 0) cfg.nodeName = v;
    }
    if (doc["oled_label"].is<const char*>()) {
        const String v = String(doc["oled_label"].as<const char*>());
        if (v.length() > 0) cfg.oledLabel = v;
    }
    if (doc["pair_code"].is<const char*>()) {
        cfg.pairCode = String(doc["pair_code"].as<const char*>());
    }
    if (doc["node_token"].is<const char*>()) {
        const String v = String(doc["node_token"].as<const char*>());
        if (v.length() > 0) cfg.nodeToken = v;
    }
    if (isNetworkPatch || doc["ip_mode"].is<const char*>()) {
        const String mode = String(doc["ip_mode"] | cfg.ipMode.c_str());
        if (mode == "static" || mode == "dhcp") {
            cfg.ipMode = mode;
        }
        if (doc["static_ip"].is<const char*>()) {
            const String v = String(doc["static_ip"].as<const char*>());
            if (cfg.ipMode == "dhcp" || v.length() > 0) cfg.staticIp = v;
        }
        if (doc["gateway"].is<const char*>()) {
            const String v = String(doc["gateway"].as<const char*>());
            if (v.length() > 0) cfg.gateway = v;
        }
        if (doc["subnet"].is<const char*>()) {
            const String v = String(doc["subnet"].as<const char*>());
            if (v.length() > 0) cfg.subnet = v;
        }
        if (doc["dns"].is<const char*>()) {
            const String v = String(doc["dns"].as<const char*>());
            if (v.length() > 0) cfg.dns = v;
        }
        if (cfg.ipMode == "static") {
            IPAddress parsedStatic;
            const bool validIp = cfg.staticIp.length() > 0 && parsedStatic.fromString(cfg.staticIp);
            const bool forbiddenIp = (cfg.staticIp == "192.168.100.254") || (cfg.staticIp == cfg.masterHost);
            if (!validIp || forbiddenIp) {
                Serial.printf("[NET] Rejected unsafe/invalid static IP '%s' -> falling back to DHCP\n", cfg.staticIp.c_str());
                cfg.ipMode = "dhcp";
                cfg.staticIp = "";
            }
        }
        cfg.staticPending = (cfg.ipMode == "static");
    }
    saveConfigToNvs();
}

void triggerEmergencyStop(int64_t epoch) {
    if (epoch > lastEmergencyEpoch) {
        lastEmergencyEpoch = epoch;
    }
    abortRequested = true;
    pendingJob.valid = false;
    nextPendingJob.valid = false;
    activeJob.valid = false;
    relay.forceOff();
    nodeState = wsConnected ? NodeState::STANDBY : NodeState::WS_CONNECT;
    stateEnteredMs = millis();
    refreshOled(true, "STOP!");
    sendSimpleEvent("stopped");
    sendHeartbeat();
    Serial.printf("[NODE] EMERGENCY STOP (epoch=%lld)\n", static_cast<long long>(lastEmergencyEpoch));
}

void handleIncomingCommand(const uint8_t* payload, size_t length) {
    JsonDocument doc;
    const DeserializationError err = deserializeJson(doc, payload, length);
    if (err) {
        Serial.printf("[WS] JSON parse error: %s\n", err.c_str());
        return;
    }

    const char* cmd = doc["cmd"] | "";
    if (strcmp(cmd, "emergency_stop") == 0) {
        const int64_t epoch = doc["epoch"] | (lastEmergencyEpoch + 1);
        triggerEmergencyStop(epoch);
        return;
    }

    if (strcmp(cmd, "relay_manual") == 0) {
        const int stateVal = doc["state"] | 0;
        relay.set(stateVal != 0, true);
        refreshOled(true);
        sendHeartbeat();
        Serial.printf("[NODE] Manual relay -> %s\n", stateVal ? "ON" : "OFF");
        return;
    }

    if (strcmp(cmd, "set_volume") == 0) {
        const int vol = doc["volume"] | DEFAULT_VOLUME;
        audio.setVolume(vol);
        refreshOled(true);
        sendHeartbeat();
        Serial.printf("[NODE] Volume -> %d%%\n", audio.getVolume());
        return;
    }

    if (strcmp(cmd, "set_wifi_mode") == 0) {
        applyConfigPatch(doc, false);
        sendSimpleEvent("wifi_mode_applied", "", cfg.wifiMode.c_str());
        refreshOled(true, cfg.wifiMode == "manual" ? "WIFI PIN" : "WIFI AUTO");
        wifiReconnectRequested = true;
        return;
    }

    if (strcmp(cmd, "update_config") == 0 || strcmp(cmd, "update_network") == 0) {
        const bool noReboot = doc["no_reboot"] | false;
        applyConfigPatch(doc, strcmp(cmd, "update_network") == 0);
        sendSimpleEvent("config_applied", "", cfg.ipMode.c_str());
        if (noReboot && strcmp(cmd, "update_config") == 0) {
            refreshOled(true);
            sendHeartbeat();
            return;
        }
        refreshOled(true, "REBOOT");
        delay(400);
        ESP.restart();
        return;
    }

    if (strcmp(cmd, "self_test") == 0) {
        if (nodeState != NodeState::STANDBY) {
            Serial.printf("[NODE] Rejected self_test while busy (state=%s)\n", stateToProtocolName(nodeState));
            sendSimpleEvent("self_test_rejected", "", "Node busy: self_test rejected");
            sendHeartbeat();
            return;
        }
        const bool wasManualOn = relay.isManual() && relay.isOn();
        refreshOled(true, "TEST..");
        relay.set(true, wasManualOn);
        sendHeartbeat();
        const uint32_t tTest = millis();
        while ((millis() - tTest) < 1500UL && !abortRequested) {
            ws.loop();
            delay(15);
        }
        if (abortRequested || !wasManualOn) {
            relay.forceOff();
        } else {
            relay.set(true, true);
        }
        sendHeartbeat();
        refreshOled(true);
        return;
    }

    if (strcmp(cmd, "reboot") == 0) {
        refreshOled(true, "REBOOT");
        delay(300);
        ESP.restart();
        return;
    }

    if (strcmp(cmd, "factory_reset") == 0) {
        prefs.begin("ptcpa", false);
        prefs.clear();
        prefs.end();
        refreshOled(true, "RESET");
        delay(400);
        ESP.restart();
        return;
    }

    if (strcmp(cmd, "play_now") == 0) {
        const int64_t epoch = doc["epoch"] | 0;
        if (epoch < lastEmergencyEpoch) {
            Serial.printf("[NODE] Ignored stale play_now (epoch=%lld < %lld)\n",
                          static_cast<long long>(epoch), static_cast<long long>(lastEmergencyEpoch));
            return;
        }
        PlayJob job;
        job.valid = true;
        job.jobId = String(doc["job_id"] | "");
        job.sha256 = String(doc["sha256"] | "");
        job.audioUrl = String(doc["audio_url"] | "");
        if (job.audioUrl.length() == 0 && job.sha256.length() == 64) {
            job.audioUrl = "/api/nodes/audio/" + job.sha256;
        }
        job.epoch = epoch;
        const int pw = doc["prewarm_sec"] | static_cast<int>(PRE_WARM_SEC);
        const int cd = doc["cooldown_sec"] | static_cast<int>(COOLDOWN_SEC);
        job.prewarmSec = static_cast<uint16_t>(constrain(pw, 0, 180));
        job.cooldownSec = static_cast<uint16_t>(constrain(cd, 0, 180));

        if (job.audioUrl.length() == 0) {
            sendSimpleEvent("error", job.jobId, "Missing audio_url");
            return;
        }

        // Anti-collision deduplication: ignore duplicate job_id already playing or queued
        if (job.jobId.length() > 0 && (
                (activeJob.valid && activeJob.jobId == job.jobId) ||
                (pendingJob.valid && pendingJob.jobId == job.jobId) ||
                (nextPendingJob.valid && nextPendingJob.jobId == job.jobId) ||
                (lastCompletedJobId == job.jobId)
            )) {
            Serial.printf("[NODE] Ignored duplicate job_id %s\n", job.jobId.c_str());
            sendSimpleEvent("ack", job.jobId);
            return;
        }

        abortRequested = false;
        if (!pendingJob.valid) {
            pendingJob = job;
        } else {
            nextPendingJob = job;
        }
        sendSimpleEvent("ack", job.jobId);
        Serial.printf("[NODE] Queued job %s -> %s\n", job.jobId.c_str(), job.audioUrl.c_str());
        return;
    }

    if (strcmp(cmd, "time_sync") == 0 || strcmp(cmd, "heartbeat_ack") == 0) {
        return;
    }
}

void onWebSocketEvent(WStype_t type, uint8_t* payload, size_t length) {
    switch (type) {
        case WStype_CONNECTED:
            wsConnected = true;
            if (cfg.staticPending) {
                // Static IP verified working with Master -> commit permanently
                cfg.staticPending = false;
                saveConfigToNvs();
                Serial.println("[NET] Static IP committed after Master connection");
            }
            if (nodeState == NodeState::WS_CONNECT || nodeState == NodeState::WIFI_CONNECT) {
                nodeState = NodeState::STANDBY;
                stateEnteredMs = millis();
            }
            Serial.println("[WS] Connected to Orange Pi Master");
            sendRegister();
            sendHeartbeat();
            refreshOled(true);
            break;

        case WStype_DISCONNECTED:
            wsConnected = false;
            if (nodeState == NodeState::PRE_WARM) {
                activeJob.valid = false;
                if (!relay.isManual()) {
                    relay.forceOff();
                }
                setLowPowerMode(true);
                nodeState = (WiFi.status() == WL_CONNECTED) ? NodeState::WS_CONNECT : NodeState::WIFI_CONNECT;
                stateEnteredMs = millis();
            } else {
                if (nodeState != NodeState::STREAMING && !relay.isManual()) {
                    relay.forceOff();
                }
                if (WiFi.status() == WL_CONNECTED && nodeState == NodeState::STANDBY) {
                    nodeState = NodeState::WS_CONNECT;
                }
            }
            Serial.println("[WS] Disconnected from Master");
            refreshOled(true);
            break;

        case WStype_TEXT:
            handleIncomingCommand(payload, length);
            break;

        default:
            break;
    }
}

void startWebSocketClient() {
    const String wsPath = String("/ws/node/") + cfg.nodeId;
    const String extraHeaders = String("x-node-token: ") + cfg.nodeToken;
    const bool useTls = masterUsesTls();

    ws.onEvent(onWebSocketEvent);
    ws.setExtraHeaders(extraHeaders.c_str());
    ws.setReconnectInterval(5000);
    ws.enableHeartbeat(15000, 5000, 2);
    lastWsMasterHost = cfg.masterHost;
    lastWsMasterPort = cfg.masterPort;
    if (useTls) {
        ws.beginSSL(cfg.masterHost.c_str(), cfg.masterPort, wsPath.c_str());
        Serial.printf("[WS] Connecting to wss://%s:%u%s\n",
                      cfg.masterHost.c_str(), cfg.masterPort, wsPath.c_str());
    } else {
        ws.begin(cfg.masterHost.c_str(), cfg.masterPort, wsPath.c_str());
        Serial.printf("[WS] Connecting to ws://%s:%u%s\n",
                      cfg.masterHost.c_str(), cfg.masterPort, wsPath.c_str());
    }
}

String buildSoftApPassword(const String& macSuffix) {
    if (isPaired() && cfg.nodeToken.length() >= 8) {
        return cfg.nodeToken.substring(cfg.nodeToken.length() - 8);
    }
    return String("PTC-") + macSuffix;
}

void startFallbackSoftAp() {
    if (softApActive) return;
    String mac = WiFi.macAddress();
    mac.replace(":", "");
    String suffix = mac.length() >= 4 ? mac.substring(mac.length() - 4) : "0001";
    String apName = String("PTC-Speaker-") + suffix;
    String apPass = buildSoftApPassword(suffix);
    WiFi.mode(WIFI_AP_STA);
    WiFi.softAP(apName.c_str(), apPass.c_str());
    softApActive = true;
    if (!infoServerStarted) {
        infoServer.begin();
        infoServerStarted = true;
    }
    Serial.printf("[AP] Fallback SoftAP started: %s (http://192.168.4.1:8081/)\n", apName.c_str());
    refreshOled(true, "AP:4.1");
}

void stopFallbackSoftAp() {
    if (!softApActive) return;
    WiFi.softAPdisconnect(true);
    WiFi.mode(WIFI_STA);
    softApActive = false;
    Serial.println("[AP] Fallback SoftAP stopped (WiFi connected)");
}

void ensureWiFiConnected() {
    if (!wifiEventRegistered) {
        wifiEventRegistered = true;
        WiFi.onEvent(onWiFiEvent);
    }
    if (WiFi.status() == WL_CONNECTED) {
        wifiDisconnectedSinceMs = 0;
        if (softApActive) stopFallbackSoftAp();
        return;
    }
    if (!hasWifiSettings()) {
        startFallbackSoftAp();  // brand-new board: open the setup page at once
        return;
    }
    const uint32_t now = millis();
    if (wifiDisconnectedSinceMs == 0) {
        wifiDisconnectedSinceMs = now;
    }
    if (!softApActive && (now - wifiDisconnectedSinceMs) >= 60000UL) {
        startFallbackSoftAp();
    }
    if (lastWifiAttemptMs == 0 || (now - lastWifiAttemptMs) >= 15000UL) {
        const bool isRetry = (lastWifiAttemptMs != 0);
        lastWifiAttemptMs = now;
        static const wifi_power_t kTxPowers[] = {
            WIFI_POWER_15dBm,
            WIFI_POWER_19_5dBm,
            WIFI_POWER_11dBm,
            WIFI_POWER_8_5dBm,
        };
        const wifi_power_t txPwr = kTxPowers[wifiRetryCount % 4];
        wifiRetryCount++;
        Serial.printf("[WIFI] Connecting to %s (mode=%s, attempt=%u, tx=%d, last_reason=%u)...\n",
                      cfg.wifiSsid.c_str(), cfg.ipMode.c_str(),
                      static_cast<unsigned int>(wifiRetryCount), static_cast<int>(txPwr),
                      static_cast<unsigned int>(lastWifiDisconnectReason));
        if (isRetry) {
            WiFi.disconnect(false, false);
            delay(250);
        }
        WiFi.persistent(false);
        WiFi.mode(softApActive ? WIFI_AP_STA : WIFI_STA);
        WiFi.setAutoReconnect(true);
        WiFi.setMinSecurity(WIFI_AUTH_WPA_PSK);
        WiFi.setScanMethod(WIFI_ALL_CHANNEL_SCAN);
        WiFi.setSortMethod(WIFI_CONNECT_AP_BY_SIGNAL);
        esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW20);
        setLowPowerMode(false);  // Keep radio awake during association & DHCP on busy 802.11ax APs
        if (cfg.ipMode == "static" && cfg.staticIp.length() > 0 && cfg.gateway.length() > 0) {
            IPAddress ip, gw, sn, d;
            if (ip.fromString(cfg.staticIp) && gw.fromString(cfg.gateway) && sn.fromString(cfg.subnet)) {
                d.fromString(cfg.dns.length() > 0 ? cfg.dns : "8.8.8.8");
                WiFi.config(ip, gw, sn, d);
            }
        }
        // Scan explicitly and pick best AP across remembered Wi-Fi profiles (auto = strongest RSSI, manual = pin preferredSsid with 3-attempt safe fallback)
        ensurePrimarySlotInProfiles();
        const int nFound = WiFi.scanNetworks(false, false, false, 300);
        int chosenSlot = -1;
        int bestApIdx = -1;
        int bestRssi = -999;

        const bool wantManualPin = (cfg.wifiMode == "manual" && cfg.preferredSsid.length() > 0);
        if (wantManualPin) {
            for (uint8_t s = 0; s < cfg.wifiProfileCount; ++s) {
                if (cfg.wifiProfiles[s].ssid != cfg.preferredSsid) continue;
                for (int i = 0; i < nFound; ++i) {
                    if (WiFi.SSID(i) == cfg.wifiProfiles[s].ssid && WiFi.RSSI(i) > bestRssi) {
                        bestRssi = WiFi.RSSI(i);
                        bestApIdx = i;
                        chosenSlot = static_cast<int>(s);
                    }
                }
                break;
            }
        }
        // In AUTO mode, OR in MANUAL mode after 3 failed attempts when pinned AP is absent -> safe fallback to strongest remembered slot
        if (chosenSlot < 0 && (!wantManualPin || wifiRetryCount > 3)) {
            for (uint8_t s = 0; s < cfg.wifiProfileCount; ++s) {
                for (int i = 0; i < nFound; ++i) {
                    if (WiFi.SSID(i) == cfg.wifiProfiles[s].ssid && WiFi.RSSI(i) > bestRssi) {
                        bestRssi = WiFi.RSSI(i);
                        bestApIdx = i;
                        chosenSlot = static_cast<int>(s);
                    }
                }
            }
        }

        String targetSsid = cfg.wifiSsid;
        String targetPass = cfg.wifiPass;
        if (chosenSlot >= 0) {
            targetSsid = cfg.wifiProfiles[chosenSlot].ssid;
            targetPass = cfg.wifiProfiles[chosenSlot].pass;
            if (cfg.wifiProfiles[chosenSlot].masterHost.length() > 0) {
                cfg.masterHost = cfg.wifiProfiles[chosenSlot].masterHost;
                cfg.masterPort = cfg.wifiProfiles[chosenSlot].masterPort;
            }
        } else if (wantManualPin) {
            for (uint8_t s = 0; s < cfg.wifiProfileCount; ++s) {
                if (cfg.wifiProfiles[s].ssid == cfg.preferredSsid) {
                    targetSsid = cfg.wifiProfiles[s].ssid;
                    targetPass = cfg.wifiProfiles[s].pass;
                    if (cfg.wifiProfiles[s].masterHost.length() > 0) {
                        cfg.masterHost = cfg.wifiProfiles[s].masterHost;
                        cfg.masterPort = cfg.wifiProfiles[s].masterPort;
                    }
                    break;
                }
            }
        }
        activeConnectedSsid = targetSsid;

        if (bestApIdx >= 0) {
            const int32_t bestCh = WiFi.channel(bestApIdx);
            uint8_t bestBssid[6];
            memcpy(bestBssid, WiFi.BSSID(bestApIdx), 6);
            Serial.printf("[WIFI] Matched (%s) %s -> Master %s:%u (ch=%d rssi=%d dBm)\n",
                          cfg.wifiMode.c_str(), targetSsid.c_str(), cfg.masterHost.c_str(),
                          cfg.masterPort, static_cast<int>(bestCh), bestRssi);
            WiFi.scanDelete();
            WiFi.begin(targetSsid.c_str(), targetPass.c_str(), bestCh, bestBssid, true);
        } else {
            WiFi.scanDelete();
            Serial.printf("[WIFI] Direct connect (%s) %s -> Master %s:%u\n",
                          cfg.wifiMode.c_str(), targetSsid.c_str(), cfg.masterHost.c_str(), cfg.masterPort);
            WiFi.begin(targetSsid.c_str(), targetPass.c_str());
        }
        WiFi.setTxPower(txPwr);
    }
}

void handleSerialProvisioning() {
    while (Serial.available() > 0) {
        const char ch = static_cast<char>(Serial.read());
        if (ch == '\r') continue;
        if (ch != '\n') {
            if (serialRxLine.length() < 1536) serialRxLine += ch;
            continue;
        }
        String line = serialRxLine;
        serialRxLine = "";
        line.trim();
        if (!line.startsWith("{")) continue;

        JsonDocument doc;
        if (deserializeJson(doc, line) != DeserializationError::Ok) continue;
        const char* cmd = doc["cmd"] | "";
        if (strcmp(cmd, "ping") == 0) {
            Serial.printf("{\"ok\":true,\"pong\":true,\"node_id\":\"%s\",\"version\":\"%s\"}\n",
                          cfg.nodeId.c_str(), kFwVersion);
        } else if (strcmp(cmd, "get_info") == 0) {
            updateCachedIp();
            JsonDocument out;
            out["ok"] = true;
            out["node_id"] = cfg.nodeId;
            out["node_name"] = cfg.nodeName;
            out["ip"] = cachedIpStr;
            out["ip_mode"] = cfg.ipMode;
            out["master_host"] = cfg.masterHost;
            out["master_port"] = cfg.masterPort;
            out["wifi_ssid"] = cfg.wifiSsid;
            out["mac"] = WiFi.macAddress();
            out["version"] = kFwVersion;
            out["ws_connected"] = wsConnected;
            out["wifi_reason"] = static_cast<int>(lastWifiDisconnectReason);
            out["rssi"] = WiFi.RSSI();
            out["pass_len"] = static_cast<int>(cfg.wifiPass.length());
            appendWifiProfilesSummary(out);
            serializeJson(out, Serial);
            Serial.println();
        } else if (strcmp(cmd, "play_now") == 0) {
            // Same path as a real announcement, so a silent board can be checked over USB
            handleIncomingCommand(reinterpret_cast<const uint8_t*>(line.c_str()), line.length());
        } else if (strcmp(cmd, "tone") == 0 && nodeState == NodeState::STANDBY) {
            const uint32_t rate = constrain(doc["rate"] | 44100, 16000, 48000);
            const uint32_t hz = constrain(doc["hz"] | 440, 100, 4000);
            const bool withRelay = doc["relay"] | false;  // Real announcements hold the relay on
            if (withRelay) relay.set(true, false);
            delay(300);
            const bool played = audio.playTone(rate, hz, constrain(doc["ms"] | 1500, 100, 4000));
            if (withRelay) relay.forceOff();
            Serial.printf("{\"ok\":%s,\"tone\":%lu}\n", played ? "true" : "false", static_cast<unsigned long>(rate));
        } else if (strcmp(cmd, "scan_wifi") == 0) {
            const int n = WiFi.scanNetworks(false, false, false, 300);
            JsonDocument out;
            out["ok"] = true;
            out["count"] = n;
            JsonArray arr = out["aps"].to<JsonArray>();
            const int cap = n > 12 ? 12 : n;
            for (int i = 0; i < cap; ++i) {
                JsonObject ap = arr.add<JsonObject>();
                ap["ssid"] = WiFi.SSID(i);
                ap["rssi"] = WiFi.RSSI(i);
                ap["ch"] = WiFi.channel(i);
                ap["auth"] = static_cast<int>(WiFi.encryptionType(i));
            }
            WiFi.scanDelete();
            serializeJson(out, Serial);
            Serial.println();
        } else if (strcmp(cmd, "set_wifi_mode") == 0) {
            applyConfigPatch(doc, false);
            Serial.printf("{\"ok\":true,\"wifi_mode\":\"%s\",\"preferred_ssid\":\"%s\",\"reconnecting\":true}\n",
                          cfg.wifiMode.c_str(), cfg.preferredSsid.c_str());
            wifiReconnectRequested = true;
        } else if (strcmp(cmd, "provision") == 0) {
            applyConfigPatch(doc, true);
            Serial.println("{\"ok\":true,\"provisioned\":true,\"rebooting\":true}");
            delay(300);
            ESP.restart();
        }
    }
}


void handleLocalInfoHttp() {
    if (!infoServerStarted || nodeState == NodeState::STREAMING) {
        return;
    }
    WiFiClient client = infoServer.accept();
    if (!client) {
        return;
    }
    client.setTimeout(350);
    uint32_t t0 = millis();
    String reqLine = "";
    while ((client.connected() || client.available()) && (millis() - t0) < 350UL && reqLine.length() < 256) {
        if (!client.available()) {
            delay(1);
            continue;
        }
        const int c = client.read();
        if (c < 0 || c == '\n') break;
        if (c != '\r') reqLine += static_cast<char>(c);
    }

    // Parse HTTP headers (Content-Length & x-node-token)
    int contentLength = 0;
    String reqToken = "";
    String hdrLine = "";
    uint32_t hdrStart = millis();
    while ((client.connected() || client.available()) && (millis() - hdrStart) < 350UL) {
        if (!client.available()) {
            delay(1);
            continue;
        }
        const int c = client.read();
        if (c < 0) break;
        if (c == '\r') continue;
        if (c == '\n') {
            if (hdrLine.length() == 0) break;
            String lower = hdrLine;
            lower.toLowerCase();
            if (lower.startsWith("content-length:")) {
                contentLength = hdrLine.substring(15).toInt();
            } else if (lower.startsWith("x-node-token:")) {
                reqToken = hdrLine.substring(13);
                reqToken.trim();
            }
            hdrLine = "";
        } else if (hdrLine.length() < 256) {
            hdrLine += static_cast<char>(c);
        }
    }

    // High-speed HTTP Wi-Fi OTA Firmware Update (POST /api/ota with x-node-token)
    if (reqLine.startsWith("POST /api/ota")) {
        if (cfg.nodeToken.length() > 0 && reqToken != cfg.nodeToken) {
            const char* unauth = "{\"ok\":false,\"error\":\"Invalid node token\"}";
            client.printf("HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
                          static_cast<unsigned int>(strlen(unauth)), unauth);
            client.stop();
            return;
        }
        if (contentLength <= 0 || contentLength > 1966080) {
            const char* badLen = "{\"ok\":false,\"error\":\"Invalid firmware Content-Length\"}";
            client.printf("HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
                          static_cast<unsigned int>(strlen(badLen)), badLen);
            client.stop();
            return;
        }
        setLowPowerMode(false);
        relay.forceOff();
        refreshOled(true, "OTA 0%");
        if (!Update.begin(static_cast<size_t>(contentLength))) {
            const char* failBegin = "{\"ok\":false,\"error\":\"Update.begin failed\"}";
            client.printf("HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
                          static_cast<unsigned int>(strlen(failBegin)), failBegin);
            client.stop();
            setLowPowerMode(true);
            return;
        }
        static uint8_t buf[2048];
        size_t written = 0;
        uint32_t lastRxMs = millis();
        int lastPctShown = 0;
        bool writeFailed = false;
        bool invalidMagic = false;
        while (written < static_cast<size_t>(contentLength) && (millis() - lastRxMs) < 15000UL) {
            const int avail = client.available();
            if (avail > 0) {
                const size_t remaining = static_cast<size_t>(contentLength) - written;
                const size_t toRead = min(min(static_cast<size_t>(avail), sizeof(buf)), remaining);
                const int n = client.read(buf, toRead);
                if (n > 0) {
                    if (written == 0 && buf[0] != 0xE9) {
                        invalidMagic = true;
                        writeFailed = true;
                        break;
                    }
                    if (Update.write(buf, static_cast<size_t>(n)) != static_cast<size_t>(n)) {
                        writeFailed = true;
                        break;
                    }
                    written += static_cast<size_t>(n);
                    lastRxMs = millis();
                    const int pct = static_cast<int>((written * 100UL) / static_cast<size_t>(contentLength));
                    if (pct - lastPctShown >= 15 || pct == 100) {
                        lastPctShown = pct;
                        char otaLbl[16];
                        snprintf(otaLbl, sizeof(otaLbl), "OTA %d%%", pct);
                        refreshOled(true, otaLbl);
                    }
                }
            } else if (!client.connected()) {
                break;
            } else {
                delay(1);
            }
        }
        const bool otaOk = (!writeFailed) && (written == static_cast<size_t>(contentLength)) && Update.end(true);
        if (!otaOk) {
            Update.abort();
            const char* failEnd = invalidMagic
                ? "{\"ok\":false,\"error\":\"Invalid ESP32 firmware magic byte (expected 0xE9)\"}"
                : "{\"ok\":false,\"error\":\"OTA write/verify failed\"}";
            const int errCode = invalidMagic ? 400 : 500;
            client.printf("HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
                          errCode, invalidMagic ? "Bad Request" : "Internal Server Error",
                          static_cast<unsigned int>(strlen(failEnd)), failEnd);
            client.stop();
            refreshOled(true, "OTA ERR");
            setLowPowerMode(true);
            return;
        }
        char okBuf[128];
        snprintf(okBuf, sizeof(okBuf), "{\"ok\":true,\"ota\":true,\"bytes\":%u,\"rebooting\":true}",
                 static_cast<unsigned int>(written));
        client.printf("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
                      static_cast<unsigned int>(strlen(okBuf)), okBuf);
        delay(30);
        client.stop();
        refreshOled(true, "OTA OK");
        delay(300);
        ESP.restart();
        return;
    }

    // Emergency LAN Direct Config (allows migrating child board even if old Master is dead)
    if (reqLine.startsWith("POST /api/config")) {
        if (!softApActive && isPaired() && reqToken != cfg.nodeToken) {
            const char* unauth = "{\"ok\":false,\"error\":\"Invalid node token\"}";
            client.printf("HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
                          static_cast<unsigned int>(strlen(unauth)), unauth);
            client.stop();
            return;
        }
        String bodyStr = "";
        const int maxBody = min(contentLength > 0 ? contentLength : 2048, 2048);
        uint32_t bStart = millis();
        while ((client.connected() || client.available()) && static_cast<int>(bodyStr.length()) < maxBody && (millis() - bStart) < 400UL) {
            if (client.available()) {
                bodyStr += static_cast<char>(client.read());
            } else if (contentLength == 0) {
                break;
            } else {
                delay(1);
            }
        }
        JsonDocument patchDoc;
        if (deserializeJson(patchDoc, bodyStr) != DeserializationError::Ok) {
            const char* bad = "{\"ok\":false,\"error\":\"Invalid JSON\"}";
            client.printf("HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
                          static_cast<unsigned int>(strlen(bad)), bad);
            client.stop();
            return;
        }
        const bool isNetPatch = patchDoc["ip_mode"].is<const char*>();
        applyConfigPatch(patchDoc, isNetPatch);
        const char* okBody = "{\"ok\":true,\"applied\":true,\"rebooting\":true}";
        client.printf("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
                      static_cast<unsigned int>(strlen(okBody)), okBody);
        delay(20);
        client.stop();
        refreshOled(true, "REBOOT");
        delay(350);
        ESP.restart();
        return;
    }

    // Serve lightweight Thai HTML Wi-Fi recovery setup page on GET /
    if (reqLine.startsWith("GET / ") || reqLine.startsWith("GET /?")) {
        const size_t htmlLen = strlen(kSoftApSetupHtml);
        client.printf("HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: %u\r\nConnection: close\r\n\r\n",
                      static_cast<unsigned int>(htmlLen));
        client.write(reinterpret_cast<const uint8_t*>(kSoftApSetupHtml), htmlLen);
        client.stop();
        return;
    }

    updateCachedIp();
    JsonDocument out;
    out["node_id"] = cfg.nodeId;
    out["name"] = cfg.nodeName;
    out["oled_label"] = cfg.oledLabel;
    out["wifi_ssid"] = cfg.wifiSsid;
    out["ip"] = cachedIpStr;
    out["ip_mode"] = cfg.ipMode;
    out["static_ip"] = cfg.staticIp;
    out["gateway"] = cfg.gateway;
    out["subnet"] = cfg.subnet;
    out["mac"] = WiFi.macAddress();
    out["master_host"] = cfg.masterHost;
    out["master_port"] = cfg.masterPort;
    out["ws_connected"] = wsConnected;
    out["state"] = stateToProtocolName(nodeState);
    out["relay_on"] = relay.isOn();
    out["volume"] = audio.getVolume();
    out["rssi"] = WiFi.RSSI();
    out["free_heap_kb"] = static_cast<int>(ESP.getFreeHeap() / 1024UL);
    out["version"] = kFwVersion;
    out["fw_version"] = FW_VERSION;
    out["ota_supported"] = true;
    out["paired"] = isPaired();
    appendWifiProfilesSummary(out);

    String body;
    serializeJson(out, body);
    client.printf("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
                  static_cast<unsigned int>(body.length()), body.c_str());
    client.stop();
}

// Trade the one-time code for this board's identity. Returns true while pairing is still pending.
bool handlePairing() {
    if (cfg.pairCode.length() == 0) return false;
    const uint32_t now = millis();
    if (lastPairAttemptMs != 0 && (now - lastPairAttemptMs) < 10000UL) return true;
    refreshOled(true, "PAIRING");
    JsonDocument settings;
    const PairResult result = claimPairing(cfg.masterHost, cfg.masterPort, masterUsesTls(),
                                           cfg.pairCode, WiFi.macAddress(), settings);
    lastPairAttemptMs = millis();
    if (result == PairResult::RETRY) {
        refreshOled(true, "NO MASTER");
        return true;
    }
    cfg.pairCode = "";
    if (result == PairResult::OK) {
        cfg.nodeId = settings["node_id"].as<String>();
        cfg.nodeName = settings["node_name"].as<String>();
        cfg.nodeToken = settings["node_token"].as<String>();
        Serial.printf("[PAIR] Paired as %s\n", cfg.nodeId.c_str());
    } else {
        Serial.println("[PAIR] Code rejected: create a new one on the web page");
        refreshOled(true, "BAD CODE");
        delay(3000);
    }
    saveConfigToNvs();
    return false;
}

void executeStreamingJob() {
    setLowPowerMode(false);
    if (!relay.isOn()) {
        relay.set(true, false);
    }
    nodeState = NodeState::STREAMING;
    stateEnteredMs = millis();
    refreshOled(true);
    sendHeartbeat();

    Serial.printf("[PLAY] Streaming %s (vol=%d%%)\n", activeJob.audioUrl.c_str(), audio.getVolume());

    const bool useTls = masterUsesTls();
    const StreamResult res = audio.streamUrl(
        cfg.masterHost,
        cfg.masterPort,
        useTls,
        activeJob.audioUrl,
        cfg.nodeToken,
        []() -> bool {
            ws.loop();
            relay.checkWatchdog(true);
            const uint32_t nowMs = millis();
            if (wsConnected && (nowMs - lastHeartbeatMs) >= (HEARTBEAT_INTERVAL_SEC * 1000UL)) {
                sendHeartbeat();
            }
            return !abortRequested;
        }
    );

    if (res == StreamResult::OK) {
        Serial.printf("[PLAY] Completed job %s\n", activeJob.jobId.c_str());
        lastCompletedJobId = activeJob.jobId;
        sendSimpleEvent("playback_done", activeJob.jobId);
        activeJob.valid = false;
        nodeState = NodeState::COOLDOWN;
        stateEnteredMs = millis();
    } else if (res == StreamResult::ABORTED || abortRequested) {
        Serial.printf("[PLAY] Aborted job %s\n", activeJob.jobId.c_str());
        activeJob.valid = false;
        relay.forceOff();
        nodeState = wsConnected ? NodeState::STANDBY : NodeState::WS_CONNECT;
        stateEnteredMs = millis();
    } else {
        Serial.printf("[PLAY] Error (%d) on job %s\n", static_cast<int>(res), activeJob.jobId.c_str());
        sendSimpleEvent("error", activeJob.jobId, "Audio stream failed");
        activeJob.valid = false;
        nodeState = NodeState::COOLDOWN;
        stateEnteredMs = millis();
    }

    refreshOled(true);
    sendHeartbeat();
    setLowPowerMode(true);
}
}  // namespace

void setup() {
    // 1. Safety first: force PA relay OFF before anything else boots
    relay.begin(RELAY_PIN, RELAY_ACTIVE_LOW, RELAY_WATCHDOG_SEC);
    bootMs = millis();

    Serial.setRxBufferSize(2048);  // The default 256 bytes cuts Wi-Fi setup commands short
    Serial.begin(115200);
    delay(200);
    loadConfigFromNvs();
    Serial.printf("\n=== PTC SmartVoice ESP32-C3 PA Child Node (%s) ===\n", kFwVersion);

    // 2. Init 0.42" OLED on GPIO5/GPIO6 — display IP/DHCP mode right from boot
    oled.begin(OLED_SDA_PIN, OLED_SCL_PIN);
    {
        OledViewModel bootVm;
        bootVm.mode = OledMode::BOOT;
        bootVm.zoneLabel = cfg.oledLabel.c_str();
        bootVm.localIp = (cfg.ipMode == "static" && cfg.staticIp.length() > 0)
            ? cfg.staticIp.c_str()
            : "DHCP...";
        oled.render(bootVm, true);
    }

    // 3. Init I2S for PCM5102A on GPIO4(BCK), GPIO3(LCK), GPIO1(DIN)
    audio.setVolume(DEFAULT_VOLUME);
    if (!audio.begin(I2S_BCK_PIN, I2S_LCK_PIN, I2S_DIN_PIN)) {
        Serial.println("[ERR] I2S init failed!");
        refreshOled(true, "I2S ERR");
    }

    // 4. Start Wi-Fi
    nodeState = NodeState::WIFI_CONNECT;
    ensureWiFiConnected();
    refreshOled(true);
}

void loop() {
    static bool wsStarted = false;
    const uint32_t now = millis();

    // Always listen for USB-CDC JSON provisioning commands
    handleSerialProvisioning();

    // Immediate Wi-Fi reconnect requested via set_wifi_mode (WS / Serial)
    if (wifiReconnectRequested) {
        wifiReconnectRequested = false;
        wsConnected = false;
        wsStarted = false;
        wifiRetryCount = 0;
        lastWifiAttemptMs = 0;
        WiFi.disconnect(false, false);
        delay(200);
        nodeState = NodeState::WIFI_CONNECT;
        ensureWiFiConnected();
        return;
    }

    // Static IP 30-second Auto-Rollback safety guard
    if (cfg.staticPending && !wsConnected && (now - bootMs) >= kStaticRollbackTimeoutMs) {
        Serial.println("[NET] Static IP failed to reach Master in 30s -> Rolling back to DHCP!");
        cfg.ipMode = "dhcp";
        cfg.staticPending = false;
        saveConfigToNvs();
        refreshOled(true, "DHCP FB");
        delay(500);
        ESP.restart();
    }

    // 1. Wi-Fi supervision
    if (WiFi.status() != WL_CONNECTED) {
        wsConnected = false;
        if (nodeState != NodeState::WIFI_CONNECT) {
            nodeState = NodeState::WIFI_CONNECT;
            if (!relay.isManual()) {
                relay.forceOff();
            }
            refreshOled(true);
        }
        ensureWiFiConnected();
        if (softApActive) {
            handleLocalInfoHttp();
        }
        relay.checkWatchdog(false);
        refreshOled(false);
        delay(softApActive ? 10 : 50);
        return;
    }

    // Wi-Fi is connected: clear disconnect timer and stop fallback SoftAP if active
    wifiDisconnectedSinceMs = 0;
    if (softApActive) {
        stopFallbackSoftAp();
    }

    // New board: finish pairing before talking to the master. The setup page stays reachable on the LAN.
    if (cfg.pairCode.length() > 0 || !isPaired()) {
        if (!infoServerStarted) {
            infoServer.begin();
            infoServerStarted = true;
        }
        if (nodeState != NodeState::WS_CONNECT) {
            nodeState = NodeState::WS_CONNECT;
            updateCachedIp();
            refreshOled(true);
        }
        if (handlePairing() || !isPaired()) {
            handleLocalInfoHttp();
            relay.checkWatchdog(false);
            refreshOled(false);
            delay(10);
            return;
        }
    }

    // 2. Start WebSocket + lightweight LAN discovery HTTP server once Wi-Fi is up (or Master host changed after Wi-Fi roam)
    if (!wsStarted || lastWsMasterHost != cfg.masterHost || lastWsMasterPort != cfg.masterPort) {
        wsStarted = true;
        updateCachedIp();
        Serial.printf("[WIFI] Connected! SSID=%s IP=%s -> Master %s:%u (mode=%s)\n",
                      activeConnectedSsid.c_str(), cachedIpStr, cfg.masterHost.c_str(), cfg.masterPort, cfg.ipMode.c_str());
        if (!infoServerStarted) {
            infoServer.begin();
            infoServerStarted = true;
        }
        nodeState = NodeState::WS_CONNECT;
        refreshOled(true);
        startWebSocketClient();
    } else if (nodeState == NodeState::WIFI_CONNECT) {
        updateCachedIp();
        nodeState = wsConnected ? NodeState::STANDBY : NodeState::WS_CONNECT;
        refreshOled(true);
    }

    ws.loop();
    handleLocalInfoHttp();

    // 3. State Machine transitions
    if (!pendingJob.valid && nextPendingJob.valid) {
        pendingJob = nextPendingJob;
        nextPendingJob.valid = false;
    }
    if (pendingJob.valid && (nodeState == NodeState::STANDBY || nodeState == NodeState::COOLDOWN)) {
        activeJob = pendingJob;
        pendingJob.valid = false;
        if (nextPendingJob.valid) {
            pendingJob = nextPendingJob;
            nextPendingJob.valid = false;
        }
        currentPrewarmSec = activeJob.prewarmSec;
        currentCooldownSec = activeJob.cooldownSec;
        const bool alreadyWarm = relay.isOn();
        if (!relay.isManual()) {
            relay.set(true, false);
        }

        if (alreadyWarm || currentPrewarmSec == 0) {
            executeStreamingJob();
        } else {
            setLowPowerMode(false);  // Wake Wi-Fi early during PRE_WARM for <50ms audio start
            nodeState = NodeState::PRE_WARM;
            stateEnteredMs = now;
            refreshOled(true);
            sendHeartbeat();
            Serial.printf("[NODE] Pre-warming PA amp for %u sec...\n", currentPrewarmSec);
        }
    } else if (nodeState == NodeState::PRE_WARM) {
        if (abortRequested || !activeJob.valid) {
            relay.forceOff();
            setLowPowerMode(true);
            nodeState = wsConnected ? NodeState::STANDBY : NodeState::WS_CONNECT;
            refreshOled(true);
        } else if ((now - stateEnteredMs) >= (static_cast<uint32_t>(currentPrewarmSec) * 1000UL)) {
            executeStreamingJob();
        }
    } else if (nodeState == NodeState::COOLDOWN) {
        if ((now - stateEnteredMs) >= (static_cast<uint32_t>(currentCooldownSec) * 1000UL)) {
            if (!relay.isManual()) {
                relay.forceOff();
            }
            nodeState = wsConnected ? NodeState::STANDBY : NodeState::WS_CONNECT;
            stateEnteredMs = now;
            refreshOled(true);
            sendHeartbeat();
            Serial.println("[NODE] Cooldown finished -> Relay OFF (STANDBY)");
        }
    }

    // 4. Periodic Heartbeat
    if (wsConnected && (now - lastHeartbeatMs) >= (HEARTBEAT_INTERVAL_SEC * 1000UL)) {
        sendHeartbeat();
        refreshOled(false);
    }

    // 5. Safety Watchdog (600s max continuous relay ON without audio)
    if (relay.checkWatchdog(nodeState == NodeState::STREAMING)) {
        Serial.println("[SAFETY] Relay watchdog 600s tripped -> forced OFF");
        refreshOled(true, "WDT OFF");
        sendHeartbeat();
    }

    // 6. Periodic OLED refresh (throttled: 1s in STANDBY, 0.5s in active states)
    refreshOled(false);

    delay(nodeState == NodeState::STANDBY ? 20 : 10);
}
