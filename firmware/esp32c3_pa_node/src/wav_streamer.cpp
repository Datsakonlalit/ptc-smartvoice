#include "wav_streamer.h"

#include <ESP_I2S.h>
#include <HTTPClient.h>
#include <WiFiClient.h>
#include <WiFiClientSecure.h>
#include <memory>

namespace {
I2SClass gI2s;
constexpr size_t kReadChunkBytes = 2048;
constexpr uint32_t kHttpConnectTimeoutMs = 5000;
constexpr uint32_t kStreamTimeoutMs = 8000;
constexpr int kMaxHttpRetries = 3;

// I2S runs with 32-bit slots (BCK = 64 x sample rate). With SCK tied to GND the PCM5102A
// derives its clock from BCK, and the lowest BCK in TI's PLL table is 1.024 MHz:
// 16-bit slots at 22.05 kHz give only 0.706 MHz, 32-bit slots give 1.411 MHz.
// 655 = 65536 / 100: moves a 16-bit sample to the top of the 32-bit slot at volume 0..100.
int32_t toSlot(int16_t sample, int volumePercent) {
    return static_cast<int32_t>(sample) * 655 * volumePercent;
}

uint16_t readLE16(const uint8_t* p) {
    return static_cast<uint16_t>(p[0]) | (static_cast<uint16_t>(p[1]) << 8);
}

uint32_t readLE32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0])
        | (static_cast<uint32_t>(p[1]) << 8)
        | (static_cast<uint32_t>(p[2]) << 16)
        | (static_cast<uint32_t>(p[3]) << 24);
}
}  // namespace

bool WavStreamer::begin(int bckPin, int lckPin, int dinPin) {
    // Use ESP-IDF v5 native Standard I2S driver (Philips format) for ESP32-C3 + PCM5102A
    _bckPin = bckPin;
    _lckPin = lckPin;
    _dinPin = dinPin;
    gI2s.setPins(_bckPin, _lckPin, _dinPin);
    if (!gI2s.begin(I2S_MODE_STD, _currentSampleRate, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO)) {
        Serial.printf("[I2S] begin() failed (err=%d)\n", gI2s.lastError());
        return false;
    }
    _i2sReady = true;
    writeSilenceMs(30);
    return true;
}

void WavStreamer::setVolume(int volumePercent) {
    if (volumePercent < 0) volumePercent = 0;
    if (volumePercent > 100) volumePercent = 100;
    _volume = volumePercent;
}

int WavStreamer::getVolume() const {
    return _volume;
}

void WavStreamer::writeSilenceMs(uint32_t ms) {
    if (!_i2sReady || ms == 0) {
        return;
    }
    int32_t zeros[256] = {0};  // 128 stereo frames
    const uint32_t totalFrames = (_currentSampleRate * ms) / 1000UL;
    uint32_t writtenFrames = 0;
    while (writtenFrames < totalFrames) {
        const uint32_t batchFrames = min<uint32_t>(128, totalFrames - writtenFrames);
        gI2s.write(reinterpret_cast<const uint8_t*>(zeros), batchFrames * 8);
        writtenFrames += batchFrames;
    }
}

bool WavStreamer::playTone(uint32_t sampleRate, uint32_t hz, uint32_t ms) {
    gI2s.end();
    gI2s.setPins(_bckPin, _lckPin, _dinPin);
    _i2sReady = gI2s.begin(I2S_MODE_STD, sampleRate, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO);
    if (!_i2sReady) return false;
    _currentSampleRate = sampleRate;
    writeSilenceMs(50);
    int32_t buf[256];  // 128 stereo frames
    const uint32_t frames = sampleRate / 1000UL * ms;
    for (uint32_t done = 0; done < frames; done += 128) {
        for (uint32_t i = 0; i < 128; ++i) {
            const float phase = 2.0f * PI * static_cast<float>(((done + i) * hz) % sampleRate) / sampleRate;
            buf[i * 2] = buf[i * 2 + 1] = toSlot(static_cast<int16_t>(9000.0f * sinf(phase)), _volume);
        }
        gI2s.write(reinterpret_cast<const uint8_t*>(buf), sizeof(buf));
    }
    writeSilenceMs(60);
    return true;
}

