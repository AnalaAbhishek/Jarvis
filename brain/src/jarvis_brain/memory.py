"""Long-term memory ("Total Recall"). Everything is encrypted at rest (AES-256-GCM) with a key derived from the vault key.
Search is semantic when a local embedding model is available (Ollama), otherwise keyword-based. Secrets are never stored."""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import sqlite3
import struct
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .security.redact import redact

Embedder = Callable[[str], Awaitable[list[float] | None]]
_WORD = re.compile(r"[a-z0-9']+")


class MemoryRefused(Exception):
    pass


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class Memory:
    def __init__(self, path: Path, key_provider: Callable[[], bytes], embed: Embedder | None = None) -> None:
        self._path = path
        self._key_provider = key_provider
        self._embed = embed
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS memories (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, text BLOB NOT NULL, emb BLOB)")
        self._db.commit()
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def _aes(self) -> AESGCM:
        return AESGCM(hashlib.sha256(b"jarvis-memory" + self._key_provider()).digest())

    def _seal(self, data: bytes) -> bytes:
        n = secrets.token_bytes(12)
        return n + self._aes().encrypt(n, data, b"mem")

    def _open(self, blob: bytes) -> bytes:
        return self._aes().decrypt(blob[:12], blob[12:], b"mem")

    async def remember(self, text: str) -> int:
        text = text.strip()
        if not text:
            raise ValueError("nothing to remember")
        if redact(text).found:
            raise MemoryRefused("that looks like a password, key or sensitive identifier, so I won't store it")
        emb = None
        if self._embed:
            try:
                vec = await self._embed(text)
                if vec:
                    emb = self._seal(struct.pack(f"{len(vec)}f", *vec))
            except Exception:
                emb = None  # keyword search still works
        cur = self._db.execute("INSERT INTO memories (ts, text, emb) VALUES (?, ?, ?)", (time.time(), self._seal(text.encode()), emb))
        self._db.commit()
        return int(cur.lastrowid or 0)

    def _rows(self) -> list[tuple[int, float, str, list[float] | None]]:
        out = []
        for i, ts, tb, eb in self._db.execute("SELECT id, ts, text, emb FROM memories ORDER BY id DESC"):
            vec = None
            if eb:
                raw = self._open(eb)
                vec = list(struct.unpack(f"{len(raw) // 4}f", raw))
            out.append((i, ts, self._open(tb).decode(), vec))
        return out

    async def recall(self, query: str, k: int = 5, min_score: float = 0.0) -> list[dict[str, Any]]:
        rows = self._rows()
        if not rows:
            return []
        qv = None
        if self._embed:
            try:
                qv = await self._embed(query)
            except Exception:
                qv = None
        qwords = set(_WORD.findall(query.lower()))
        scored = []
        for i, ts, text, vec in rows:
            kw = len(qwords & set(_WORD.findall(text.lower()))) / (len(qwords) or 1)
            s = _cos(qv, vec) if (qv and vec) else kw
            if qv and vec:
                s = max(s, kw * 0.9)
            if s >= min_score:
                scored.append({"id": i, "ts": ts, "text": text, "score": round(s, 3)})
        scored.sort(key=lambda r: r["score"], reverse=True)
        return scored[:k]

    def items(self) -> list[dict[str, Any]]:
        """Every stored memory, newest first, for the user to inspect and delete."""
        return [{"id": i, "ts": ts, "text": text} for i, ts, text, _v in self._rows()]

    def forget(self, mid: int) -> bool:
        cur = self._db.execute("DELETE FROM memories WHERE id = ?", (mid,))
        self._db.commit()
        return cur.rowcount > 0

    def wipe_all(self) -> None:
        self._db.execute("DELETE FROM memories")
        self._db.commit()

    def count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM memories").fetchone()[0])


def ollama_embedder(client: Any, model: str = "nomic-embed-text") -> Embedder:
    async def embed(text: str) -> list[float] | None:
        try:
            r = await client.post("http://127.0.0.1:11434/api/embeddings", json={"model": model, "prompt": text}, timeout=20)
            r.raise_for_status()
            return r.json().get("embedding")
        except Exception:
            return None

    return embed


def dump(rows: list[dict[str, Any]]) -> str:
    return json.dumps(rows)
