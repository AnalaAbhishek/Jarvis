from __future__ import annotations

import asyncio

import keyring
import pytest

from jarvis_brain.llm.ollama import OllamaProvider
from jarvis_brain.remote.notify import Notifier

run = asyncio.run


@pytest.fixture
def machine(monkeypatch):
    """Pretend keychain and Ollama, so the tests never depend on (or touch) this Mac's real keys and services."""
    keys: dict[str, str] = {}
    monkeypatch.setattr(keyring, "get_password", lambda svc, name: keys.get(name))
    state = {"ollama": None}

    async def discover(client, preferred=()):
        return state["ollama"]

    monkeypatch.setattr(OllamaProvider, "discover", staticmethod(discover))
    monkeypatch.delenv("JARVIS_PROVIDER", raising=False)
    monkeypatch.delenv("JARVIS_GEMINI_MODEL", raising=False)
    return keys, state


def test_settings_snapshot_comes_from_the_real_components(make_brain, approve_all, machine):
    keys, state = machine
    keys["gemini-api-key"] = "AIza" + "x" * 35
    b = make_brain(approve_all)
    s = run(b.get_settings())
    assert s["model"]["available"] == {"gemini": True, "anthropic": False, "ollama": False} and s["model"]["provider"] == "auto"
    assert s["model"]["gemini_model"] == "gemini-3.5-flash-lite" and "gemini-3.5-flash" in s["model"]["gemini_models"]
    assert s["kill"] == {"configured": False, "active": False} and s["memory"]["count"] == 0 and s["devices"] == []
    names = {t["name"]: t["tier"] for t in s["tiers"]}
    assert names["app_quit"] == "FREE" and names.get("message_send", "CONFIRM") == "CONFIRM" and names["files_trash"] == "CONFIRM"  # the real registry, not a copy
    assert isinstance(s["egress_hosts"], list)


def test_provider_choice_is_validated_saved_and_applied(make_brain, approve_all, machine):
    keys, state = machine
    b = make_brain(approve_all)
    assert run(b.set_setting("provider", "nonsense"))["ok"] is False
    for want, why in (("gemini", "No Gemini key"), ("anthropic", "No Anthropic key"), ("ollama", "Ollama is not running")):
        r = run(b.set_setting("provider", want))
        assert r["ok"] is False and why in r["reason"] and b.vault.get("provider_pref", "auto") == "auto"  # refused: nothing saved
    keys["gemini-api-key"] = "AIza" + "x" * 35
    r = run(b.set_setting("provider", "gemini"))
    assert r["ok"] and b.vault.get("provider_pref") == "gemini" and b.agent.provider.name == "gemini:gemini-3.5-flash-lite"
    r = run(b.set_setting("gemini_model", "gemini-3.5-flash"))
    assert r["ok"] and b.agent.provider.name == "gemini:gemini-3.5-flash"
    assert run(b.set_setting("gemini_model", "../../evil"))["ok"] is False and b.vault.get("gemini_model") == "gemini-3.5-flash"
    state["ollama"] = "qwen2.5:7b"
    r = run(b.set_setting("provider", "ollama"))
    assert r["ok"] and b.agent.provider.name == "ollama:qwen2.5:7b"


def test_voice_id_telegram_alerts_and_unknown_keys(make_brain, approve_all, machine):
    b = make_brain(approve_all)
    assert run(b.set_setting("voice_id", "not-a-voice"))["ok"] is False and b.voice.voice_id is None
    good = "05b36da8574341d0803391491850db20"
    assert run(b.set_setting("voice_id", good))["ok"] and b.voice.voice_id == good
    assert run(b.set_setting("voice_id", ""))["ok"] and b.voice.voice_id is None  # empty resets to the default
    assert run(b.set_setting("telegram_alerts", False))["ok"] and b.vault.get("telegram_alerts") is False
    assert run(b.set_setting("shell_access", True)) == {"ok": False, "reason": "unknown setting"}


