import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from typing import Any

from fastapi import Request


SESSION_COOKIE_NAME = "pa_session"
SESSION_TTL_SECONDS = 12 * 3600
_FALLBACK_SESSION_SECRET = secrets.token_hex(32)


def _is_trusted_proxy_peer(host: str) -> bool:
    clean = (host or "").strip()
    if clean in ("127.0.0.1", "::1", "localhost", "testclient"):
        return True
    try:
        return bool(ipaddress.ip_address(clean).is_loopback)
    except ValueError:
        return False


def _sanitize_ip_candidate(candidate: str) -> str | None:
    clean = (candidate or "").strip()
    if not clean or len(clean) > 64:
        return None
    try:
        return str(ipaddress.ip_address(clean))
    except ValueError:
        return None


def get_client_ip(request: Request) -> str:
    peer_host = request.client.host if (request.client and request.client.host) else ""
    if _is_trusted_proxy_peer(peer_host):
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            valid = _sanitize_ip_candidate(forwarded.split(",")[0])
            if valid:
                return valid
        cf_ip = request.headers.get("cf-connecting-ip", "").strip()
        if cf_ip:
            valid = _sanitize_ip_candidate(cf_ip)
            if valid:
                return valid
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            valid = _sanitize_ip_candidate(real_ip)
            if valid:
                return valid
    if peer_host:
        valid_peer = _sanitize_ip_candidate(peer_host)
        if valid_peer:
            return valid_peer
        if peer_host in ("localhost", "testclient"):
            return peer_host
    return "unknown"


def is_trusted_local_request(request: Request) -> bool:
    for hdr in ("x-forwarded-for", "cf-connecting-ip", "x-real-ip", "tailscale-funnel-request", "forwarded"):
        if request.headers.get(hdr, "").strip():
            return False
    host = request.client.host if (request.client and request.client.host) else ""
    if not host or host in ("testclient", "localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_loopback or ip.is_private)
    except ValueError:
        return False


def verify_api_key(provided: str | None, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.strip(), expected.strip())


def verify_node_token(provided: str | None, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.strip(), expected.strip())


def verify_admin_credentials(username: str, password: str, cfg: dict[str, Any]) -> bool:
    expected_user = str(cfg.get("admin_username", "admin"))
    if not hmac.compare_digest(username or "", expected_user):
        return False
    pwd_hash = str(cfg.get("admin_password_hash", "") or "").strip()
    if pwd_hash:
        if pwd_hash.startswith("pbkdf2_sha256$"):
            parts = pwd_hash.split("$")
            if len(parts) != 4:
                return False
            try:
                iterations = int(parts[1])
            except ValueError:
                return False
            salt = parts[2].encode("utf-8")
            expected_hex = parts[3]
            derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations).hex()
            return hmac.compare_digest(derived, expected_hex)
        if pwd_hash.startswith("sha256$"):
            expected_hex = pwd_hash.split("$", 1)[1]
            derived = hashlib.sha256(password.encode("utf-8")).hexdigest()
            return hmac.compare_digest(derived, expected_hex)
        derived = hashlib.sha256(password.encode("utf-8")).hexdigest()
        return hmac.compare_digest(derived, pwd_hash)
    expected_pwd = str(cfg.get("admin_password", "") or "")
    if not expected_pwd:
        return False
    return hmac.compare_digest(password or "", expected_pwd)


def get_session_secret(cfg: dict[str, Any]) -> str:
    secret = str(cfg.get("session_secret", "") or "").strip()
    return secret if secret else _FALLBACK_SESSION_SECRET


def create_session_cookie(
    username: str,
    secret: str,
    ttl_seconds: int = SESSION_TTL_SECONDS,
    now: int | None = None,
) -> str:
    issued_at = int(time.time()) if now is None else int(now)
    payload = {"u": username, "exp": issued_at + int(ttl_seconds)}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii")
    sig = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_session_cookie(
    token: str | None,
    secret: str,
    now: int | None = None,
) -> dict[str, Any] | None:
    if not token or "." not in token or not secret:
        return None
    b64, sig = token.rsplit(".", 1)
    expected_sig = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        raw = base64.urlsafe_b64decode(b64.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or "u" not in data or "exp" not in data:
        return None
    current_ts = int(time.time()) if now is None else int(now)
    if int(data["exp"]) <= current_ts:
        return None
    return data


def is_auth_required(request: Request, cfg: dict[str, Any]) -> bool:
    if not is_trusted_local_request(request):
        return True
    has_admin_pwd = bool(cfg.get("admin_password") or cfg.get("admin_password_hash"))
    return has_admin_pwd


class LoginRateLimiter:
    def __init__(self, max_attempts: int = 5, lockout_seconds: int = 300, max_tracked_ips: int = 2048) -> None:
        self.max_attempts = max_attempts
        self.lockout_seconds = lockout_seconds
        self.max_tracked_ips = max(1, int(max_tracked_ips))
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    def clear(self) -> None:
        self._failures.clear()
        self._locked_until.clear()

    def tracked_count(self) -> int:
        return len(set(self._failures.keys()) | set(self._locked_until.keys()))

    def _prune(self, ts: float) -> None:
        expired_locks = [k for k, until in self._locked_until.items() if until <= ts]
        for k in expired_locks:
            self._locked_until.pop(k, None)
            self._failures.pop(k, None)

        window_start = ts - self.lockout_seconds
        stale_keys = []
        for k, attempts in self._failures.items():
            recent = [t for t in attempts if t >= window_start]
            if recent:
                self._failures[k] = recent
            elif k not in self._locked_until:
                stale_keys.append(k)
        for k in stale_keys:
            self._failures.pop(k, None)

        all_keys = set(self._failures.keys()) | set(self._locked_until.keys())
        overflow = len(all_keys) - self.max_tracked_ips
        if overflow > 0:
            ranked = sorted(
                all_keys,
                key=lambda k: (
                    1 if k in self._locked_until else 0,
                    self._locked_until.get(k, max(self._failures.get(k, [0.0]))),
                ),
            )
            for k in ranked[:overflow]:
                self._failures.pop(k, None)
                self._locked_until.pop(k, None)

    def is_locked(self, key: str, now: float | None = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        until = self._locked_until.get(key, 0.0)
        if until > ts:
            return True, max(1, int(until - ts))
        if key in self._locked_until:
            self._locked_until.pop(key, None)
            self._failures.pop(key, None)
        return False, 0

    def record_failure(self, key: str, now: float | None = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        self._prune(ts)
        locked, rem = self.is_locked(key, now=ts)
        if locked:
            return True, rem
        window_start = ts - self.lockout_seconds
        attempts = [t for t in self._failures.get(key, []) if t >= window_start]
        attempts.append(ts)
        self._failures[key] = attempts
        if len(attempts) >= self.max_attempts:
            self._locked_until[key] = ts + self.lockout_seconds
            self._prune(ts)
            return True, self.lockout_seconds
        self._prune(ts)
        return False, 0

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)
        self._locked_until.pop(key, None)
