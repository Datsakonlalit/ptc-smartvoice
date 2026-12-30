#pragma once

#include <Arduino.h>
#include <functional>

#include <WiFiClient.h>

using StreamPollCallback = std::function<bool(void)>;

enum class StreamResult {
    OK,
    ABORTED,
    HTTP_ERROR,
    INVALID_WAV,
    I2S_ERROR
};

class WavStreamer {
public:
    bool begin(int bckPin, int lckPin, int dinPin);
    void setVolume(int volumePercent);
    int getVolume() const;
    bool playTone(uint32_t sampleRate, uint32_t hz, uint32_t ms);
    void writeSilenceMs(uint32_t ms);
    StreamResult streamUrl(
        const String& host,
        uint16_t port,
        bool useTls,
        const String& path,
        const String& nodeToken,
        StreamPollCallback onChunkPoll
    );

private:
    bool _i2sReady = false;
    uint32_t _currentSampleRate = 44100;
    int _volume = 80;
    int _bckPin = -1;
    int _lckPin = -1;
    int _dinPin = -1;

    bool readExact(WiFiClient* stream, uint8_t* dst, size_t len, StreamPollCallback& onChunkPoll, bool& aborted);
    bool skipBytes(WiFiClient* stream, size_t len, StreamPollCallback& onChunkPoll, bool& aborted);
};