bool WavStreamer::readExact(
    WiFiClient* stream,
    uint8_t* dst,
    size_t len,
    StreamPollCallback& onChunkPoll,
    bool& aborted
) {
    size_t got = 0;
    uint32_t lastDataMs = millis();
    while (got < len) {
        if (onChunkPoll && !onChunkPoll()) {
            aborted = true;
            return false;
        }
        const int avail = stream->available();
        if (avail > 0) {
            const int n = stream->read(dst + got, min<size_t>(static_cast<size_t>(avail), len - got));
            if (n > 0) {
                got += static_cast<size_t>(n);
                lastDataMs = millis();
                continue;
            }
        }
        if (!stream->connected() && stream->available() == 0) {
            return false;
        }
        if ((millis() - lastDataMs) > kStreamTimeoutMs) {
            return false;
        }
        delay(2);
    }
    return true;
}

bool WavStreamer::skipBytes(
    WiFiClient* stream,
    size_t len,
    StreamPollCallback& onChunkPoll,
    bool& aborted
) {
    uint8_t trash[128];
    size_t remaining = len;
    while (remaining > 0) {
        const size_t step = min<size_t>(sizeof(trash), remaining);
        if (!readExact(stream, trash, step, onChunkPoll, aborted)) {
            return false;
        }
        remaining -= step;
    }
    return true;
}

