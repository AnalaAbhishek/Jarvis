import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from jarvis_brain.memory import Memory, MemoryRefused
from jarvis_brain.server import create_app

KEY = bytes(range(32))


async def fake_embed(text: str):
    # Tiny bag-of-words embedding so semantic ranking is testable without a model.
    vocab = ["cat", "dog", "blue", "red", "coffee", "tea", "mumbai", "paris"]
    words = text.lower().split()
    return [float(sum(w.strip(".,?!") == v for w in words)) for v in vocab]


async def test_memory_roundtrip_ranking_and_encryption(tmp_path):
    m = Memory(tmp_path / "m.db", lambda: KEY, fake_embed)
    await m.remember("My favourite colour is blue")
    await m.remember("I drink coffee every morning")
    await m.remember("My cat is called Miso")
    top = await m.recall("what colour blue do I like", 1)
    assert "blue" in top[0]["text"]
    raw = b"".join(bytes(r[0]) for r in sqlite3.connect(tmp_path / "m.db").execute("SELECT text FROM memories"))
    assert b"blue" not in raw and b"coffee" not in raw  # encrypted at rest
    assert m.count() == 3 and m.forget(top[0]["id"]) and m.count() == 2


async def test_memory_refuses_secrets(tmp_path):
    m = Memory(tmp_path / "m.db", lambda: KEY, fake_embed)
    with pytest.raises(MemoryRefused):
        await m.remember("my password is hunter2")
    with pytest.raises(MemoryRefused):
        await m.remember("key sk-ant-api03-abcdefghijklmnopqrstuvwx")  # fake key for the test; leakcheck: allow
    assert m.count() == 0


async def test_memory_keyword_fallback_without_embedder(tmp_path):
    m = Memory(tmp_path / "m.db", lambda: KEY, None)
    await m.remember("I live near the beach in Goa")
    assert (await m.recall("beach", 1))[0]["text"].endswith("Goa")


async def test_wrong_key_cannot_read(tmp_path):
    await Memory(tmp_path / "m.db", lambda: KEY, None).remember("a private fact")
    other = Memory(tmp_path / "m.db", lambda: bytes(32), None)
    with pytest.raises(Exception):
        other._rows()


def test_session_lock_flow(make_brain, approve_all, deny_all, monkeypatch):
    brain = make_brain(approve_all)
    app = create_app(brain, allowed_hosts={"testserver"})
    with TestClient(app) as c, c.websocket_connect(f"/ws?token={brain.token}") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "set_lock", "on": True}))
        assert json.loads(ws.receive_text()) == {"type": "lock", "required": True, "locked": False}
        assert brain.vault.get("lock_required") is True
        ws.send_text(json.dumps({"type": "sleep"}))
        assert json.loads(ws.receive_text())["locked"] is True
        ws.send_text(json.dumps({"type": "command", "id": 1, "text": "hello"}))
        seen = [json.loads(ws.receive_text()) for _ in range(2)]
        assert any(m["type"] == "response" and not m["ok"] and "locked" in m["text"].lower() for m in seen)
        ws.send_text(json.dumps({"type": "unlock"}))
        assert json.loads(ws.receive_text())["locked"] is False


def test_failed_auth_cannot_change_lock(make_brain, deny_all):
    brain = make_brain(deny_all)
    app = create_app(brain, allowed_hosts={"testserver"})
    with TestClient(app) as c, c.websocket_connect(f"/ws?token={brain.token}") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "set_lock", "on": True}))
        assert json.loads(ws.receive_text())["required"] is False
        assert not brain.lock_required
