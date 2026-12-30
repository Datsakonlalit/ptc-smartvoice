"""HTTP API of the code page: /api/code/*, and the page itself."""

import asyncio
import json
import logging
import secrets
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, ValidationError

from app.codeedit import access, checks, files, tuning
from app.codeedit.diff import file_diff
from app.codeedit.files import CodeEditError, CodeEditSettings
from app.codeedit.store import Changes, Store

logger = logging.getLogger(__name__)

PAGE_DIR = Path(__file__).resolve().parents[2] / "static" / "code"
MAX_BODY = 3 * files.MAX_BYTES
PYTHON_LOCKED = (
    "ไฟล์นี้ดูได้อย่างเดียว เพราะเครื่องนี้ยังไม่มีตัวป้องกันที่ย้อนกลับให้เองเมื่อแก้แล้วโปรแกรมเปิดไม่ขึ้น "
    "บนคอมที่มีโฟลเดอร์โปรเจกต์ พิมพ์ python tools/code_page_on.py ตามด้วย IP ของ Pi"
)
Model = TypeVar("Model", bound=BaseModel)


class UnlockBody(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class PathBody(BaseModel):
    path: str = Field(min_length=1, max_length=300)


class DraftBody(PathBody):
    text: str
    rev: str = Field(max_length=64)


class ValueBody(BaseModel):
    key: str = Field(min_length=1, max_length=300)
    value: str = Field(max_length=20)


class PublishBody(BaseModel):
    note: str = Field(min_length=1, max_length=200)
    fingerprint: str = Field(min_length=64, max_length=64)


class RestoreBody(BaseModel):
    version: str = Field(min_length=1, max_length=64)


async def read_body(request: Request, model: type[Model]) -> Model:
    """Read JSON only after the access checks, and never more than MAX_BODY."""
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise CodeEditError("ต้องส่งข้อมูลแบบ JSON", 415)
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise CodeEditError("ข้อมูลใหญ่เกินไป", 413)
    try:
        return model.model_validate_json(bytes(raw))
    except ValidationError as exc:
        raise CodeEditError("ข้อมูลไม่ครบหรือไม่ถูกต้อง", 422) from exc


class FriendlyRoute(APIRoute):
    """Turns refusals into {"detail": Thai text}."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except CodeEditError as exc:
                response = JSONResponse({"detail": str(exc)}, exc.status)
            except OSError as exc:
                logger.exception("Code page could not use a file")
                response = JSONResponse({"detail": f"อ่านหรือเขียนไฟล์ไม่ได้ ({exc.strerror})"}, 500)
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


def needs_restart(path: str) -> bool:
    return path.startswith("app/") and Path(path).suffix not in (".sh", ".md")


class CodePage:
    """State of one mounted page: its store and the job that is running."""

    def __init__(self, settings: CodeEditSettings) -> None:
        self.settings = settings
        self.store = Store(settings)
        self.unlocks = access.Unlocks(settings)
        self.job: dict[str, Any] = {"running": False}
        self.waiting_for = ""
        self._tasks: set[asyncio.Task[None]] = set()

    def enabled(self) -> bool:
        return self.settings.mode == "pc" or access.parse_hash(self.settings.password_hash()) is not None

    def python_locked(self) -> bool:
        return self.settings.mode == "pi" and not self.settings.guard_ready()

    def refuse_python(self, paths: list[str]) -> None:
        if self.python_locked() and any(needs_restart(p) for p in paths):
            raise CodeEditError(PYTHON_LOCKED, 403)

    def start(self, work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def start_job(self, kind: str, version: str = "") -> dict[str, Any]:
        if self.job["running"]:
            raise CodeEditError("กำลังตรวจอยู่ กรุณารอให้เสร็จก่อน", 409)
        self.store.refuse_if_not_ready()
        self.job = {
            "id": secrets.token_hex(4), "kind": kind, "running": True, "ok": False, "problems": [], "error": "",
            "fingerprint": "", "version": version,
        }
        return self.job

    async def check_drafts(self, job: dict[str, Any]) -> None:
        def work() -> None:
            job["fingerprint"] = self.store.fingerprint()
            conflicts = self.store.conflicts()
            job["problems"] = [
                checks.problem(p, 0, "ไฟล์นี้ถูกเปลี่ยนจากที่อื่นหลังจากเริ่มแก้ เปิดไฟล์แล้วเลือกว่าจะใช้ของใคร") for p in conflicts
            ] or checks.check_changes(self.settings, self.store.draft_changes())
            job["ok"] = not job["problems"]

        await self._finish_job(job, asyncio.to_thread(work))

    async def restore(self, job: dict[str, Any], changes: Changes, note: str, user: str) -> None:
        async def work() -> None:
            job["problems"] = await asyncio.to_thread(checks.check_changes, self.settings, changes)
            if not job["problems"]:
                done = await self.publish(changes, note, user, "restore")
                job["version"], job["ok"] = done["id"], True

        await self._finish_job(job, work())

    async def _finish_job(self, job: dict[str, Any], work: Awaitable[None]) -> None:
        try:
            await work
        except CodeEditError as exc:
            job["error"] = str(exc)
        except Exception:
            logger.exception("Code page job failed")
            job["error"] = "ตรวจไม่สำเร็จเพราะระบบขัดข้อง ลองอีกครั้ง โค้ดที่ใช้งานอยู่ไม่ได้ถูกเปลี่ยน"
        finally:
            job["running"] = False

    async def publish(self, changes: Changes, note: str, user: str, kind: str) -> dict[str, Any]:
        self.refuse_python(list(changes))
        restart = self.settings.restart is not None and any(needs_restart(p) for p in changes)
        busy = self.settings.busy_reason() if restart else None
        if busy:
            raise CodeEditError(busy, 409)
        done = await asyncio.to_thread(self.store.publish, changes, note, user, kind, restart)
        names = ", ".join(changes)[:400]
        self.settings.audit(user, f"CODE_{kind.upper()}", done["id"], "SUCCESS", f"{note} | {names}")
        if restart:
            self.start(self._restart_when_idle())
        return done

    async def _restart_when_idle(self) -> None:
        """Let the answer reach the browser, and let an announcement that just started finish first."""
        await asyncio.sleep(1)
        while reason := self.settings.busy_reason():
            self.waiting_for = reason
            await asyncio.sleep(2)
        self.waiting_for = ""
        if self.settings.restart:
            self.settings.restart()


def build_router(settings: CodeEditSettings, authorize: Callable[[Request], Awaitable[None]]) -> APIRouter:
    """authorize raises HTTPException(401) without a login and may set request.state.code_user."""
    page = CodePage(settings)
    store = page.store
    if settings.mode == "pc":
        store.recover_interrupted()

    def user_of(request: Request) -> str:
        return str(getattr(request.state, "code_user", "") or "PTC Voice")

    async def signed_in(request: Request) -> None:
        access.require_own_page(request)
        if settings.mode == "pi":
            access.require_safe_connection(request)
        await authorize(request)

    async def unlocked(request: Request) -> None:
        await signed_in(request)
        if settings.mode == "pi":
            if not page.enabled():
                raise CodeEditError("หน้าแก้ไขโค้ดยังไม่ได้เปิดใช้", 423)
            if not page.unlocks.is_open(request):
                raise CodeEditError("กรุณาใส่รหัสหน้าแก้โค้ด", 423)
        store.prepare()

    router = APIRouter(prefix="/api/code", tags=["code"], route_class=FriendlyRoute)
    private = APIRouter(route_class=FriendlyRoute, dependencies=[Depends(unlocked)])

    @router.get("/state", dependencies=[Depends(signed_in)])
    async def state(request: Request) -> dict[str, Any]:
        result: dict[str, Any] = {"mode": settings.mode, "enabled": page.enabled(), "unlocked": settings.mode == "pc"}
        if settings.mode == "pi" and result["enabled"]:
            result["unlocked"] = page.unlocks.is_open(request, renew=False)
        if not result["unlocked"]:
            return result
        latest = next(iter(store.versions()), None)
        job = dict(page.job)
        if job.get("ok") and job["kind"] == "check":
            job["ok"] = await asyncio.to_thread(store.fingerprint) == job["fingerprint"]
            job["outdated"] = not job["ok"]
        return result | {
            "python_locked": PYTHON_LOCKED if page.python_locked() else "",
            "busy": settings.busy_reason() or "",
            "job": job,
            "pending": store.pending() is not None,
            "waiting_for": page.waiting_for,
            "latest": latest,
        }

    @router.post("/unlock", dependencies=[Depends(signed_in)])
    async def unlock(request: Request, response: Response) -> dict[str, bool]:
        body = await read_body(request, UnlockBody)
        if settings.mode == "pi":
            if not page.enabled():
                raise CodeEditError("หน้าแก้ไขโค้ดยังไม่ได้เปิดใช้", 423)
            store.prepare()
            await page.unlocks.unlock(request, response, body.password, user_of(request))
        return {"unlocked": True}

    @router.post("/lock", dependencies=[Depends(signed_in)])
    async def lock(request: Request, response: Response) -> dict[str, bool]:
        page.unlocks.lock(request, response)
        settings.audit(user_of(request), "CODE_LOCK", "", "SUCCESS", "")
        return {"unlocked": False}

    @private.get("/files")
    async def list_all() -> dict[str, Any]:
        found = await asyncio.to_thread(files.list_files, settings)
        conflicts = set(await asyncio.to_thread(store.conflicts))
        drafts = [{"path": d["path"], "at": d["at"], "conflict": d["path"] in conflicts} for d in store.drafts()]
        for item in found:
            item["locked"] = page.python_locked() and needs_restart(item["path"])
        return {"files": found, "drafts": drafts}

    @private.get("/file")
    async def open_file(path: str) -> dict[str, Any]:
        live = files.read_live(settings, path)
        draft = store.draft(path)
        if live is None and draft is None:
            raise CodeEditError("ไม่พบไฟล์นี้", 404)
        text = files.to_text(live) if live is not None else ""
        return {
            "path": path,
            "live": text,
            "is_new": live is None,
            "text": draft["text"] if draft else text,
            "rev": draft["rev"] if draft else "",
            "conflict": bool(draft) and draft["base"] != store.live_sha(path),
            "locked": page.python_locked() and needs_restart(path),
        }

    @private.get("/search")
    async def search(q: str) -> dict[str, Any]:
        query = q.strip()
        if not 2 <= len(query) <= 100:
            raise CodeEditError("พิมพ์คำที่ต้องการค้นหาอย่างน้อย 2 ตัวอักษร", 422)
        return {"hits": await asyncio.to_thread(files.search, settings, query)}

    @private.put("/draft")
    async def save_draft(request: Request) -> dict[str, Any]:
        body = await read_body(request, DraftBody)
        page.refuse_python([body.path])
        draft = await asyncio.to_thread(store.save_draft, body.path, body.text, body.rev, user_of(request))
        return {"rev": draft["rev"] if draft else "", "at": draft["at"] if draft else ""}

    @private.post("/draft/discard")
    async def discard(request: Request) -> dict[str, bool]:
        store.discard_draft((await read_body(request, PathBody)).path)
        return {"ok": True}

    @private.post("/draft/keep-mine")
    async def keep_mine(request: Request) -> dict[str, bool]:
        store.keep_mine((await read_body(request, PathBody)).path)
        return {"ok": True}

    @private.get("/values")
    async def list_values() -> dict[str, Any]:
        def build() -> list[dict[str, Any]]:
            found = []
            for value in tuning.VALUES:
                try:
                    live = files.to_text(files.read_live(settings, value.path) or b"")
                except CodeEditError:
                    continue  # the Pi has no ESP32 source
                draft = store.draft(value.path)
                item = tuning.describe(value, live, draft["text"] if draft else live)
                if item:
                    found.append(item | {"locked": page.python_locked() and needs_restart(value.path)})
            return found

        return {"values": await asyncio.to_thread(build), "step_files": tuning.STEP_FILES}

    @private.put("/values")
    async def set_value(request: Request) -> dict[str, bool]:
        body = await read_body(request, ValueBody)
        value = tuning.get(body.key)
        page.refuse_python([value.path])

        def save() -> None:
            draft = store.draft(value.path)
            live = files.to_text(files.read_live(settings, value.path) or b"")
            text = tuning.change(value, draft["text"] if draft else live, body.value.strip())
            store.save_draft(value.path, text, draft["rev"] if draft else "", user_of(request))

        await asyncio.to_thread(save)
        return {"ok": True}

    @private.get("/diff")
    async def draft_diff() -> dict[str, Any]:
        def build() -> list[dict[str, Any]]:
            result = []
            for draft in store.drafts():
                live = files.read_live(settings, draft["path"])
                result.append(file_diff(draft["path"], files.to_text(live) if live is not None else None, draft["text"]))
            return result

        found = await asyncio.to_thread(build)
        return {"files": found, "restart": settings.restart is not None and any(needs_restart(f["path"]) for f in found)}

    @private.post("/check")
    async def check() -> dict[str, Any]:
        if not store.drafts():
            raise CodeEditError("ยังไม่มีไฟล์ที่แก้", 409)
        job = page.start_job("check")
        page.start(page.check_drafts(job))
        return {"job": job["id"]}

    @private.post("/publish")
    async def publish(request: Request) -> dict[str, Any]:
        body = await read_body(request, PublishBody)
        note = " ".join(body.note.split())
        if not note:
            raise CodeEditError("กรุณาเขียนสั้น ๆ ว่าแก้อะไร", 422)
        job = page.job
        if job["running"] or not job.get("ok") or job["kind"] != "check":
            raise CodeEditError("ต้องกดตรวจให้ผ่านก่อนใช้งานจริง", 409)
        store.refuse_if_not_ready()
        # The changes are read before the fingerprint: a draft saved in between makes the comparison fail.
        changes = store.draft_changes()
        current = await asyncio.to_thread(store.fingerprint)
        if not secrets.compare_digest(current, job["fingerprint"]) or not secrets.compare_digest(current, body.fingerprint):
            raise CodeEditError("มีการแก้ไฟล์หลังจากตรวจ กรุณากดตรวจอีกครั้ง", 409)
        done = await page.publish(changes, note, user_of(request), "publish")
        page.job = {"running": False}
        return {"version": done["id"], "restarting": done["restart"]}

    @private.get("/versions")
    async def versions() -> dict[str, Any]:
        return {"versions": store.versions()}

    @private.get("/versions/{version_id}/diff")
    async def version_diff(version_id: str) -> dict[str, Any]:
        version = store.version(version_id)
        if version is None:
            raise CodeEditError("ไม่พบรุ่นนี้แล้ว", 404)

        def side(name: str, path: str) -> str | None:
            raw = store.saved_bytes(version_id, name, path)
            return files.to_text(raw) if raw is not None else None

        return {"files": [
            await asyncio.to_thread(file_diff, f["path"], side("before", f["path"]), side("after", f["path"]))
            for f in version["files"]
        ]}

    @private.post("/restore")
    async def restore(request: Request) -> dict[str, Any]:
        body = await read_body(request, RestoreBody)
        changes = await asyncio.to_thread(store.restore_changes, body.version)
        page.refuse_python(list(changes))
        target = store.version(body.version)
        note = f"ย้อนกลับไปรุ่น: {target['note']}" if target else "ย้อนกลับไปก่อนการแก้ครั้งแรก"
        job = page.start_job("restore")
        page.start(page.restore(job, changes, note[:200], user_of(request)))
        return {"job": job["id"]}

    router.include_router(private)
    return router


def page_response(studio_token: str = "", shown_in: str = "") -> HTMLResponse:
    """The page with a strict content policy. Programs on a computer pass their token; the Pi passes nothing.

    shown_in: the only pages that may show it in a frame (PTC Voice)."""
    newest = max(int(p.stat().st_mtime) for p in PAGE_DIR.iterdir() if p.is_file())
    html = (PAGE_DIR / "index.html").read_text("utf-8").replace("{{v}}", str(newest))
    if shown_in:
        html = html.replace("<body>", '<body class="embedded">')
    nonce = ""
    if studio_token:
        value = secrets.token_urlsafe(16)
        nonce = f" 'nonce-{value}'"
        token = json.dumps(studio_token).replace("<", "\\u003c")
        html = html.replace("<!--studio-token-->", f'<script nonce="{value}">window.STUDIO_TOKEN={token}</script>')
    ancestors = shown_in or "'none'"
    policy = (
        f"default-src 'none'; script-src 'self'{nonce}; style-src 'self'; img-src 'self' data:; font-src 'self'; "
        f"connect-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors {ancestors}"
    )
    return HTMLResponse(html, headers={
        "Content-Security-Policy": policy, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    })
