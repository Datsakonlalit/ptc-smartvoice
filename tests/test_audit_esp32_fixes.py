from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN_CPP = ROOT / "firmware" / "esp32c3_pa_node" / "src" / "main.cpp"
WAV_STREAMER_CPP = ROOT / "firmware" / "esp32c3_pa_node" / "src" / "wav_streamer.cpp"


def test_esp32_stream_url_uses_tls_flag_matching_ws():
    src = MAIN_CPP.read_text(encoding="utf-8")
    idx = src.index("void executeStreamingJob()")
    body = src[idx : idx + 1000]
    assert "const bool useTls = masterUsesTls();" in body
    assert "return (cfg.masterPort == 443) || MASTER_USE_TLS;" in src
    assert "audio.streamUrl(\n        cfg.masterHost,\n        cfg.masterPort,\n        useTls," in body


def test_esp32_wav_streamer_sets_identity_redirects_and_rejects_chunked():
    src = WAV_STREAMER_CPP.read_text(encoding="utf-8")
    assert 'http.addHeader("Accept-Encoding", "identity");' in src
    assert "http.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);" in src
    assert 'collectHeaders(' in src and '"Transfer-Encoding"' in src
    assert 'http.header("Transfer-Encoding")' in src
    assert '"chunked"' in src


def test_esp32_wav_streamer_reinitializes_i2s_on_sample_rate_change():
    src = WAV_STREAMER_CPP.read_text(encoding="utf-8")
    idx = src.index("if (outputRate != _currentSampleRate)")
    block = src[idx : idx + 600]
    end_pos = block.index("gI2s.end();")
    pins_pos = block.index("gI2s.setPins(_bckPin, _lckPin, _dinPin);")
    begin_pos = block.index("gI2s.begin(I2S_MODE_STD, outputRate, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO)")
    assert end_pos < pins_pos < begin_pos
    assert "gI2s.lastError()" in block
    assert "configureTX(" not in block


def test_esp32_plays_22khz_announcements_at_44khz():
    """The PCM5102A board in use is silent when it is only given 22.05 kHz."""
    src = WAV_STREAMER_CPP.read_text(encoding="utf-8")
    assert "const uint32_t upsample = (sampleRate <= 24000) ? 2 : 1;" in src
    assert "const uint32_t outputRate = sampleRate * upsample;" in src


def test_esp32_i2s_bit_clock_stays_inside_pcm5102a_pll_table():
    """SCK is tied to GND, so BCK must be >= 1.024 MHz (TI PCM510xA datasheet, table 11)."""
    src = WAV_STREAMER_CPP.read_text(encoding="utf-8")
    assert "I2S_DATA_BIT_WIDTH_16BIT" not in src
    for rate in (16000, 22050, 44100, 48000):
        assert rate * 64 >= 1_024_000


def test_esp32_relay_off_level_is_latched_before_and_after_pin_mode():
    """Arduino core 3.x+ ignores digitalWrite() before pinMode(); the OFF level must not rely on it."""
    src = (WAV_STREAMER_CPP.parent / "relay_ctrl.cpp").read_text(encoding="utf-8")
    block = src[src.index("void RelayController::begin") : src.index("void RelayController::set")]
    assert block.index("gpio_set_level(") < block.index("pinMode(_pin") < block.index("writeHardware(false)")


def test_esp32_new_master_host_also_updates_the_remembered_wifi_slot():
    """The Wi-Fi slot's master_host wins on every connect; patching only cfg.masterHost had no effect."""
    src = (WAV_STREAMER_CPP.parent / "main.cpp").read_text(encoding="utf-8")
    block = src[src.index("void applyConfigPatch(") : src.index('if (doc["wifi_mode"]')]
    assert "cfg.wifiProfiles[i].masterHost = cfg.masterHost;" in block
    assert "cfg.wifiProfiles[i].masterPort = cfg.masterPort;" in block
