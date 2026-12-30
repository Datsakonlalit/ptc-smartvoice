import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse
import webbrowser

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools import master_manager_core as core


def _make_handler(base_dir: Path):
    env_path = base_dir / ".env"

    class SetupStudioHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_bytes(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, "application/json; charset=utf-8", raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length > 1024 * 1024:
                raise ValueError("Payload too large")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="ignore")
            if not raw.strip():
                return {}
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}

        def _get_api_key(self) -> str:
            return core.read_env_file(env_path).get("PA_API_KEY", "")

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                ui_file = base_dir / "tools" / "master_manager_ui.html"
                if not ui_file.is_file():
                    self._send_json(404, {"error": "master_manager_ui.html not found"})
                    return
                self._send_bytes(200, "text/html; charset=utf-8", ui_file.read_bytes())
                return

            if path == "/logo.svg":
                logo_file = base_dir / "static" / "ptc_smartvoice_logo.svg"
                if not logo_file.is_file():
                    self._send_json(404, {"error": "ptc_smartvoice_logo.svg not found"})
                    return
                self._send_bytes(200, "image/svg+xml", logo_file.read_bytes())
                return

            if path == "/college-logo":
                candidates = (
                    (base_dir / "static" / "ptc_logo.png", "image/png"),
                    (base_dir / "static" / "ptc_logo.webp", "image/webp"),
                    (base_dir / "static" / "ptc_smartvoice_logo.svg", "image/svg+xml"),
                )
                for candidate, mime in candidates:
                    if candidate.is_file():
                        self._send_bytes(200, mime, candidate.read_bytes())
                        return
                self._send_json(404, {"error": "college logo not found"})
                return

            if path == "/api/setup/state":
                env = core.read_env_file(env_path)
                env.setdefault("NODE_ROLE", "master")
                env.setdefault("RELAY_GPIO_PIN", "PA20")
                env.setdefault("ADMIN_USERNAME", "admin")
                ts = core.get_tailscale_status()
                self._send_json(
                    200,
                    {
                        "env": env,
                        "tailscale": ts,
                        "server_running": core.is_master_server_running(),
                        "base_dir": str(base_dir),
                    },
                )
                return

            if path == "/api/setup/nodes":
                try:
                    nodes = core.fetch_nodes(api_key=self._get_api_key())
                    self._send_json(200, {"ok": True, "nodes": nodes})
                except Exception as exc:
                    self._send_json(200, {"ok": False, "nodes": [], "error": str(exc)})
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            origin = (self.headers.get("Origin") or "").strip()
            if origin and not (
                origin.startswith("http://127.0.0.1:")
                or origin.startswith("http://localhost:")
                or origin in ("http://127.0.0.1", "http://localhost")
            ):
                self._send_json(403, {"ok": False, "error": "Forbidden cross-origin POST"})
                return
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
                return

            if path == "/api/setup/save-master":
                env = core.read_env_file(env_path)
                env["NODE_ROLE"] = "master"
                env["RELAY_GPIO_PIN"] = str(body.get("RELAY_GPIO_PIN") or env.get("RELAY_GPIO_PIN") or "PA20")
                env["ADMIN_USERNAME"] = str(body.get("ADMIN_USERNAME") or env.get("ADMIN_USERNAME") or "admin").strip()
                env["ADMIN_PASSWORD"] = str(body.get("ADMIN_PASSWORD") or env.get("ADMIN_PASSWORD") or ("Ptc-" + core.generate_secret(6))).strip()
                env["PA_API_KEY"] = str(body.get("PA_API_KEY") or env.get("PA_API_KEY") or core.generate_secret(24)).strip()
                env["NODE_TOKEN"] = str(body.get("NODE_TOKEN") or env.get("NODE_TOKEN") or core.generate_secret(24)).strip()
                env["SESSION_SECRET"] = str(env.get("SESSION_SECRET") or core.generate_secret(32)).strip()
                core.write_env_file(env_path, env)
                funnel_res = core.enable_tailscale_funnel(8000) if body.get("enable_funnel", True) else {"ok": True}
                ts = core.get_tailscale_status()
                self._send_json(200, {"ok": True, "env": env, "funnel": funnel_res, "tailscale": ts})
                return

            if path == "/api/setup/autostart":
                enabled = bool(body.get("enabled", True))
                res = core.register_windows_autostart(base_dir) if enabled else core.remove_windows_autostart()
                self._send_json(200, {"ok": bool(res.get("ok")), "enabled": enabled, "result": res})
                return

            if path == "/api/setup/server":
                action = str(body.get("action") or "start").strip().lower()
                res = core.stop_master_server_process() if action == "stop" else core.start_master_server_process(base_dir)
                self._send_json(200, res)
                return

            if path == "/api/setup/child-cmd":
                env = core.read_env_file(env_path)
                cmd = core.build_child_install_command(
                    zone_name=str(body.get("zone_name") or "Zone 1"),
                    master_host=str(body.get("master_host") or "100.x.x.x"),
                    node_token=str(body.get("node_token") or env.get("NODE_TOKEN") or ""),
                    gpio_pin=str(body.get("gpio_pin") or "PA20"),
                    ts_authkey=str(body.get("ts_authkey") or ""),
                )
                self._send_json(200, {"ok": True, "command": cmd})
                return

            if path == "/api/setup/nodes/toggle":
                try:
                    res = core.toggle_node(
                        str(body.get("node_id") or ""),
                        bool(body.get("enabled", True)),
                        api_key=self._get_api_key(),
                    )
                    self._send_json(200, {"ok": True, "node": res})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if path == "/api/setup/nodes/relay":
                try:
                    res = core.control_node_relay(
                        str(body.get("node_id") or ""),
                        int(body.get("state", 0)),
                        api_key=self._get_api_key(),
                    )
                    self._send_json(200, {"ok": True, "result": res})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if path == "/api/setup/nodes/delete":
                try:
                    res = core.delete_node(
                        str(body.get("node_id") or ""),
                        api_key=self._get_api_key(),
                    )
                    self._send_json(200, {"ok": True, "result": res})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if path == "/api/setup/backup":
                default_zip = base_dir / "local_data" / "ptc_smartvoice_master_backup.zip"
                out_zip = Path(str(body.get("output_zip_path") or default_zip))
                res = core.export_migration_bundle(
                    base_dir=base_dir,
                    output_zip_path=out_zip,
                    include_audio_cache=bool(body.get("include_audio_cache", False)),
                )
                self._send_json(200, {"ok": True, **res})
                return

            if path == "/api/setup/restore":
                zip_path = str(body.get("zip_path") or body.get("backup_path") or body.get("path") or "").strip()
                if not zip_path:
                    self._send_json(400, {"ok": False, "error": "กรุณาระบุพาธไฟล์สำรอง (.zip)"})
                    return
                try:
                    res = core.import_migration_bundle(base_dir=base_dir, zip_path=zip_path)
                    self._send_json(200, {"ok": True, **res})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if path == "/api/setup/uninstall":
                core.stop_master_server_process()
                res = core.uninstall_master_setup(
                    base_dir=base_dir,
                    remove_env=bool(body.get("remove_env", False)),
                )
                self._send_json(200, {"ok": True, **res})
                return

            self._send_json(404, {"error": "Not found"})

    return SetupStudioHandler


def create_setup_server(base_dir: Path | str = ROOT_DIR, port: int = 8765) -> ThreadingHTTPServer:
    root = Path(base_dir).resolve()
    handler = _make_handler(root)
    return ThreadingHTTPServer(("127.0.0.1", int(port)), handler)


def _open_app_window(url: str) -> None:
    candidates = [
        shutil.which("msedge"),
        shutil.which("chrome"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if exe and os.path.isfile(exe):
            try:
                subprocess.Popen([exe, f"--app={url}"])
                return
            except OSError:
                continue
    webbrowser.open(url)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    server = create_setup_server(base_dir=ROOT_DIR, port=args.port)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}"
    print(f"PTC SmartVoice Setup Studio running at {url}", flush=True)
    if not args.no_browser:
        _open_app_window(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
