#pragma once

#include <Arduino.h>

class RelayController {
public:
    void begin(uint8_t pin, bool activeLow, uint32_t watchdogSec);
    void set(bool on, bool manualMode = false);
    void forceOff();
    bool isOn() const;
    bool isManual() const;
    // Returns true if watchdog tripped and forced relay OFF
    bool checkWatchdog(bool isAudioActive);

private:
    uint8_t _pin = 7;
    bool _activeLow = true;
    uint32_t _watchdogMs = 600000UL;
    bool _state = false;
    bool _manualMode = false;
    uint32_t _lastActiveMs = 0;

    void writeHardware(bool on);
};
