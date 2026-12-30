import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tools import master_manager_core as core
from tools import pa_bridge_worker as worker


def test_esp32_flash_usb_uses_isolated_stage_dir_cached_build_path_and_clean_host(tmp_path, monkeypatch):
    src_dir = tmp_path / "firmware" / "esp32c3_pa_node" / "src"
    src_dir.mkdir(parents=True)
    (src_dir / "config.h").write_text(
        '#define WIFI_SSID "old"\n'
        '#define WIFI_PASSWORD "old"\n'
        '#define MASTER_HOST "192.168.1.142"\n'
        '#define MASTER_PORT 8000\n'
        '#define MASTER_USE_TLS false\n'
        '#define NODE_ID "esp32-zone-1"\n'
        '#define NODE_NAME "Zone 1"\n'
        '#define OLED_ZONE_LABEL "Z1"\n'
        '#define NODE_TOKEN "tok"\n',
        encoding="utf-8",
    )
    (src_dir / "main.cpp").write_text("void setup(){} void loop(){}\n", encoding="utf-8")

    monkeypatch.setattr(core, "_find_arduino_cli", lambda: Path("arduino-cli.exe"))

    captured_cmds: list[list[str]] = []
    captured_stage_dirs: list[str] = []
    progress_events: list[tuple[int, str]] = []
    log_lines: list[str] = []

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            captured_cmds.append(list(cmd))
            captured_stage_dirs.append(cmd[-1])
            self.stdout = io.StringIO("Compiling sketch...\nUploading...\nHard resetting via RTS pin...\n")
            self.stderr = io.StringIO("")
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(core.subprocess, "Popen", FakePopen)

    captured_prov: list[dict] = []

    def fake_serial_prov(com_port, payload, wait_sec=2.5):
        captured_prov.append(payload)
        return True, "ok"

    monkeypatch.setattr(core, "_send_esp32_serial_provision", fake_serial_prov)

    res1 = core.esp32_flash_usb(
        repo_root=tmp_path,
        com_port="COM10",
        wifi_ssid="PTC_IoT",
        wifi_pass="secret",
        master_host="https://ptc-master.tail99.ts.net/api",
        master_port=443,
        node_id="esp32-zone-2",
        on_log=lambda line, stream="stdout": log_lines.append(line),
        on_progress=lambda pct, label: progress_events.append((pct, label)),
    )
    res2 = core.esp32_flash_usb(
        repo_root=tmp_path,
        com_port="COM10",
        wifi_ssid="PTC_IoT",
        wifi_pass="secret",
        master_host="192.168.1.142",
        master_port=8000,
        node_id="esp32-zone-3",
    )

    assert res1["ok"] is True
    assert res2["ok"] is True
    assert captured_stage_dirs[0] != captured_stage_dirs[1]
    assert "--build-path" in captured_cmds[0]
    assert captured_prov[0]["master_host"] == "ptc-master.tail99.ts.net"
    assert any("Compiling" in ln for ln in log_lines)
    assert len(progress_events) >= 2


def test_bridge_worker_emits_error_and_marks_result_false_when_op_returns_ok_false(monkeypatch):
    emitted: list[dict] = []
    monkeypatch.setattr(worker, "_emit", lambda payload: emitted.append(payload))
    monkeypatch.setattr(
        worker,
        "handle_operation",
        lambda job_id, op, params: {"ok": False, "error": "COM10 access denied", "stderr": "Failed to open COM10"},
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"id": "j1", "op": "esp32_flash_usb", "params": {}}) + "\n"))

    rc = worker.main()
    assert rc == 0

    result_events = [e for e in emitted if e.get("type") == "result"]
    progress_100 = [e for e in emitted if e.get("type") == "progress" and e.get("pct") == 100]
    assert len(result_events) == 1
    assert result_events[0]["ok"] is False
    assert "COM10 access denied" in result_events[0]["error"]
    assert progress_100 == []


def test_emit_result_logs_includes_error_field(monkeypatch):
    logs: list[tuple[str, str]] = []
    monkeypatch.setattr(worker, "_emit_log", lambda jid, line, stream="stdout": logs.append((stream, line)))

    worker._emit_result_logs("j1", {"ok": False, "error": "ไม่พบ arduino-cli บนเครื่อง", "stdout": "", "stderr": ""})

    assert ("stderr", "ไม่พบ arduino-cli บนเครื่อง") in logs
