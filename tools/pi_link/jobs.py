"""Long work on a Pi, with steps, a live log and one final result."""

import re
import secrets
import threading
import time
from collections import deque
from typing import Any


MAX_LOG_LINES = 2000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b-\x1f]")


class Job:
    def __init__(self, kind: str, title: str, context: dict[str, Any] | None = None, hidden: tuple[str, ...] = ()):
        self.id = secrets.token_hex(8)
        self.kind, self.title, self.context = kind, title, context or {}
        self.state = "running"  # running | done | failed
        self.steps: list[dict[str, str]] = []
        self.hint = ""
        self.suggest = ""
        self.progress: float | None = None
        self.result: dict[str, Any] | None = None
        self.error: dict[str, Any] | None = None
        self.cancel = threading.Event()
        self.can_cancel = False
        self._hidden = tuple(h for h in hidden if h)
        self._log: deque[str] = deque(maxlen=MAX_LOG_LINES)
        self._log_end = 0
        self._started, self._ended = time.monotonic(), 0.0
        self._lock = threading.Lock()

    def hide(self, *values: str) -> None:
        """Values that must never appear in the log."""
        self._hidden += tuple(v for v in values if v)

    def clean(self, text: str) -> str:
        for value in self._hidden:
            text = text.replace(value, "***")
        return _ANSI.sub("", text)

    def log(self, line: str) -> None:
        with self._lock:
            self._log.append(self.clean(line).rstrip()[:500])
            self._log_end += 1

    def plan(self, **steps: str) -> None:
        self.steps = [{"id": key, "label": label, "state": "pending", "detail": ""} for key, label in steps.items()]

    def step(self, step_id: str, label: str = "") -> None:
        """Finish the running step and start this one, adding it when it was not planned."""
        with self._lock:
            for item in self.steps:
                if item["state"] == "running":
                    item["state"] = "done"
            found = next((s for s in self.steps if s["id"] == step_id), None)
            if found is None:
                found = {"id": step_id, "label": label, "state": "pending", "detail": ""}
                waiting = next((i for i, s in enumerate(self.steps) if s["state"] == "pending"), len(self.steps))
                self.steps.insert(waiting, found)
            found["state"] = "running"
            self.progress = None

    def mark(self, step_id: str, state: str, detail: str = "") -> None:
        for item in self.steps:
            if item["id"] == step_id:
                item["state"], item["detail"] = state, self.clean(detail)

    def detail(self, text: str) -> None:
        for item in self.steps:
            if item["state"] == "running":
                item["detail"] = self.clean(text)

    def pause(self) -> None:
        """The running step is not finished, but nothing went wrong either."""
        for item in self.steps:
            if item["state"] == "running":
                item["state"] = "waiting"

    def finish(self, state: str) -> None:
        with self._lock:
            for item in self.steps:
                if item["state"] == "running":
                    item["state"] = "done" if state == "done" else "failed"
            self.progress, self.can_cancel, self._ended = None, False, time.monotonic()
            self.state = state

    def snapshot(self, since: int = 0) -> dict[str, Any]:
        with self._lock:
            lines = list(self._log)
            first = self._log_end - len(lines)
            return {
                "id": self.id, "kind": self.kind, "title": self.title, "context": self.context, "state": self.state,
                "steps": [dict(s) for s in self.steps], "hint": self.hint, "suggest": self.suggest, "progress": self.progress,
                "result": self.result, "error": self.error, "can_cancel": self.can_cancel,
                "elapsed": round((self._ended or time.monotonic()) - self._started),
                "log": lines[max(0, since - first):], "log_end": self._log_end,
            }

