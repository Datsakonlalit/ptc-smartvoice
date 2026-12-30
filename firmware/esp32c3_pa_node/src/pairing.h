#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>

// จับคู่กับเครื่องแม่: แลกรหัสใช้ครั้งเดียวจากหน้าเว็บเป็น node_id / ชื่อ / token
enum class PairResult { OK, REJECTED, RETRY };

PairResult claimPairing(const String& host, uint16_t port, bool useTls,
                        const String& code, const String& deviceId, JsonDocument& settings);
