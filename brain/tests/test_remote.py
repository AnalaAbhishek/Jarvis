"""Phone link: pairing, auth, the task engine, approvals, emergency stop, recovery and notifications.

Test doubles used here (never in production paths): ScriptedModel stands in for the LLM, `t_*` tools stand in for
laptop actions, and httpx.MockTransport stands in for the Telegram API. Real macOS/browser behaviour is checked
separately by the live run documented in docs/PHASE1.md.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis_brain.llm.base import ToolCall, Turn
from jarvis_brain.remote import devices as devmod
from jarvis_brain.remote.notify import Hub, Notifier, Telegram, alert_text
from tests.remote_harness import create_remote_app
from jarvis_brain.remote.tasks import S, judge
from jarvis_brain.security.tiers import Tier, ToolSpec
from jarvis_brain.server import create_app


class ScriptedModel:
    """Test double for a language model: returns the given turns in order, then plain text."""

    name = "scripted-test-double"
    cloud = False

    def __init__(self, *turns: Turn) -> None:
        self.turns = list(turns)
        self.seen: list[str] = []

    async def chat(self, system: str, messages: list[dict[str, Any]], tools: Any) -> Turn:
        self.seen.append(messages[-1].get("content", ""))
        return self.turns.pop(0) if self.turns else Turn(text="Finished.")


def call(name: str, **args: Any) -> Turn:
    return Turn(tool_calls=[ToolCall(id=f"c_{name}", name=name, args=args)])


@pytest.fixture
def env(make_brain, approve_all, stand_in_tools_cover_everything):
    brain = make_brain(approve_all)
    ran: list[str] = []
    obj = {"type": "object", "properties": {"x": {"type": "string"}}}

    async def verified(x: str = "") -> dict[str, Any]:
        ran.append(f"verified:{x}")
        return {"verified": True, "evidence": f"saw {x} on screen"}

    async def unverified(x: str = "") -> dict[str, Any]:
        ran.append(f"unverified:{x}")
        return {"verified": False, "evidence": "could not read the tab"}

    async def plain(x: str = "") -> str:
        ran.append(f"plain:{x}")
        return "did it"

    async def boom(x: str = "") -> str:
        raise RuntimeError("app not found")

    brain.registry.register(ToolSpec("t_verified", Tier.FREE, "test", lambda a: f"Verified action {a.get('x')}", None, obj, verified))
    brain.registry.register(ToolSpec("t_unverified", Tier.FREE, "test", lambda a: "Unverified action", None, obj, unverified))
    brain.registry.register(ToolSpec("t_confirm", Tier.CONFIRM, "test", lambda a: f"Confirm-tier action {a.get('x')}", None, obj, plain))
    brain.registry.register(ToolSpec("t_strong", Tier.STRONG, "test", lambda a: "Touch ID action", None, obj, plain))
    brain.registry.register(ToolSpec("t_boom", Tier.FREE, "test", lambda a: "Failing action", None, obj, boom))
    with TestClient(create_remote_app(brain)) as phone, TestClient(create_app(brain, allowed_hosts={"testserver"})) as laptop:
        yield brain, phone, laptop, ran


def pair(brain, phone) -> dict[str, str]:
    code, _ = brain.devices.new_code()
    r = phone.post("/api/pair", json={"code": code, "name": "Test phone"})
    assert r.status_code == 200, r.text
    d = r.json()
    tok = phone.post("/api/token", json={"device_id": d["device_id"], "secret": d["secret"]}).json()["token"]
    return {"authorization": f"Bearer {tok}", "_id": d["device_id"], "_secret": d["secret"]}


def hdr(h: dict[str, str]) -> dict[str, str]:
    return {"authorization": h["authorization"]}


def submit(phone, h, text: str, rid: str = "req-00000001"):
    return phone.post("/api/tasks", json={"text": text, "request_id": rid}, headers=hdr(h))


def wait_for(phone, h, tid: str, states: set[str], timeout: float = 5.0) -> dict[str, Any]:
    end = time.time() + timeout
    t: dict[str, Any] = {}
    while time.time() < end:
        t = phone.get(f"/api/tasks/{tid}", headers=hdr(h)).json()["task"]
        if t["state"] in states:
            return t
        time.sleep(0.02)
    raise AssertionError(f"task stuck in {t.get('state')}: {t}")


# ---------------------------------------------------------------- pairing and authentication


def test_pairing_code_is_single_use_and_wrong_codes_burn_it(env):
    brain, phone, _, _ = env
    code, _ = brain.devices.new_code()
    for _ in range(4):
        assert phone.post("/api/pair", json={"code": "WRON-GCOD", "name": "x"}).status_code == 403
    r = phone.post("/api/pair", json={"code": "WRON-GCOD", "name": "x"})  # 5th wrong guess kills the code
    assert r.status_code == 403 and "dead" in r.json()["detail"]
    assert phone.post("/api/pair", json={"code": code, "name": "x"}).status_code == 403  # even the right code is gone now
    code, _ = brain.devices.new_code()
    assert phone.post("/api/pair", json={"code": code.lower(), "name": "x"}).status_code == 200  # case/dash tolerant
    assert phone.post("/api/pair", json={"code": code, "name": "x"}).status_code == 403  # single use


def test_pairing_code_expires(env, monkeypatch):
    brain, phone, _, _ = env
    now = [1000.0]
    brain.devices._now = lambda: now[0]
    code, _ = brain.devices.new_code()
    now[0] += devmod.CODE_TTL + 1
    r = phone.post("/api/pair", json={"code": code, "name": "x"})
    assert r.status_code == 403 and "expired" in r.json()["detail"]


def test_secret_is_never_stored_in_plain_text(env):
    brain, phone, _, _ = env
    h = pair(brain, phone)
    stored = json.dumps(brain.vault.get("remote_devices"))
    assert h["_secret"] not in stored


def test_every_api_route_refuses_unauthenticated_requests(env):
    brain, phone, _, _ = env
    assert phone.post("/api/tasks", json={"text": "open safari", "request_id": "req-00000001"}).status_code == 401
    for path in ["/api/status", "/api/tasks", "/api/approvals", "/api/tasks/t_x"]:
        assert phone.get(path).status_code == 401, path
        assert phone.get(path, headers={"authorization": "Bearer nonsense.token"}).status_code == 401, path
    assert phone.post("/api/stop").status_code == 401
    assert phone.get("/api/events").status_code == 401
    assert phone.post("/api/token", json={"device_id": "dev_unknown", "secret": "x" * 30}).status_code == 401


def test_tampered_expired_and_revoked_tokens_fail(env):
    brain, phone, _, _ = env
    h = pair(brain, phone)
    assert phone.get("/api/status", headers=hdr(h)).status_code == 200
    body, sig = h["authorization"][7:].split(".")
    forged = devmod._b64(json.dumps({"d": h["_id"], "exp": time.time() + 9999, "n": "x"}).encode())
    assert phone.get("/api/status", headers={"authorization": f"Bearer {forged}.{sig}"}).status_code == 401
    real_now = time.time
    brain.devices._now = lambda: real_now() + devmod.TOKEN_TTL + 5
    assert phone.get("/api/status", headers=hdr(h)).status_code == 401  # expired
    brain.devices._now = real_now
    assert brain.devices.revoke(h["_id"])
    assert phone.get("/api/status", headers=hdr(h)).status_code == 401  # revoked takes effect immediately
    assert phone.post("/api/token", json={"device_id": h["_id"], "secret": h["_secret"]}).status_code == 401


def test_admin_endpoints_are_laptop_only(env):
    brain, _, laptop, _ = env
    assert laptop.post("/remote/devices").status_code == 403
    assert laptop.post("/remote/devices", headers={"x-token": "wrong"}).status_code == 403
    r = laptop.post("/remote/devices", headers={"x-token": brain.token})
    assert r.status_code == 200 and "suspended" in r.json()


def test_status_has_no_secrets(env):
    brain, phone, _, _ = env
    h = pair(brain, phone)
    s = phone.get("/api/status", headers=hdr(h)).text
    assert h["_secret"] not in s and brain.token not in s and "secret_hash" not in s


# ---------------------------------------------------------------- the task engine


def test_verified_task_end_to_end(env):
    brain, phone, _, ran = env
    brain.agent.provider = ScriptedModel(call("t_verified", x="search page"), Turn(text="Opened it."))
    h = pair(brain, phone)
    r = submit(phone, h, "Open my browser and search for AI agents")
    assert r.status_code == 201
    t = wait_for(phone, h, r.json()["task"]["id"], {"COMPLETED", "FAILED"})
    assert t["state"] == "COMPLETED" and t["outcome"] == "verified"
    assert "✓" in t["report"] and "saw search page on screen" in t["report"]
    assert t["reply"] == "Opened it."
    assert ran == ["verified:search page"]


def test_duplicate_request_never_runs_twice(env):
    brain, phone, _, ran = env
    brain.agent.provider = ScriptedModel(call("t_verified", x="once"), Turn(text="ok"))
    h = pair(brain, phone)
    a = submit(phone, h, "Open my browser", rid="same-request-1")
    b = submit(phone, h, "Open my browser", rid="same-request-1")
    assert a.status_code == 201 and b.status_code == 200 and b.json()["created"] is False
    assert a.json()["task"]["id"] == b.json()["task"]["id"]
    wait_for(phone, h, a.json()["task"]["id"], {"COMPLETED"})
    assert ran == ["verified:once"]


def test_model_that_acts_without_tools_is_reported_as_not_done(env):
    brain, phone, _, ran = env
    brain.agent.provider = ScriptedModel(Turn(text="Opened Calculator."), Turn(text="Opened Calculator."))
    h = pair(brain, phone)
    t = wait_for(phone, h, submit(phone, h, "Open the Calculator app").json()["task"]["id"], {"COMPLETED", "FAILED"})
    assert t["state"] == "FAILED" and t["outcome"] == "not_done" and ran == []


def test_unverified_and_failed_steps_are_never_called_success(env):
    brain, phone, _, _ = env
    h = pair(brain, phone)
    brain.agent.provider = ScriptedModel(call("t_unverified"), Turn(text="Done!"))
    t = wait_for(phone, h, submit(phone, h, "Open my browser", rid="req-unverified").json()["task"]["id"], {"COMPLETED", "FAILED"})
    assert t["outcome"] == "unverified" and "not confirmed" in t["report"]
    brain.agent.provider = ScriptedModel(call("t_boom"), Turn(text="All done!"))
    t = wait_for(phone, h, submit(phone, h, "Open my app", rid="req-boom").json()["task"]["id"], {"COMPLETED", "FAILED"})
    assert t["state"] == "FAILED" and "app not found" in t["report"]


def test_no_model_fails_clearly(env):
    brain, phone, _, _ = env
    brain.agent.provider = None
    h = pair(brain, phone)
    t = wait_for(phone, h, submit(phone, h, "Open Safari").json()["task"]["id"], {"FAILED"})
    assert "No language model" in t["report"]


def test_phone_approves_confirm_tier_action(env):
    brain, phone, _, ran = env
    brain.agent.provider = ScriptedModel(call("t_confirm", x="note"), Turn(text="Saved."))
    h = pair(brain, phone)
    tid = submit(phone, h, "Create a note").json()["task"]["id"]
    t = wait_for(phone, h, tid, {"WAITING_FOR_APPROVAL"})
    assert t["approval"]["tier"] == "CONFIRM" and "note" in t["approval"]["summary"]
    assert ran == []  # nothing runs before approval
    aps = phone.get("/api/approvals", headers=hdr(h)).json()["approvals"]
    assert len(aps) == 1 and aps[0]["task"] == tid
    assert phone.post(f"/api/approvals/{aps[0]['id']}", json={"approve": True}, headers=hdr(h)).json()["result"] == "approved"
    t = wait_for(phone, h, tid, {"COMPLETED", "FAILED"})
    assert t["state"] == "COMPLETED" and ran == ["plain:note"]
    # The same approval can never be used twice.
    assert phone.post(f"/api/approvals/{aps[0]['id']}", json={"approve": True}, headers=hdr(h)).status_code == 404


def test_rejected_action_never_runs(env):
    brain, phone, _, ran = env
    brain.agent.provider = ScriptedModel(call("t_confirm", x="msg"), Turn(text="Sent!"))
    h = pair(brain, phone)
    tid = submit(phone, h, "Send the message").json()["task"]["id"]
    t = wait_for(phone, h, tid, {"WAITING_FOR_APPROVAL"})
    phone.post(f"/api/approvals/{t['approval']['id']}", json={"approve": False}, headers=hdr(h))
    t = wait_for(phone, h, tid, {"COMPLETED", "FAILED"})
    assert t["state"] == "FAILED" and t["outcome"] == "not_approved" and ran == []


def test_touch_id_actions_cannot_be_approved_from_the_phone(env):
    brain, phone, _, ran = env
    brain.agent.provider = ScriptedModel(call("t_strong"), Turn(text="Done."))
    h = pair(brain, phone)
    tid = submit(phone, h, "Send money").json()["task"]["id"]
    t = wait_for(phone, h, tid, {"WAITING_FOR_APPROVAL"})
    r = phone.post(f"/api/approvals/{t['approval']['id']}", json={"approve": True}, headers=hdr(h))
    assert r.status_code == 409 and ran == []
    phone.post(f"/api/tasks/{tid}/cancel", headers=hdr(h))
    t = wait_for(phone, h, tid, {"CANCELLED", "FAILED"})
    assert ran == []


def test_cancel_while_waiting_for_approval(env):
    brain, phone, _, ran = env
    brain.agent.provider = ScriptedModel(call("t_confirm", x="a"), call("t_verified", x="b"), Turn(text="ok"))
    h = pair(brain, phone)
    tid = submit(phone, h, "Do two things").json()["task"]["id"]
    wait_for(phone, h, tid, {"WAITING_FOR_APPROVAL"})
    assert phone.post(f"/api/tasks/{tid}/cancel", headers=hdr(h)).json()["cancelled"] is True
    t = wait_for(phone, h, tid, {"CANCELLED"})
    assert ran == [] and "Cancelled" in t["report"]


def test_emergency_stop_suspends_until_resumed_on_the_laptop(env):
    brain, phone, laptop, ran = env
    brain.agent.provider = ScriptedModel(call("t_confirm", x="a"), Turn(text="ok"))
    h = pair(brain, phone)
    tid = submit(phone, h, "Do a thing").json()["task"]["id"]
    wait_for(phone, h, tid, {"WAITING_FOR_APPROVAL"})
    assert phone.post("/api/stop", headers=hdr(h)).json()["stopped"] is True
    wait_for(phone, h, tid, {"CANCELLED"})
    assert submit(phone, h, "Open Safari", rid="req-after-stop").status_code == 423
    assert laptop.post("/remote/telegram-link", headers={"x-token": brain.token}).status_code == 423
    assert laptop.post("/remote/resume", headers={"x-token": brain.token}).json() == {"suspended": False}
    brain.agent.provider = ScriptedModel(call("t_verified", x="again"), Turn(text="ok"))
    tid = submit(phone, h, "Open Safari", rid="req-after-resume").json()["task"]["id"]
    assert wait_for(phone, h, tid, {"COMPLETED"})["outcome"] == "verified"
    assert ran == ["verified:again"]


def test_kill_switch_blocks_phone_commands(env):
    brain, phone, _, _ = env
    h = pair(brain, phone)
    brain.kill.trigger("test")
    assert submit(phone, h, "Open Safari").status_code == 423


def test_interrupted_tasks_are_marked_failed_after_restart(make_brain, approve_all):
    brain = make_brain(approve_all)
    brain.vault.set("remote_tasks", [{"id": "t_old", "device": "dev_x", "text": "open safari", "request_id": "r", "state": "RUNNING",
                                      "created": 1.0, "updated": 1.0, "steps": [], "outcome": "", "report": "", "reply": "", "approval": None}])
    again = make_brain(approve_all)
    t = again.tasks.get("t_old")
    assert t is not None and t.state is S.FAILED and t.outcome == "interrupted" and "restarted" in t.report


def test_judge_rules():
    assert judge("what is 2+2", [])[0:2] == (S.COMPLETED, "answer_only")
    assert judge("open safari", [])[0:2] == (S.FAILED, "not_done")
    ok = {"tool": "app_open", "summary": "Open Safari", "ok": True}
    assert judge("open safari", [ok])[1] == "ok"
    assert judge("open safari", [ok | {"verified": True, "evidence": "e"}])[1] == "verified"
    assert judge("open safari", [ok | {"verified": True}, ok | {"verified": False}])[1] == "unverified"
    bad = {"tool": "app_open", "summary": "Open chat gpt", "ok": False, "error": "no such app"}
    assert judge("open chat gpt", [bad])[0:2] == (S.FAILED, "failed")
    # A failed first try that a later step made up for is "recovered", not a failure...
    web = {"tool": "browser_open", "summary": "Open https://chatgpt.com", "ok": True, "verified": True, "evidence": "tab shows chatgpt.com"}
    state, outcome, report = judge("open chat gpt", [bad, web])
    assert (state, outcome) == (S.COMPLETED, "verified") and "↺" in report
    # ...but an unrelated failure, with nothing to show the request was covered, still counts.
    weird = {"tool": "time_now", "summary": "Time", "ok": True}
    assert judge("what time is it", [weird, bad | {"tool": "time_now"}])[1] == "partial"


def test_every_part_of_a_request_must_be_done():
    opened = {"tool": "app_open", "summary": "Open Spotify", "ok": True, "verified": True, "evidence": "Spotify is running"}
    state, outcome, report = judge("Open Spotify and play some music", [opened])
    assert (state, outcome) == (S.COMPLETED, "partial") and "✗ Not done: “play some music”" in report
    played = {"tool": "music_control", "summary": "Spotify: play", "ok": True, "verified": True, "evidence": "Spotify is playing"}
    assert judge("Open Spotify and play some music", [opened, played])[1] == "verified"
    # "and" inside a search phrase is not a second job
    s = {"tool": "browser_search", "summary": "Search", "ok": True, "verified": True, "evidence": "tab"}
    assert judge("search for salt and pepper recipes", [s])[1] == "verified"
    assert judge("Ok open chrome, then search for cricket scores", [s])[1] == "verified"
    tabs = {"tool": "browser_close_tabs", "summary": "Close tabs", "ok": True, "verified": True, "evidence": "closed 2"}
    assert judge("Close the both tabs recently opened", [tabs])[1] == "verified"


def test_skipped_parts_get_one_more_attempt(env):
    brain, phone, _, ran = env
    from jarvis_brain.remote.coverage import VERB_TOOLS

    VERB_TOOLS["play"] = ("music_control",)  # strict for this test: only the real music tool can "play"
    VERB_TOOLS["open"] = ("t_verified",)
    model = ScriptedModel(call("t_verified", x="Spotify"), Turn(text="Opened Spotify."), Turn(text="I can't play music, sorry."))
    brain.agent.provider = model
    h = pair(brain, phone)
    t = wait_for(phone, h, submit(phone, h, "Open Spotify and play some music").json()["task"]["id"], {"COMPLETED", "FAILED"})
    assert t["outcome"] == "partial" and "Not done: “play some music”" in t["report"]
    assert t["reply"] == "I can't play music, sorry."  # the extra attempt happened, and its honest answer is what you see
    assert model.turns == []


# ---------------------------------------------------------------- notifications


def test_telegram_sends_only_to_the_owner_and_redacts(make_brain, approve_all):
    brain = make_brain(approve_all)
    sent: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:  # stand-in for api.telegram.org
        sent.append(json.loads(req.content or b"{}"))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent)}})

    tg = Telegram(brain.egress, brain.vault, brain.log, token=lambda: "123:abc", transport=httpx.MockTransport(handler))
    import asyncio

    assert asyncio.run(tg.send("before link"))["ok"] is False  # never sends anywhere until an owner is linked
    assert sent == []
    tg.set_owner(4242, 77, "dev_x", "Telegram @owner")
    assert asyncio.run(tg.send("my api key is sk-ant-abcdefghijklmnopqrstuvwxyz123"))["ok"] is True  # fake secret for the test; leakcheck: allow
    assert sent[-1]["chat_id"] == 4242
    assert "sk-ant" not in sent[-1]["text"] and "REDACTED" in sent[-1]["text"]
    assert tg.status() == {"token": True, "linked": True, "user": "Telegram @owner"}


def test_telegram_failure_is_reported_not_hidden(make_brain, approve_all):
    brain = make_brain(approve_all)
    brain.vault.set("telegram_chat_id", 1)
    tg = Telegram(brain.egress, brain.vault, brain.log, token=lambda: "123:abc",
                  transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"ok": False, "description": "Unauthorized"})))
    import asyncio

    res = asyncio.run(tg.send("hello"))
    assert res["ok"] is False and "Unauthorized" in res["error"]


def test_notifier_alerts_once_per_state_and_only_for_results():
    hub = Hub()
    q = hub.subscribe()
    sent: list[str] = []

    class FakeTelegram:
        chat_id = 1

        async def send(self, text: str) -> dict[str, Any]:
            sent.append(text)
            return {"ok": True}

    import asyncio

    async def go() -> None:
        n = Notifier(hub, FakeTelegram())  # type: ignore[arg-type]
        base = {"id": "t_1", "text": "open safari", "report": "✓ opened", "reply": "", "outcome": "verified", "approval": None}
        for st in ["QUEUED", "RUNNING", "COMPLETED", "COMPLETED"]:
            n.task_event(base | {"state": st})
        await asyncio.sleep(0)

    asyncio.run(go())
    assert q.qsize() == 4  # the live feed sees every change
    assert len(sent) == 1 and "Done" in sent[0]  # Telegram only gets the result, once


def test_alert_text_says_where_to_approve():
    t = {"id": "t_1", "text": "send report", "state": "WAITING_FOR_APPROVAL", "report": "", "reply": "",
         "approval": {"id": "p", "summary": "Send the report to Arjun", "tier": "CONFIRM", "where": "approve on the phone or the laptop"}}
    txt = alert_text(t)
    assert "Send the report to Arjun" in txt and "approve on the phone" in txt


def test_close_commands_are_actions_not_answers():
    assert judge("Close the Michael Jackson tab", [])[0:2] == (S.FAILED, "not_done")
    assert judge("quit safari", [])[0:2] == (S.FAILED, "not_done")


def test_protected_apps_are_never_quit():
    import asyncio

    from jarvis_brain.tools.builtin import app_quit

    for name in ["Finder", "JARVIS", "loginwindow", "Tailscale"]:
        with pytest.raises(PermissionError):
            asyncio.run(app_quit(name))


def test_tasks_remember_what_earlier_tasks_really_did(env):
    brain, phone, _, _ = env
    h = pair(brain, phone)
    first = ScriptedModel(call("t_verified", x="the Michael Jackson page"), Turn(text="Opened."))
    brain.agent.provider = first
    wait_for(phone, h, submit(phone, h, "search for michael jackson", rid="req-mj-1").json()["task"]["id"], {"COMPLETED"})
    second = ScriptedModel(Turn(text="Which tab?"))
    seen: list[str] = []

    async def chat(system, messages, tools):  # noqa: ANN001
        seen.append(system)
        return Turn(text="ok")

    second.chat = chat  # type: ignore[method-assign]
    brain.agent.provider = second
    wait_for(phone, h, submit(phone, h, "what did you just do?", rid="req-mj-2").json()["task"]["id"], {"COMPLETED", "FAILED"})
    assert "search for michael jackson" in seen[0] and "saw the Michael Jackson page on screen" in seen[0]


def test_questions_about_the_mac_must_be_answered_by_looking():
    opened = {"tool": "app_open", "summary": "Open Calculator", "ok": True, "verified": True, "evidence": "Calculator is running"}
    state, outcome, report = judge("Open Calculator and tell me what buttons it has", [opened])
    assert outcome == "partial" and "Not done: “tell me what buttons it has”" in report
    looked = {"tool": "ui_inspect", "summary": "Look at Calculator", "ok": True}
    assert judge("Open Calculator and tell me what buttons it has", [opened, looked])[1] == "verified"
    assert judge("what is the capital of France", [])[1] == "answer_only"  # general questions are still just answers
    assert judge("tell me a joke", [])[1] == "answer_only"


def test_a_question_about_the_mac_answered_from_memory_is_not_done():
    state, outcome, report = judge("What buttons does Calculator have?", [])
    assert (state, outcome) == (S.FAILED, "not_done") and "Not done: “What buttons does Calculator have”" in report
