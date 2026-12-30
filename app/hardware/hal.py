"""Hardware Abstraction Layer (HAL) for Orange Pi PC Plus Auto-PA.

Unified hardware interfaces for:
- Audio Playback & ALSA Device Auto-Discovery (`audio_driver`)
- GPIO Relay Power Control & Safety Watchdog (`gpio_relay`)
- DS3231 Precision Real-Time Clock (`rtc_time`)
"""

from app.audio.audio_driver import (
    AudioDriver,
    async_convert_to_standard_wav,
    atomic_replace_wav,
    convert_to_standard_wav,
    detect_alsa_device,
    generate_zero_pcm_wav,
    get_audio_driver,
    is_standard_pcm_wav,
    parse_aplay_l,
    validate_wav_file,
)
from app.hardware.gpio_relay import GPIORelayController, get_relay
from app.audio.tts_thai import (
    assemble_audio_sequence,
    async_assemble_audio_sequence,
    get_cached_silence_wav,
)

get_relay_controller = get_relay
from app.hardware import rtc_time

__all__ = [
    "AudioDriver",
    "get_audio_driver",
    "parse_aplay_l",
    "detect_alsa_device",
    "generate_zero_pcm_wav",
    "validate_wav_file",
    "atomic_replace_wav",
    "is_standard_pcm_wav",
    "convert_to_standard_wav",
    "async_convert_to_standard_wav",
    "get_cached_silence_wav",
    "assemble_audio_sequence",
    "async_assemble_audio_sequence",
    "GPIORelayController",
    "get_relay",
    "get_relay_controller",
    "rtc_time",
]