def test_telegram_alerts_switch_stops_task_alerts_but_not_the_live_feed():
    sent, feed = [], []

    class Hub:
        def publish(self, e):
            feed.append(e)

    class TG:
        chat_id = 5

        async def send(self, text):
            sent.append(text)

    on = [False]

    async def go():
        n = Notifier(Hub(), TG(), alerts=lambda: on[0])
        t = {"id": "t1", "state": "COMPLETED", "approval": None, "text": "x", "report": "r", "reply": "", "outcome": "ok", "steps": []}
        n.task_event(t)
        await asyncio.sleep(0.05)
        assert sent == [] and len(feed) == 1  # silent on Telegram, still on the live feed
        on[0] = True
        n.task_event({**t, "id": "t2"})
        await asyncio.sleep(0.05)
        assert len(sent) == 1

    run(go())


def test_kill_phrase_needs_a_match_and_enough_words(make_brain, approve_all, machine):
    b = make_brain(approve_all)
    assert b.set_kill_phrase("one two three four", "one two three five")["ok"] is False and not b.kill.configured
    assert b.set_kill_phrase("too short", "too short")["ok"] is False and not b.kill.configured
    r = b.set_kill_phrase("purple elephant dances quietly", "purple elephant dances quietly")
    assert r["ok"] and b.kill.configured and b.kill.matches("please purple elephant dances quietly now")


def test_memory_items_lists_everything_and_forget_deletes_it(make_brain, approve_all, machine):
    b = make_brain(approve_all)
    a = run(b.memory.remember("likes jazz"))
    c = run(b.memory.remember("drinks coffee"))
    items = b.memory.items()
    assert [i["text"] for i in items] == ["drinks coffee", "likes jazz"] and items[0]["id"] == c and {"id", "ts", "text"} == set(items[0])
    assert b.memory.forget(a) and [i["text"] for i in b.memory.items()] == ["drinks coffee"]


def test_ws_settings_flow_returns_the_new_real_state(make_brain, approve_all, machine):
    from fastapi.testclient import TestClient

    from jarvis_brain.server import create_app

    keys, state = machine
    b = make_brain(approve_all)

    async def keep():
        return "fake"

    b.choose_provider = keep
    run(b.memory.remember("likes jazz"))
    code, _ = b.devices.new_code()
    dev, _secret = b.devices.pair(code, "Android phone")
    with TestClient(create_app(b, allowed_hosts={"testserver"})) as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "settings_get"})
        m = ws.receive_json()
        assert m["type"] == "settings" and m["devices"][0]["id"] == dev.id and m["memory"]["count"] == 1 and "result" not in m
        ws.send_json({"type": "settings_set", "key": "telegram_alerts", "value": False})
        m = ws.receive_json()
        assert m["result"] == {"key": "telegram_alerts", "ok": True, "reason": "Telegram task alerts off"} and m["telegram"]["alerts"] is False
        ws.send_json({"type": "kill_phrase_set", "phrase": "purple elephant dances quietly", "again": "purple elephant dances quietly"})
        m = ws.receive_json()
        assert m["result"]["ok"] is True and m["kill"]["configured"] is True
        ws.send_json({"type": "memory_list"})
        ws.receive_json()
        m = ws.receive_json()
        assert m["type"] == "memories" and m["items"][0]["text"] == "likes jazz"
        ws.send_json({"type": "memory_forget", "id": m["items"][0]["id"]})
        s = ws.receive_json()
        assert s["result"]["ok"] is True and s["memory"]["count"] == 0
        assert ws.receive_json() == {"type": "memories", "items": []}
        ws.send_json({"type": "memory_forget", "id": "nope"})
        assert ws.receive_json()["result"]["ok"] is False
        ws.receive_json()
        ws.send_json({"type": "device_revoke", "device_id": dev.id})
        s = ws.receive_json()
        assert s["result"]["ok"] is True and s["devices"] == []
        ws.send_json({"type": "device_revoke", "device_id": "dev_missing"})
        assert ws.receive_json()["result"]["ok"] is False
    log = (b.log._path if hasattr(b.log, "_path") else None)
    assert log is None or "purple" not in open(log).read()  # the kill phrase is never written to the action log
