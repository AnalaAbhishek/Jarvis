"""First-run setup from the app: the owner's name and API keys (checked with the service, saved only to the Keychain, never logged)."""

from __future__ import annotations

import asyncio
import json

import httpx
import keyring


def _brain_with_http(make_brain, approve_all, monkeypatch, status: int):
    b = make_brain(approve_all)
    seen: list[httpx.Request] = []
    stored: dict[tuple[str, str], str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(status, json={"models": []} if status == 200 else {"error": {"message": "bad key"}})

    monkeypatch.setattr(b.egress, "client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(keyring, "set_password", lambda svc, acct, val: stored.__setitem__((svc, acct), val))
    monkeypatch.setattr(keyring, "get_password", lambda svc, acct: stored.get((svc, acct)))
    return b, seen, stored


def test_a_good_gemini_key_is_checked_saved_and_used(make_brain, approve_all, monkeypatch):
    b, seen, stored = _brain_with_http(make_brain, approve_all, monkeypatch, 200)
    fake = "AIza" + "x" * 35  # leakcheck: allow
    r = asyncio.run(b.store_key("gemini", f'  "{fake}" '))
    assert r["ok"] is True and stored[("JARVIS", "gemini-api-key")] == fake
    assert seen and seen[0].url.host == "generativelanguage.googleapis.com" and seen[0].headers["x-goog-api-key"] == fake
    assert b.agent.provider is not None and "gemini" in b.agent.provider.name.lower()
    assert fake not in json.dumps(b.log.since(0))  # the key itself is never written to the log


def test_a_rejected_or_malformed_key_is_not_saved(make_brain, approve_all, monkeypatch):
    b, _seen, stored = _brain_with_http(make_brain, approve_all, monkeypatch, 400)
    assert asyncio.run(b.store_key("gemini", "AIza" + "y" * 35))["ok"] is False  # leakcheck: allow
    assert asyncio.run(b.store_key("gemini", "short"))["ok"] is False
    assert asyncio.run(b.store_key("gemini", "has spaces in it " * 3))["ok"] is False
    assert asyncio.run(b.store_key("openai", "z" * 40))["reason"] == "unknown key"
    assert stored == {}


def test_fish_key_is_checked_against_fish_audio(make_brain, approve_all, monkeypatch):
    b, seen, stored = _brain_with_http(make_brain, approve_all, monkeypatch, 200)
    assert asyncio.run(b.store_key("fish", "f" * 32))["ok"] is True
    assert seen[0].url.host == "api.fish.audio" and stored[("JARVIS", "fish-api-key")] == "f" * 32


def test_telegram_bot_token_is_checked_with_telegram_and_shape_checked(make_brain, approve_all, monkeypatch):
    b, seen, stored = _brain_with_http(make_brain, approve_all, monkeypatch, 200)
    tok = "123456789:" + "A" * 35  # leakcheck: allow
    assert asyncio.run(b.store_key("telegram", "not-a-bot-token-at-all-xx"))["ok"] is False
    assert seen == []
    r = asyncio.run(b.store_key("telegram", tok))
    assert r["ok"] is True and stored[("JARVIS", "telegram-bot-token")] == tok
    assert seen[0].url.host == "api.telegram.org" and seen[0].url.path.endswith("/getMe")
    assert tok not in json.dumps(b.log.since(0)) and tok not in r["reason"]


def test_nothing_is_checked_or_saved_while_the_kill_switch_is_active(make_brain, approve_all, monkeypatch):
    b, seen, stored = _brain_with_http(make_brain, approve_all, monkeypatch, 200)
    b.egress.sever()
    assert asyncio.run(b.store_key("gemini", "AIza" + "z" * 35))["ok"] is False  # leakcheck: allow
    assert seen == [] and stored == {}


def test_the_owner_name_is_validated_saved_and_kept(make_brain, approve_all):
    b = make_brain(approve_all)
    assert b.agent.address == "sir"
    assert asyncio.run(b.set_setting("address", "Sam"))["ok"] is True and b.agent.address == "Sam"
    assert asyncio.run(b.set_setting("address", "x" * 40))["ok"] is False
    assert asyncio.run(b.set_setting("address", "<script>"))["ok"] is False
    assert make_brain(approve_all).agent.address == "Sam"  # remembered across restarts


def test_key_set_over_the_websocket_never_echoes_the_key(make_brain, approve_all, monkeypatch):
    from fastapi.testclient import TestClient

    from jarvis_brain.server import create_app

    b, _seen, _stored = _brain_with_http(make_brain, approve_all, monkeypatch, 200)

    async def keep():
        return "none"

    b.choose_provider = keep
    fake = "f" * 32
    with TestClient(create_app(b, allowed_hosts={"testserver"})) as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()  # hello
        ws.send_json({"type": "key_set", "kind": "fish", "value": fake})
        for _ in range(20):
            m = ws.receive_json()
            if m.get("type") == "settings" and "result" in m:
                assert m["result"]["key"] == "key_fish" and m["result"]["ok"] is True and fake not in json.dumps(m)
                break
        else:
            raise AssertionError("no settings_result")
