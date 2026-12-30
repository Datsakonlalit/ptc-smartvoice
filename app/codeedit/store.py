"""Drafts, versions and the publish step. setup/code-guard/guard.py reads the same version folders.

data_dir/drafts/<hash>.json      one unpublished change
data_dir/versions/<id>/          meta.json, before/<path>, after/<path>
data_dir/pending.json            a publish that is not confirmed healthy yet
"""

import json
import logging
import secrets
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from app.codeedit import files
from app.codeedit.files import CodeEditError, CodeEditSettings, sha256

logger = logging.getLogger(__name__)

KEEP_VERSIONS = 20
MAX_DRAFTS = 50
MIN_FREE_BYTES = 50 * 1024 * 1024
UPDATE_LOCK_SECONDS = 1800
Changes = dict[str, bytes | None]


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json(path: Path, data: dict[str, Any]) -> None:
    files.write_atomic(path, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"), 0o600)


class Store:
    def __init__(self, settings: CodeEditSettings) -> None:
        self.settings = settings
        self.drafts_dir = settings.data_dir / "drafts"
        self.versions_dir = settings.data_dir / "versions"
        self.marker = settings.data_dir / "pending.json"
        self.update_lock = settings.data_dir / "update-in-progress"
        self._lock = threading.RLock()

    def prepare(self) -> None:
        for folder in (self.settings.data_dir, self.drafts_dir, self.versions_dir):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)

    # ---- drafts ----

    def _draft_file(self, path: str) -> Path:
        return self.drafts_dir / f"{sha256(path.encode('utf-8'))[:32]}.json"

    def draft(self, path: str) -> dict[str, Any] | None:
        found = read_json(self._draft_file(path))
        return found if found and found.get("path") == path else None

    def drafts(self) -> list[dict[str, Any]]:
        found = [read_json(p) for p in self.drafts_dir.glob("*.json")]
        return sorted((d for d in found if d and "path" in d and "text" in d), key=lambda d: d["path"])

    def live_sha(self, path: str) -> str:
        """Hash of the live file, or an empty string when there is none."""
        raw = files.read_live(self.settings, path)
        return sha256(raw) if raw is not None else ""

    def save_draft(self, path: str, text: str, rev: str, user: str) -> dict[str, Any] | None:
        """Save unpublished text. rev is the revision the browser last saw ("" = no draft yet)."""
        with self._lock:
            live = files.read_live(self.settings, path)
            if len(text.encode("utf-8")) > files.MAX_BYTES:
                raise CodeEditError("ไฟล์ใหญ่เกิน 1 MB", 413)
            old = self.draft(path)
            if (old["rev"] if old else "") != rev:
                raise CodeEditError("ไฟล์นี้ถูกแก้จากอีกหน้าต่างหนึ่ง กรุณาโหลดไฟล์ใหม่", 409)
            if live is not None and files.to_text(live) == text:
                files.patiently(lambda: self._draft_file(path).unlink(missing_ok=True))
                return None
            if old is None and len(list(self.drafts_dir.glob("*.json"))) >= MAX_DRAFTS:
                raise CodeEditError(f"แก้ค้างไว้ครบ {MAX_DRAFTS} ไฟล์แล้ว กรุณาใช้งานจริงหรือยกเลิกบางไฟล์ก่อน", 409)
            draft = {
                "path": path,
                "text": text,
                "base": old["base"] if old else (sha256(live) if live is not None else ""),
                "rev": secrets.token_hex(8),
                "at": datetime.now().isoformat(timespec="seconds"),
                "by": user,
            }
            write_json(self._draft_file(path), draft)
            return draft

    def discard_draft(self, path: str) -> None:
        with self._lock:
            files.patiently(lambda: self._draft_file(path).unlink(missing_ok=True))

    def keep_mine(self, path: str) -> None:
        """The user saw that the live file changed and wants their own text anyway."""
        with self._lock:
            draft = self.draft(path)
            if draft is None:
                raise CodeEditError("ไม่พบไฟล์ที่แก้ค้างไว้", 404)
            write_json(self._draft_file(path), {**draft, "base": self.live_sha(path)})

    def conflicts(self) -> list[str]:
        return [d["path"] for d in self.drafts() if self.live_sha(d["path"]) != d["base"]]

    def draft_changes(self) -> Changes:
        return {d["path"]: files.to_bytes(d["text"], files.read_live(self.settings, d["path"])) for d in self.drafts()}

    def fingerprint(self) -> str:
        """Identifies exactly these drafts on top of exactly this program."""
        parts = [f"{d['path']}\n{d['base']}\n{sha256(d['text'].encode('utf-8'))}" for d in self.drafts()]
        return sha256("\n".join([files.tree_signature(self.settings), *parts]).encode("utf-8"))

    # ---- versions ----

    def version(self, version_id: str) -> dict[str, Any] | None:
        return next((v for v in self.versions() if v["id"] == version_id), None)

    def versions(self) -> list[dict[str, Any]]:
        """Newest first."""
        if not self.versions_dir.is_dir():
            return []
        found = (read_json(p / "meta.json") for p in sorted(self.versions_dir.iterdir(), reverse=True) if p.is_dir())
        return [v for v in found if v and "id" in v and "files" in v]

    def saved_bytes(self, version_id: str, side: str, path: str) -> bytes | None:
        saved = self.versions_dir / version_id / side / path
        return saved.read_bytes() if saved.is_file() else None

    def pending(self) -> dict[str, Any] | None:
        return read_json(self.marker) or ({} if self.marker.exists() else None)

    def refuse_if_not_ready(self) -> None:
        if self.marker.exists():
            raise CodeEditError("กำลังเปิดใช้รุ่นก่อนหน้าอยู่ กรุณารอให้เสร็จก่อน", 409)
        try:
            age = time.time() - self.update_lock.stat().st_mtime
        except OSError:
            return
        if abs(age) < UPDATE_LOCK_SECONDS:
            raise CodeEditError("กำลังอัปเดตโปรแกรมผ่านเครือข่ายอยู่ กรุณารอให้เสร็จก่อน", 409)

    def restore_changes(self, version_id: str) -> Changes:
        """Files that bring the program back to how it was right after a version ("start" = before all)."""
        history = self.versions()
        if version_id != "start" and self.version(version_id) is None:
            raise CodeEditError("ไม่พบรุ่นนี้แล้ว", 404)
        changes: Changes = {}
        for version in history:
            if version["id"] == version_id:
                break
            if version["status"] != "live":
                continue
            for item in version["files"]:
                if item["path"] not in changes and self.live_sha(item["path"]) != item["after_sha"]:
                    raise CodeEditError(f"ไฟล์ {item['path']} ถูกเปลี่ยนจากที่อื่นหลังจากนั้น เช่น มีการอัปเดตโปรแกรม จึงย้อนกลับให้ไม่ได้", 409)
                before = self.saved_bytes(version["id"], "before", item["path"])
                if (sha256(before) if before is not None else "") != item["before_sha"]:
                    raise CodeEditError("ไฟล์สำรองของรุ่นนี้เสียหาย จึงย้อนกลับให้ไม่ได้", 409)
                changes[item["path"]] = before
        changes = {p: data for p, data in changes.items() if (sha256(data) if data is not None else "") != self.live_sha(p)}
        if not changes:
            raise CodeEditError("ตอนนี้ใช้รุ่นนี้อยู่แล้ว", 409)
        return changes

    def publish(self, changes: Changes, note: str, user: str, kind: str, restart: bool) -> dict[str, Any]:
        """Save a version, then replace the live files. Any error puts the old files back."""
        with self._lock:
            self.refuse_if_not_ready()
            if shutil.disk_usage(self.settings.data_dir).free < MIN_FREE_BYTES:
                raise CodeEditError("พื้นที่ในเครื่องเหลือน้อยเกินไป กรุณาลบไฟล์ที่ไม่ใช้ก่อน", 507)
            version = self._save_version(changes, note, user, kind, restart)
            self._set_marker(version["id"], "applying")
            try:
                for path, data in changes.items():
                    self._write_live(path, data)
                if restart:
                    self._set_status(version["id"], "restarting")
                    self._set_marker(version["id"], "restarting")
                else:
                    self._accept(version["id"])
            except Exception:
                logger.exception("Publish %s failed, putting the old files back", version["id"])
                self.undo(version["id"], "เขียนไฟล์ไม่สำเร็จ")
                raise CodeEditError("เขียนไฟล์ไม่สำเร็จ ระบบใส่ของเดิมกลับให้แล้ว", 500) from None
            if not restart:
                self._tidy(version["id"])
            return self.version(version["id"]) or version

    def _save_version(self, changes: Changes, note: str, user: str, kind: str, restart: bool) -> dict[str, Any]:
        number = max((int(p.name.split("-")[0]) for p in self.versions_dir.iterdir() if p.name[:6].isdigit()), default=0) + 1
        now = datetime.now()
        version_id = f"{number:06d}-{now:%Y%m%d-%H%M%S}"
        folder = self.versions_dir / version_id
        folder.mkdir(mode=0o700)
        saved = []
        for path, after in changes.items():
            before = files.read_live(self.settings, path)
            for side, data in (("before", before), ("after", after)):
                if data is not None:
                    target = folder / side / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    files.write_atomic(target, data)
            saved.append({
                "path": path,
                "before_sha": sha256(before) if before is not None else "",
                "after_sha": sha256(after) if after is not None else "",
            })
        if self.settings.db_path and any(p.startswith("app/db/") for p in changes):
            self._backup_database(folder / "pa_schedule.db")
        version = {
            "id": version_id, "at": now.isoformat(timespec="seconds"), "by": user, "note": note, "kind": kind,
            "restart": restart, "status": "applying", "reason": "", "files": saved,
        }
        write_json(folder / "meta.json", version)
        return version

    def _backup_database(self, target: Path) -> None:
        source = sqlite3.connect(str(self.settings.db_path))
        copy = sqlite3.connect(str(target))
        try:
            source.backup(copy)
        finally:
            copy.close()
            source.close()

    def _write_live(self, path: str, data: bytes | None) -> None:
        target = files.locate(self.settings, path)
        if data is None:
            target.unlink(missing_ok=True)
        else:
            files.write_atomic(target, data, target.stat().st_mode & 0o777 if target.exists() else 0o644)

    def _set_marker(self, version_id: str, state: str) -> None:
        write_json(self.marker, {"version": version_id, "state": state, "starts": 0})

    def _set_status(self, version_id: str, status: str, reason: str = "") -> None:
        folder = self.versions_dir / version_id
        meta = read_json(folder / "meta.json")
        if meta:
            write_json(folder / "meta.json", {**meta, "status": status, "reason": reason})

    def note_failure(self, reason: str) -> None:
        """Tell the guard why the running version is unhealthy."""
        marker = self.pending()
        if marker:
            write_json(self.marker, {**marker, "reason": reason})

    def finish(self, version_id: str) -> None:
        """The version works: accept it and clean up."""
        with self._lock:
            self._accept(version_id)
            self._tidy(version_id)

    def _forget_marker(self) -> None:
        files.patiently(lambda: self.marker.unlink(missing_ok=True))

    def _accept(self, version_id: str) -> None:
        self._set_status(version_id, "live")
        self._forget_marker()

    def _tidy(self, version_id: str) -> None:
        """Drop drafts that are now live and keep the last 20 versions. A failure here changes nothing for the user."""
        try:
            version = self.version(version_id)
            for item in version["files"] if version else []:
                draft = self.draft(item["path"])
                if draft is None:
                    continue
                live = files.read_live(self.settings, item["path"])
                if live is not None and files.to_text(live) == draft["text"]:
                    self.discard_draft(item["path"])
                elif version and version["kind"] == "publish":
                    write_json(self._draft_file(item["path"]), {**draft, "base": item["after_sha"]})
            for old in self.versions()[KEEP_VERSIONS:]:
                shutil.rmtree(self.versions_dir / old["id"], ignore_errors=True)
        except (OSError, CodeEditError):
            logger.exception("Could not clean up after %s", version_id)

    def undo(self, version_id: str, reason: str) -> None:
        """Put back the files a version replaced."""
        with self._lock:
            version = self.version(version_id)
            failed = 0
            for item in version["files"] if version else []:
                before = self.saved_bytes(version_id, "before", item["path"])
                if (sha256(before) if before is not None else "") != item["before_sha"]:
                    failed += 1
                    logger.error("Backup of %s in %s is damaged, leaving the live file alone", item["path"], version_id)
                    continue
                self._write_live(item["path"], before)
            if failed:
                reason += f" (คืนไฟล์ไม่ได้ {failed} ไฟล์)"
            self._set_status(version_id, "rolled_back", reason)
            self._forget_marker()

    def recover_interrupted(self) -> None:
        """Without the guard: finish what a power cut stopped in the middle of copying files."""
        marker = self.pending()
        if marker is None or marker.get("state") == "restarting":
            return
        unfinished = next((v["id"] for v in self.versions() if v["status"] == "applying"), "")
        if unfinished:
            self.undo(unfinished, "เครื่องดับระหว่างเปลี่ยนไฟล์")
        self._forget_marker()
