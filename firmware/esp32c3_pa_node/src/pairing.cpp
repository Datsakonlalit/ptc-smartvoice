#include "pairing.h"

#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <memory>

PairResult claimPairing(const String& host, uint16_t port, bool useTls,
                        const String& code, const String& deviceId, JsonDocument& settings) {
    WiFiClient plain;
    std::unique_ptr<WiFiClientSecure> tls;
    HTTPClient http;
    const String path = "/api/devices/claim";
    bool begun = false;
    if (useTls) {
        tls.reset(new WiFiClientSecure());
        tls->setInsecure();  // same as audio download: encrypted, but the certificate is not checked
        begun = http.begin(*tls, host, port, path, true);
    } else {
        begun = http.begin(plain, host, port, path, false);
    }
    if (!begun) return PairResult::RETRY;
    http.setConnectTimeout(8000);
    http.setTimeout(8000);
    http.addHeader("Content-Type", "application/json");

    JsonDocument body;
    body["code"] = code;
    body["device_id"] = deviceId;
    String payload;
    serializeJson(body, payload);
    const int status = http.POST(payload);
    const String reply = status > 0 ? http.getString() : String("");
    http.end();
    Serial.printf("[PAIR] %s:%u -> HTTP %d\n", host.c_str(), port, status);

    if (status == HTTP_CODE_OK) {
        const bool ok = deserializeJson(settings, reply) == DeserializationError::Ok
            && strlen(settings["node_token"] | "") > 0 && strlen(settings["node_id"] | "") > 0;
        return ok ? PairResult::OK : PairResult::RETRY;
    }
    // 403 = wrong/expired/used code, 422 = malformed code. Anything else may work later.
    return (status == 403 || status == 422) ? PairResult::REJECTED : PairResult::RETRY;
}
