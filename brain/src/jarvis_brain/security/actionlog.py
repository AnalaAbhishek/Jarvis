"""Append-only, tamper-evident action log. Each entry commits to the previous one's hash."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from .redact import redact_obj

_GENESIS = "0" * 64


class ActionLog:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._last = self._read_last()

    def _read_last(self) -> str:
        if not self._path.exists():
            return _GENESIS
        last = _GENESIS
        with self._path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    last = json.loads(line)["hash"]
        return last

    def record(self, event: str, **fields: Any) -> dict[str, Any]:
        """Append an entry. All string fields are redacted first, so secrets never reach the log."""
        entry: dict[str, Any] = {"ts": round(time.time(), 3), "event": event, **redact_obj(fields)}
        with self._lock:
            entry["prev"] = self._last
            entry["hash"] = hashlib.sha256((self._last + json.dumps(entry, sort_keys=True)).encode()).hexdigest()
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fresh = not self._path.exists()
            with self._path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, sort_keys=True) + "\n")
            if fresh:
                os.chmod(self._path, 0o600)
            self._last = entry["hash"]
        return entry

    def since(self, ts: float) -> list[dict[str, Any]]:
        """Every entry at or after `ts` (seconds since the epoch), oldest first. A damaged line is skipped, never guessed at."""
        out: list[dict[str, Any]] = []
        if not self._path.exists():
            return out
        with self._path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if float(e.get("ts", 0)) >= ts:
                    out.append(e)
        return out

    def verify(self) -> bool:
        """True if the chain is intact (no edited, removed or reordered entries)."""
        prev = _GENESIS
        if not self._path.exists():
            return True
        with self._path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                e = json.loads(line)
                claimed = e.pop("hash")
                if e.get("prev") != prev:
                    return False
                if hashlib.sha256((prev + json.dumps(e, sort_keys=True)).encode()).hexdigest() != claimed:
                    return False
                prev = claimed
        return True

    def tail(self, n: int = 20) -> list[dict[str, Any]]:
        if not self._path.exists():
            return []
        with self._path.open(encoding="utf-8") as f:
            lines = [ln for ln in f if ln.strip()]
        return [json.loads(ln) for ln in lines[-n:]]
