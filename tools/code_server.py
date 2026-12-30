"""The code page inside PTC Voice. PTC Voice starts this, keeps its input open and shows the address in a frame.

Listens on 127.0.0.1 only. Ends by itself when PTC Voice closes, because the input then closes too.
"""

import hmac
import json
import os
import secrets
import socket
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# Where the page inside PTC Voice comes from. No other page may show the editor.
PTC_VOICE = "http://tauri.localhost https://tauri.localhost tauri://localhost"


def create_app(root: Path, key: str, token: str):
    from fastapi import FastAPI, Request, Response
    from fastapi.responses import JSONResponse
    from fastapi.staticfiles import StaticFiles

    from app.codeedit import CodeEditSettings, build_router, page_response
    from app.codeedit.files import PC_FOLDERS

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def only_ptc_voice(request: Request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        path = request.url.path
        allowed = host.rsplit(":", 1)[0] == "127.0.0.1" and (not origin or origin == f"http://{host}")
        if path.startswith("/api"):
            allowed = allowed and hmac.compare_digest(request.headers.get("x-studio-token", "").encode(), token.encode())
        elif path == "/code":
            allowed = allowed and hmac.compare_digest(request.query_params.get("key", "").encode(), key.encode())
        if not allowed:
            return JSONResponse({"detail": "เปิดหน้านี้ได้จาก PTC Voice เท่านั้น"}, 403)
        return await call_next(request)

    async def authorize(_: Request) -> None:
        """The check above has already seen the token, the Host and the Origin."""

    app.include_router(build_router(CodeEditSettings(
        root=root, data_dir=root / "local_data" / "code-edit", folders=PC_FOLDERS, mode="pc", busy_reason=lambda: None,
    ), authorize))
    app.mount("/static/code", StaticFiles(directory=root / "static" / "code"))

    @app.get("/code")
    async def code() -> Response:
        return page_response(studio_token=token, shown_in=PTC_VOICE)

    return app


def main() -> None:
    try:
        import uvicorn

        from app.codeedit.tuning import ensure_board_config

        ensure_board_config(ROOT)
        key, token = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        app = create_app(ROOT, key, token)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()  # Before the address is given out, or the first visit is refused
    except ModuleNotFoundError as exc:
        print(json.dumps({"error": f"คอมเครื่องนี้ยังขาดส่วนประกอบ {exc.name}"}), flush=True)
        return
    except Exception as exc:  # noqa: BLE001 - PTC Voice shows the reason
        print(json.dumps({"error": f"เปิดตัวแก้ไขไม่ได้: {exc}"}), flush=True)
        return

    def end_with_ptc_voice() -> None:
        sys.stdin.read()
        os._exit(0)

    threading.Thread(target=end_with_ptc_voice, daemon=True).start()
    print(json.dumps({"url": f"http://127.0.0.1:{listener.getsockname()[1]}/code?key={key}"}), flush=True)
    uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False)).run(sockets=[listener])


if __name__ == "__main__":
    main()
