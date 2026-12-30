"""The form for important values writes real code, and an edited config.h really reaches the ESP32."""

import re
from pathlib import Path

import pytest

from app.audio import tts_thai
from app.codeedit import tuning
from app.codeedit.files import CodeEditError
from tools import master_manager_core as core

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "firmware/esp32c3_pa_node/src"


def text_of(value: tuning.Value) -> str:
    return (ROOT / value.path).read_text(encoding="utf-8").replace("\r\n", "\n")


@pytest.mark.parametrize("value", tuning.VALUES, ids=lambda v: v.name)
def test_every_value_is_in_the_code_used_there_and_can_be_changed(value):
    text = text_of(value)
    current = tuning.shown(value, text)
    assert current is not None
    folder = SRC if value.path.startswith("firmware/") else ROOT / "app"
    uses = sum(len(re.findall(rf"\b{value.name}\b", p.read_text(encoding="utf-8"))) for p in folder.rglob("*")
               if p.suffix in (".py", ".cpp", ".h") and p.name != "tuning.py")
    assert uses >= 2, "defined but never used"
    if value.choices:
        used = {tuning.shown(v, text) for v in tuning.VALUES if v.is_pin and v.path == value.path} if value.is_pin else {current}
        new = next(c for c, _ in value.choices if c not in used)
    else:
        new = f"{value.low + value.by if float(current) != value.low + value.by else value.low:g}"
    changed = tuning.change(value, text, new)
    assert tuning.shown(value, changed) == new
    before, after = text.split("\n"), changed.split("\n")
    assert len(before) == len(after) and sum(a != b for a, b in zip(before, after)) == 1
    assert tuning.change(value, changed, current) == text


@pytest.mark.parametrize(("name", "wrong"), [("DEFAULT_VOLUME", "101"), ("DEFAULT_VOLUME", "nan"), ("DEFAULT_VOLUME", "5.5"), ("DEFAULT_VOLUME", "80; //"), ("RELAY_ACTIVE_LOW", "maybe"), ("RELAY_PIN", "9"), ("RELAY_PIN", "4")])
def test_a_wrong_value_is_refused(name, wrong):
    value = next(v for v in tuning.VALUES if v.name == name)
    with pytest.raises(CodeEditError):
        tuning.change(value, text_of(value), wrong)


def firmware(tmp_path: Path, edit=lambda text: text) -> Path:
    src = tmp_path / "firmware/esp32c3_pa_node/src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "config.h.example").write_bytes((SRC / "config.h.example").read_bytes())
    (src / "config.h").write_text(edit((SRC / "config.h").read_text(encoding="utf-8")), encoding="utf-8")
    return src


def test_edited_config_reaches_the_board_but_wifi_and_token_do_not(tmp_path):
    src = firmware(tmp_path)
    before = core.compute_esp32_firmware_hash(tmp_path)
    firmware(tmp_path, lambda t: re.sub(r'(NODE_TOKEN\s+)"[^"]*"', r'\1"secret-of-one-board"', t))
    assert core.compute_esp32_firmware_hash(tmp_path) == before
    firmware(tmp_path, lambda t: re.sub(r"(RELAY_PIN\s+)7", r"\g<1>10", re.sub(r'(WIFI_PASSWORD\s+)"[^"]*"', r'\1"my-wifi"', t)))
    config = core.shared_esp32_config(src).decode()
    assert re.search(r"^#define RELAY_PIN\s+10$", config, re.M) and "my-wifi" not in config
    assert core.compute_esp32_firmware_hash(tmp_path) != before


def test_other_pauses_make_new_sound_files_and_usual_ones_keep_the_old(monkeypatch):
    path = lambda: tts_thai.get_announcement_cache_path("ทดสอบ", "th-TH-PremwadeeNeural", "1.00x", None, True, 2, master_volume=80)
    usual = path()
    assert tts_thai._pause_key() == ""
    monkeypatch.setattr(tts_thai, "INTER_ROUND_PAUSE_SEC", 3.0)
    assert path() != usual


def test_the_picture_points_to_real_files():
    assert len(tuning.STEP_FILES) == 9
    for path in (path for step in tuning.STEP_FILES for path in step):
        assert (ROOT / path).is_file(), path
    assert {value.step for value in tuning.VALUES} <= set(range(1, 10))


def test_a_fresh_copy_gets_its_board_settings_once(tmp_path):
    folder = tmp_path / "firmware/esp32c3_pa_node/src"
    folder.mkdir(parents=True)
    tuning.ensure_board_config(tmp_path)  # nothing to copy from: no crash
    (folder / "config.h.example").write_text("a")
    tuning.ensure_board_config(tmp_path)
    assert (folder / "config.h").read_text() == "a"
    (folder / "config.h").write_text("mine")
    tuning.ensure_board_config(tmp_path)
    assert (folder / "config.h").read_text() == "mine"
