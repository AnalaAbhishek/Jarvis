"""Records of the commands typed or spoken at the Mac, shaped like the task engine's tasks so the command centre lists both the same way.

Everything here comes from real events: a command starting, the agent's own step events, and the command finishing. No progress
percentage is ever made up; a task shows its state and the steps that actually ran.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "NEEDS_USER"}


class HudTasks:
    def __init__(self, limit: int = 30, clock: Callable[[], float] = time.time) -> None:
        self._limit, self._now = limit, clock
        self._items: list[dict[str, Any]] = []
        self._running: dict[str, Any] | None = None

    def start(self, cid: Any, text: str, *, queued: bool = False) -> dict[str, Any]:
        t = self._now()
        rec = {"id": f"hud_{cid}", "device": "hud", "text": text, "request_id": "", "state": "QUEUED" if queued else "RUNNING", "created": t, "updated": t,
               "steps": [], "outcome": "", "report": "", "reply": "", "approval": None}
        self._items = [rec, *self._items][: self._limit]
        if not queued:
            self._running = rec
        return rec

    def on_event(self, ev: dict[str, Any]) -> dict[str, Any] | None:
        """Feed the agent's `steps` events. Returns the task record when it changed."""
        if ev.get("type") != "steps":
            return None
        if ev.get("reset"):
            queued = [r for r in self._items if r["state"] == "QUEUED"]
            self._running = (queued[-1] if queued else self._running)
            if self._running is not None and self._running["state"] in ("QUEUED", "RUNNING"):
                self._running["state"] = "RUNNING"
                self._running["updated"] = self._now()
                return self._running
            return None
        rec = self._running
        if rec is None or rec["state"] in TERMINAL or "id" not in ev:
            return None
        status = ev.get("status", "running")
        for s in rec["steps"]:
            if s["sid"] == ev["id"]:
                s.update(status=status, ok=status == "done")
                break
        else:
            rec["steps"].append({"sid": ev["id"], "tool": ev.get("name", "")[:80], "summary": ev.get("name", "")[:120], "status": status, "ok": status == "done"})
        rec["updated"] = self._now()
        return rec

    def finish(self, rec: dict[str, Any], ok: bool, reply: str) -> dict[str, Any]:
        rec["state"] = "COMPLETED" if ok else "FAILED"
        rec["outcome"] = "ok" if ok else "failed"
        rec["reply"] = reply[:1500]
        rec["updated"] = self._now()
        if self._running is rec:
            self._running = None
        return rec

    def list(self) -> list[dict[str, Any]]:
        return list(self._items)
