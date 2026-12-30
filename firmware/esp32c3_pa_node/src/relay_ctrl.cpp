#include "relay_ctrl.h"

#include <driver/gpio.h>

void RelayController::writeHardware(bool on) {
    const uint8_t level = _activeLow ? (on ? LOW : HIGH) : (on ? HIGH : LOW);
    digitalWrite(_pin, level);
}

void RelayController::begin(uint8_t pin, bool activeLow, uint32_t watchdogSec) {
    _pin = pin;
    _activeLow = activeLow;
    _watchdogMs = watchdogSec * 1000UL;
    _state = false;
    _manualMode = false;
    _lastActiveMs = millis();

    // Latch the OFF level BEFORE enabling the output to prevent a boot glitch.
    // Arduino core 3.x+ ignores digitalWrite() until pinMode() has run, which left an
    // active-LOW relay ON after boot, so preload the level through the IDF driver.
    gpio_set_level(static_cast<gpio_num_t>(_pin), _activeLow ? 1 : 0);
    pinMode(_pin, OUTPUT);
    writeHardware(false);
}

void RelayController::set(bool on, bool manualMode) {
    _state = on;
    _manualMode = on ? manualMode : false;
    if (on) {
        _lastActiveMs = millis();
    }
    writeHardware(on);
}

void RelayController::forceOff() {
    _state = false;
    _manualMode = false;
    writeHardware(false);
}

bool RelayController::isOn() const {
    return _state;
}

bool RelayController::isManual() const {
    return _manualMode;
}

bool RelayController::checkWatchdog(bool isAudioActive) {
    if (!_state) {
        return false;
    }
    const uint32_t now = millis();
    if (isAudioActive) {
        _lastActiveMs = now;
        return false;
    }
    if (_watchdogMs > 0 && (now - _lastActiveMs) >= _watchdogMs) {
        forceOff();
        return true;
    }
    return false;
}
