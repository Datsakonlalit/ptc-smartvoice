"""Who may use the page: private or encrypted connection, admin session, and the separate code password."""

import asyncio
import hashlib
import hmac
import re
import secrets
import time
from pathlib import Path
from typing import Any

from fastapi import Request, Response

from app.api import security
from app.codeedit.files import CodeEditError, CodeEditSettings, sha256
from app.codeedit.store import read_json, write_json

COOKIE = "pa_code"
IDLE_SECONDS = 30 * 60
MIN_ROUNDS = 200_000
MAX_ROUNDS = 5_000_000
_HASH = re.compile(r"pbkdf2_sha256\$(\d{6,7})\$([A-Za-z0-9._-]{8,64})\$([0-9a-f]{64})")
_PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "forwarded", "x-real-ip", "cf-connecting-ip", "tailscale-funnel-request")


def parse_hash(stored: str) -> tuple[int, bytes, str] | None:
    match = _HASH.fullmatch(stored)
    if not match or not MIN_ROUNDS <= int(match[1]) <= MAX_ROUNDS:
        return None
    return int(match[1]), match[2].encode(), match[3]


def password_matches(password: str, stored: str) -> bool:
    parsed = parse_hash(stored)
    if parsed is None:
        return False
    rounds, salt, expected = parsed
    return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds).hex(), expected)


def is_https(request: Request) -> bool:
    """uvicorn already applies X-Forwarded-Proto from 127.0.0.1; the second test covers servers that do not."""
    if request.url.scheme == "https":
        return True
    peer = request.client.host if request.client else ""
    return peer in ("127.0.0.1", "::1") and request.headers.get("x-forwarded-proto", "").strip().lower() == "https"


def require_safe_connection(request: Request) -> None:
    if is_https(request):
        return
    if any(request.headers.get(name) for name in _PROXY_HEADERS) or not security.is_trusted_local_request(request):
        raise CodeEditError("จากนอกเครือข่ายวิทยาลัย ต้องเปิดหน้านี้ผ่านลิงก์ที่ขึ้นต้นด้วย https เท่านั้น", 403)


def require_own_page(request: Request) -> None:
    """Another website cannot send this header, and browsers say where a request comes from."""
    if request.headers.get("x-code-edit") != "1" or request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise CodeEditError("คำสั่งนี้ไม่ได้มาจากหน้าแก้ไขโค้ด", 403)


def session_id(request: Request) -> str:
    return sha256((request.cookies.get(security.SESSION_COOKIE_NAME) or "").encode())


class Unlocks:
    """Open unlocks, kept in a file (hashes only) because publishing Python restarts the program."""

    def __init__(self, settings: CodeEditSettings) -> None:
        self._settings = settings
        self._file: Path = settings.data_dir / "unlocks.json"
        self._verifying = asyncio.Lock()
        self.limiter = security.LoginRateLimiter(max_attempts=5, lockout_seconds=300)

    def _load(self) -> dict[str, Any]:
        now = time.time()
        # The clock of a Pi can jump back after start-up, so a time in the future is not trusted either.
        entries = (read_json(self._file) or {}).items()
        return {
            k: v for k, v in entries
            if isinstance(v, dict) and isinstance(v.get("used"), (int, float)) and abs(now - v["used"]) <= IDLE_SECONDS
        }

    def is_open(self, request: Request, *, renew: bool = True) -> bool:
        token = request.cookies.get(COOKIE) or ""
        entries = self._load()
        entry = entries.get(sha256(token.encode()))
        if not token or entry is None or not hmac.compare_digest(entry["session"], session_id(request)):
            return False
        # A changed or removed password closes every unlock made with the old one.
        if not hmac.compare_digest(entry["password"], sha256(self._settings.password_hash().encode())):
            return False
        if renew and time.time() - entry["used"] > 60:
            entry["used"] = time.time()
            write_json(self._file, entries)
        return True

    async def unlock(self, request: Request, response: Response, password: str, user: str) -> None:
        """Check the password and set the cookie. One global limit: addresses are easy to change, the password is not."""
        ip = security.get_client_ip(request)
        if self._verifying.locked():
            raise CodeEditError("กำลังตรวจรหัสอยู่ กรุณารอสักครู่", 429)
        async with self._verifying:
            locked, wait = self.limiter.is_locked("all")
            if locked:
                raise CodeEditError(f"ใส่รหัสผิดหลายครั้ง กรุณารอ {wait // 60 + 1} นาที", 429)
            stored = self._settings.password_hash()
            if not await asyncio.to_thread(password_matches, password, stored):
                now_locked, _ = self.limiter.record_failure("all")
                self._settings.audit(user, "CODE_UNLOCK", ip, "LOCKED" if now_locked else "DENIED", "wrong password")
                raise CodeEditError("รหัสหน้าแก้โค้ดไม่ถูกต้อง", 403)
            if self._settings.is_login_password(password):
                self._settings.audit(user, "CODE_UNLOCK", ip, "DENIED", "same as the login password")
                raise CodeEditError("รหัสนี้ซ้ำกับรหัสเข้าสู่ระบบ กรุณาตั้งรหัสหน้าแก้โค้ดใหม่ให้ต่างกัน", 403)
            self.limiter.reset("all")
        token = secrets.token_urlsafe(32)
        entry = {"session": session_id(request), "password": sha256(stored.encode()), "used": time.time()}
        write_json(self._file, {**self._load(), sha256(token.encode()): entry})
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=is_https(request), path="/api/code")
        self._settings.audit(user, "CODE_UNLOCK", ip, "SUCCESS", "")

    def lock(self, request: Request, response: Response) -> None:
        entries = self._load()
        if entries.pop(sha256((request.cookies.get(COOKIE) or "").encode()), None):
            write_json(self._file, entries)
        response.delete_cookie(COOKIE, path="/api/code")
