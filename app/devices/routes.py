"""API เพิ่มบอร์ดใหม่: /api/devices/*

หน้าเว็บสร้างรหัส -> บอร์ดใหม่ส่งรหัสมาที่ /claim -> ได้ค่าตั้งค่าแล้วต่อ /ws/node/{node_id}
"""

import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api import security
from app.core import config
from app.db import database
from app.devices.catalog import DEVICE_KINDS
from app.devices.pairing import PairingError, PairingStore
from app.services.node_hub import get_node_hub

# A board has no login yet, so these paths are open. The one-time code is the secret.
PUBLIC_PATHS = {"/api/devices/claim", "/api/devices/install.sh", "/api/devices/agent.py"}

_INSTALLER = Path(__file__).with_name("install_pi.sh")
_PI_AGENT = Path(__file__).resolve().parents[1] / "services" / "child_agent_lite.py"

pairings = PairingStore()
claim_limiter = security.LoginRateLimiter(max_attempts=10, lockout_seconds=300)


class PairingRequest(BaseModel):
    kind: Literal["esp32", "pi"]
    name: str = Field(min_length=1, max_length=80)
    gpio_pin: str = Field(default="", max_length=8)


class ClaimRequest(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    device_id: str = Field(min_length=4, max_length=64)


def _next_node_id(prefix: str) -> str:
    used = {str(n["node_id"]) for n in database.list_nodes()}
    used |= set(get_node_hub().get_online_node_ids()) | pairings.reserved_node_ids()
    number = 1
    while f"{prefix}-{number}" in used:
        number += 1
    return f"{prefix}-{number}"


def _install_command(master_url: str, code: str) -> str:
    return f"curl -fsSL {master_url}/api/devices/install.sh | sudo bash -s -- --master {master_url} --code {code}"


def build_router(network_info: Callable[[], Awaitable[dict[str, Any]]]) -> APIRouter:
    """network_info returns the LAN and Tailscale addresses of this master."""
    router = APIRouter(prefix="/api/devices", tags=["devices"])

    @router.get("/kinds")
    async def list_kinds():
        return {"kinds": [{"kind": k, "label": v["label"]} for k, v in DEVICE_KINDS.items()]}

    @router.post("/pairings")
    async def create_pairing(req: PairingRequest, request: Request):
        if not config.load_runtime_config()["node_token"]:
            raise HTTPException(409, "เครื่องแม่ยังไม่ได้ตั้ง NODE_TOKEN ในไฟล์ .env จึงเพิ่มบอร์ดไม่ได้")
        name = " ".join("".join(ch if ch.isprintable() else " " for ch in req.name).split())
        if not name:
            raise HTTPException(400, "กรุณาตั้งชื่อโซน")
        if any(str(n.get("name") or "").strip().lower() == name.lower() for n in database.list_nodes()):
            raise HTTPException(409, f"มีโซนชื่อ '{name}' อยู่แล้ว กรุณาใช้ชื่ออื่น")
        pin = req.gpio_pin.strip().upper()
        if pin and not re.fullmatch(r"P[A-Z]\d{1,2}|GPIO\d{1,2}", pin):
            raise HTTPException(400, "ขารีเลย์ต้องเป็นแบบ PA20 (Orange Pi) หรือ GPIO17 (Raspberry Pi)")
        try:
            item = pairings.create(req.kind, _next_node_id(DEVICE_KINDS[req.kind]["id_prefix"]), name, pin)
        except PairingError as exc:
            raise HTTPException(429, str(exc)) from exc

        net = await network_info()
        port = (request.scope.get("server") or ("", 8000))[1] or 8000
        lan_ip = str(net.get("lan_ip") or "")
        urls = {
            "lan": f"http://{lan_ip}:{port}" if lan_ip and not lan_ip.startswith("127.") else "",
            "remote": str(net.get("funnel_url") or ""),
        }
        database.log_audit("web_operator", "DEVICE_PAIRING_CREATED", item.node_id, "SUCCESS", f"kind={item.kind}, name={name}")
        return {
            "code": item.code,
            "kind": item.kind,
            "node_id": item.node_id,
            "name": item.name,
            "expires_in": pairings.seconds_left(item),
            "master_urls": urls,
            "install_commands": {k: _install_command(u, item.code) if u and item.kind == "pi" else "" for k, u in urls.items()},
        }

    @router.get("/pairings/{code}")
    async def pairing_status(code: str):
        item = pairings.get(code)
        if item is None:
            raise HTTPException(404, "รหัสหมดอายุแล้ว กรุณาสร้างใหม่")
        online = bool(item.claimed_by) and item.node_id in get_node_hub().get_online_node_ids()
        return {
            "state": "online" if online else ("claimed" if item.claimed_by else "waiting"),
            "node_id": item.node_id,
            "name": item.name,
            "expires_in": pairings.seconds_left(item),
        }

    @router.post("/claim")
    async def claim(req: ClaimRequest, request: Request):
        ip = security.get_client_ip(request)
        locked, retry_after = claim_limiter.is_locked(ip)
        if locked:
            raise HTTPException(429, f"ใส่รหัสผิดหลายครั้ง กรุณารอ {retry_after} วินาที", headers={"Retry-After": str(retry_after)})
        try:
            item = pairings.claim(req.code, req.device_id.strip().upper())
        except PairingError as exc:
            claim_limiter.record_failure(ip)
            database.log_audit("device", "DEVICE_PAIRING_CLAIM", ip, "DENIED", str(exc))
            raise HTTPException(403, str(exc)) from exc
        claim_limiter.reset(ip)
        database.log_audit("device", "DEVICE_PAIRING_CLAIM", item.node_id, "SUCCESS", f"ip={ip}")
        return {
            "node_id": item.node_id,
            "node_name": item.name,
            "gpio_pin": item.gpio_pin,
            "node_token": config.load_runtime_config()["node_token"],
        }

    def _script(path: Path) -> Response:
        # Always LF: the file may have been edited on Windows, and bash rejects CRLF.
        return Response(path.read_bytes().replace(b"\r\n", b"\n"), media_type="text/plain; charset=utf-8", headers={"Cache-Control": "no-store"})

    @router.get("/install.sh")
    async def pi_installer():
        return _script(_INSTALLER)

    @router.get("/agent.py")
    async def pi_agent():
        return _script(_PI_AGENT)

    return router