StreamResult WavStreamer::streamUrl(
    const String& host,
    uint16_t port,
    bool useTls,
    const String& path,
    const String& nodeToken,
    StreamPollCallback onChunkPoll
) {
    if (!_i2sReady) {
        return StreamResult::I2S_ERROR;
    }

    WiFiClient plainClient;
    std::unique_ptr<WiFiClientSecure> tlsClient;
    if (useTls) {
        tlsClient.reset(new WiFiClientSecure());
        tlsClient->setInsecure();
    }
    HTTPClient http;
    int httpCode = -1;

    for (int attempt = 1; attempt <= kMaxHttpRetries; ++attempt) {
        if (onChunkPoll && !onChunkPoll()) {
            return StreamResult::ABORTED;
        }
        bool begun = false;
        if (useTls && tlsClient) {
            tlsClient->setTimeout(kHttpConnectTimeoutMs / 1000);
            begun = http.begin(*tlsClient, host, port, path, true);
        } else {
            plainClient.setTimeout(kHttpConnectTimeoutMs / 1000);
            begun = http.begin(plainClient, host, port, path, false);
        }
        if (!begun) {
            Serial.printf("[WAV] http.begin failed (attempt %d/%d)\n", attempt, kMaxHttpRetries);
        } else {
            http.setReuse(false);
            http.setTimeout(kHttpConnectTimeoutMs);
            http.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);
            http.addHeader("x-node-token", nodeToken);
            http.addHeader("Accept-Encoding", "identity");
            const char* hdrKeys[] = {"Transfer-Encoding"};
            http.collectHeaders(hdrKeys, 1);
            httpCode = http.GET();
            if (httpCode == HTTP_CODE_OK) {
                break;
            }
            Serial.printf("[WAV] HTTP error %d for %s (attempt %d/%d)\n",
                          httpCode, path.c_str(), attempt, kMaxHttpRetries);
            http.end();
        }
        if (attempt < kMaxHttpRetries) {
            for (int step = 0; step < 20; ++step) {
                if (onChunkPoll && !onChunkPoll()) {
                    return StreamResult::ABORTED;
                }
                delay(25);
            }
        }
    }

    if (httpCode != HTTP_CODE_OK) {
        return StreamResult::HTTP_ERROR;
    }

    String te = http.header("Transfer-Encoding");
    te.toLowerCase();
    if (te.indexOf("chunked") >= 0) {
        Serial.println("[WAV] Unsupported Transfer-Encoding: chunked");
        http.end();
        return StreamResult::HTTP_ERROR;
    }

    WiFiClient* stream = http.getStreamPtr();
    bool aborted = false;

    // 1. Parse RIFF/WAVE header (12 bytes)
    uint8_t riffHdr[12];
    if (!readExact(stream, riffHdr, sizeof(riffHdr), onChunkPoll, aborted)) {
        http.end();
        return aborted ? StreamResult::ABORTED : StreamResult::INVALID_WAV;
    }
    if (memcmp(riffHdr, "RIFF", 4) != 0 || memcmp(riffHdr + 8, "WAVE", 4) != 0) {
        Serial.println("[WAV] Invalid RIFF/WAVE signature");
        http.end();
        return StreamResult::INVALID_WAV;
    }

    // 2. Scan sub-chunks dynamically until both "fmt " and "data" are located
    bool foundFmt = false;
    bool foundData = false;
    uint16_t audioFormat = 0;
    uint16_t numChannels = 0;
    uint32_t sampleRate = 44100;
    uint16_t bitsPerSample = 0;
    uint32_t dataBytesRemaining = 0;

    while (!foundData) {
        uint8_t chunkHdr[8];
        if (!readExact(stream, chunkHdr, sizeof(chunkHdr), onChunkPoll, aborted)) {
            http.end();
            return aborted ? StreamResult::ABORTED : StreamResult::INVALID_WAV;
        }
        const uint32_t chunkSize = readLE32(chunkHdr + 4);

        if (memcmp(chunkHdr, "fmt ", 4) == 0) {
            if (chunkSize < 16) {
                http.end();
                return StreamResult::INVALID_WAV;
            }
            uint8_t fmtBuf[16];
            if (!readExact(stream, fmtBuf, sizeof(fmtBuf), onChunkPoll, aborted)) {
                http.end();
                return aborted ? StreamResult::ABORTED : StreamResult::INVALID_WAV;
            }
            audioFormat = readLE16(fmtBuf + 0);
            numChannels = readLE16(fmtBuf + 2);
            sampleRate = readLE32(fmtBuf + 4);
            bitsPerSample = readLE16(fmtBuf + 14);
            foundFmt = true;

            const size_t extra = (chunkSize > 16) ? (chunkSize - 16) : 0;
            const size_t pad = (chunkSize & 1) ? 1 : 0;
            if ((extra + pad) > 0 && !skipBytes(stream, extra + pad, onChunkPoll, aborted)) {
                http.end();
                return aborted ? StreamResult::ABORTED : StreamResult::INVALID_WAV;
            }
        } else if (memcmp(chunkHdr, "data", 4) == 0) {
            dataBytesRemaining = chunkSize;
            foundData = true;
        } else {
            // Skip LIST / INFO / JUNK / FACT or any unknown chunk safely
            const size_t skipLen = chunkSize + ((chunkSize & 1) ? 1 : 0);
            if (!skipBytes(stream, skipLen, onChunkPoll, aborted)) {
                http.end();
                return aborted ? StreamResult::ABORTED : StreamResult::INVALID_WAV;
            }
        }
    }

    if (!foundFmt || audioFormat != 1 || bitsPerSample != 16 || (numChannels != 1 && numChannels != 2)
        || sampleRate < 16000 || sampleRate > 48000) {
        Serial.printf("[WAV] Unsupported format: fmt=%u ch=%u rate=%lu bits=%u\n",
                      audioFormat, numChannels, static_cast<unsigned long>(sampleRate), bitsPerSample);
        http.end();
        return StreamResult::INVALID_WAV;
    }

    Serial.printf("[WAV] Parsed: fmt=%u ch=%u rate=%lu bits=%u data=%lu bytes\n",
                  audioFormat, numChannels, static_cast<unsigned long>(sampleRate),
                  bitsPerSample, static_cast<unsigned long>(dataBytesRemaining));

    // 3. Play low sample rates at twice the rate. The PCM5102A stayed silent when it was only
    // given 22.05 kHz, so 22.05 kHz files go out at 44.1 kHz and the I2S clock never restarts.
    const uint32_t upsample = (sampleRate <= 24000) ? 2 : 1;
    const uint32_t outputRate = sampleRate * upsample;
    if (outputRate != _currentSampleRate) {
        gI2s.end();
        gI2s.setPins(_bckPin, _lckPin, _dinPin);
        if (!gI2s.begin(I2S_MODE_STD, outputRate, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO)) {
            Serial.printf("[I2S] begin(%lu) failed (err=%d)\n",
                          static_cast<unsigned long>(outputRate), gI2s.lastError());
            _i2sReady = false;
            http.end();
            return StreamResult::I2S_ERROR;
        }
        _i2sReady = true;
        _currentSampleRate = outputRate;
    }

    // Warm DAC with 50ms silence to avoid pop/click
    writeSilenceMs(50);

    // 4. Stream PCM chunks -> software volume -> mono-to-stereo -> I2S
    // Maintain a 4-byte frame-alignment carry buffer to prevent 16-bit PCM byte-shift on odd TCP short reads.
    static uint8_t inBuf[kReadChunkBytes + 4];
    static int32_t stereoOutBuf[(kReadChunkBytes / 2 + 2) * 2 * 2];  // mono -> stereo, then 2x rate
    int32_t previous[2] = {0, 0};  // Last sample of each channel, for the in-between samples
    size_t carryLen = 0;
    int peak = 0;  // Loudest sample in the file, 0..32768

    uint32_t lastDataMs = millis();
    StreamResult result = StreamResult::OK;
    const bool unknownLength = (dataBytesRemaining == 0xFFFFFFFFUL || dataBytesRemaining == 0UL);
    const size_t frameAlign = (numChannels == 1) ? 2 : 4;

    while (unknownLength || dataBytesRemaining > 0) {
        if (onChunkPoll && !onChunkPoll()) {
            result = StreamResult::ABORTED;
            break;
        }
        yield();

        const int avail = stream->available();
        if (avail <= 0) {
            if (!stream->connected()) {
                if (!unknownLength && dataBytesRemaining > frameAlign) {
                    result = StreamResult::HTTP_ERROR;
                }
                break;
            }
            if ((millis() - lastDataMs) > kStreamTimeoutMs) {
                result = StreamResult::HTTP_ERROR;
                break;
            }
            delay(2);
            continue;
        }

        if (!unknownLength && (carryLen + dataBytesRemaining) < frameAlign) {
            // Trailing partial frame at EOF: finish cleanly instead of spinning forever
            break;
        }
        const size_t maxRead = kReadChunkBytes - carryLen;
        size_t want = unknownLength ? maxRead : min<size_t>(maxRead, dataBytesRemaining);
        want = min<size_t>(want, static_cast<size_t>(avail));
        if (want == 0) {
            if (!stream->connected()) {
                if (!unknownLength && dataBytesRemaining > frameAlign) {
                    result = StreamResult::HTTP_ERROR;
                }
                break;
            }
            if ((millis() - lastDataMs) > kStreamTimeoutMs) {
                result = StreamResult::HTTP_ERROR;
                break;
            }
            delay(1);
            continue;
        }

        const int n = stream->read(inBuf + carryLen, want);
        if (n <= 0) {
            delay(1);
            continue;
        }
        lastDataMs = millis();
        const size_t bytesRead = static_cast<size_t>(n);
        if (!unknownLength) {
            dataBytesRemaining = (bytesRead >= dataBytesRemaining) ? 0 : (dataBytesRemaining - bytesRead);
        }

        const size_t totalBytes = carryLen + bytesRead;
        const size_t usableBytes = (totalBytes / frameAlign) * frameAlign;
        const size_t remBytes = totalBytes - usableBytes;

        if (usableBytes == 0) {
            carryLen = remBytes;
            continue;
        }

        const int vol = _volume;
        const int16_t* samples = reinterpret_cast<const int16_t*>(inBuf);
        const size_t sampleCount = usableBytes / 2;
        for (size_t i = 0; i < sampleCount; ++i) {
            peak = max(peak, abs(static_cast<int>(samples[i])));
        }

        size_t out = 0;
        for (size_t i = 0; i < sampleCount; i += numChannels) {
            const int32_t left = toSlot(samples[i], vol);
            const int32_t right = (numChannels == 1) ? left : toSlot(samples[i + 1], vol);
            if (upsample == 2) {
                stereoOutBuf[out++] = previous[0] / 2 + left / 2;
                stereoOutBuf[out++] = previous[1] / 2 + right / 2;
            }
            stereoOutBuf[out++] = left;
            stereoOutBuf[out++] = right;
            previous[0] = left;
            previous[1] = right;
        }
        const size_t outBytes = out * sizeof(int32_t);

        if (remBytes > 0) {
            memmove(inBuf, inBuf + usableBytes, remBytes);
        }
        carryLen = remBytes;

        if (gI2s.write(reinterpret_cast<const uint8_t*>(stereoOutBuf), outBytes) != outBytes) {
            result = StreamResult::I2S_ERROR;
            break;
        }
    }

    // Flush 60ms silence to prevent speaker pop/tail noise
    writeSilenceMs(60);
    http.end();
    Serial.printf("[WAV] Peak level %d%%\n", peak * 100 / 32768);
    return result;
}
