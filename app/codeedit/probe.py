"""Call the running app from inside its own process, through all of its middleware and without a port."""

import asyncio
from typing import Any

Reply = tuple[int, dict[str, str], bytes]


async def call(app: Any, method: str, path: str, headers: dict[str, str] | None = None, body: bytes = b"") -> Reply:
    sent = {"host": "127.0.0.1", "content-length": str(len(body)), **(headers or {})}
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in sent.items()],
        "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8000),
    }
    status, reply_headers, chunks = 500, {}, []
    messages = iter([{"type": "http.request", "body": body, "more_body": False}])

    async def receive() -> dict[str, Any]:
        message = next(messages, None)
        if message is None:
            await asyncio.Event().wait()  # like a browser that stays connected; the server cancels this
        return message or {}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status, reply_headers
        if message["type"] == "http.response.start":
            status = message["status"]
            reply_headers = {k.decode().lower(): v.decode("latin-1") for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status, reply_headers, b"".join(chunks)


# Pages and data the operator needs every day. All of them only read.
READ_PATHS = (
    "/", "/login", "/code", "/api/health", "/api/init", "/api/status", "/api/schedules",
    "/api/presets", "/api/holidays", "/api/nodes", "/api/logs", "/api/system/settings",
)


async def broken_paths(app: Any, cookie: str) -> list[str]:
    """Paths that do not answer properly for a signed-in user."""
    broken = []
    for path in READ_PATHS:
        try:
            status, _, _ = await call(app, "GET", path, {"cookie": cookie})
        except Exception as exc:
            broken.append(f"{path} ({type(exc).__name__}: {exc})")
            continue
        if status != 200:
            broken.append(f"{path} ({status})")
    return broken
