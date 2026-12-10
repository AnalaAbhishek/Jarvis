from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from pathlib import Path

import pytest

from jarvis_brain import autopilot as AP
from jarvis_brain.brief import activity, build_brief, compose

run = asyncio.run
# Sunday 22 Nov 2026, 07:00 local
BASE = datetime(2026, 11, 22, 7, 0).timestamp()


def ap_with(make_brain, approve_all, clock):
    b = make_brain(approve_all)
    b.autopilot._clock = lambda: clock[0]
    add_demo_addon(b)
    return b, b.autopilot


DEMO_ORDER = {"id": "demo_watch", "title": "Demo watch", "kind": "demo_watch", "enabled": False, "schedule": {"type": "interval", "every_min": 240}, "cap": 6,
              "description": "An add-on's standing order (test)."}


def add_demo_addon(b, line="Demo add-on: 1 of 3 things done.", attention=("1 demo item waiting",)):
    """A private add-on as the loader would register it: one extra order, plus brief and greeting facts."""

    async def brief(_b):
        return {"line": line, "attention": list(attention)}

    async def greeting(_b):
        return ["Demo goal: 3 days left."]

    b.addons.loaded.append({"name": "demo", "hooks": {"brief": brief, "greeting": greeting, "orders": [DEMO_ORDER]}})
    b.autopilot.extra_orders.append(dict(DEMO_ORDER))


def test_everything_starts_off_and_nothing_runs_without_the_master_switch(make_brain, approve_all):
    t = [BASE + 3600]
    b, ap = ap_with(make_brain, approve_all, t)
    assert ap.master is False and [o["enabled"] for o in ap.orders()] == [False, False, False] and {o["id"] for o in ap.orders()} == {"morning_brief", "demo_watch", "system_watch"}
    ap.runners = {"morning_brief": lambda o: (_ for _ in ()).throw(AssertionError("must not run"))}
    ap.set_order("morning_brief", {"enabled": True})
    assert run(ap.tick()) == []  # the order is enabled but the master switch is off
    ap.set_master(True)
    b.kill.active  # property access only
    ap._blocked = lambda: True
    assert run(ap.tick()) == []  # kill switch active: skipped


def test_order_changes_are_validated_saved_and_logged(make_brain, approve_all):
    b, ap = ap_with(make_brain, approve_all, [BASE])
    for oid, bad in (("morning_brief", {"at": "8am"}), ("morning_brief", {"at": "25:00"}), ("morning_brief", {"every_min": 30}), ("demo_watch", {"at": "08:00"}), ("demo_watch", {"every_min": 5}),
                     ("morning_brief", {"days": []}), ("morning_brief", {"days": [7]}), ("morning_brief", {"cap": 0}), ("morning_brief", {"cap": 99}), ("morning_brief", {"enabled": "yes"}),
                     ("morning_brief", {"shell": "rm"}), ("morning_brief", {}), ("nope", {"enabled": True})):
        with pytest.raises(ValueError):
            ap.set_order(oid, bad)
    o = ap.set_order("morning_brief", {"enabled": True, "at": "07:30", "days": [0, 2, 4, 2], "cap": 2})
    assert o["enabled"] and o["schedule"] == {"type": "daily", "at": "07:30", "days": [0, 2, 4]} and o["cap"] == 2
    assert ap.order("demo_watch")["enabled"] is False  # others untouched
    assert ap.set_order("demo_watch", {"every_min": 120})["schedule"]["every_min"] == 120
    ap.set_master(True)
    events = [e["event"] for e in b.log.since(0)]
    assert "autopilot.order" in events and "autopilot.master" in events


def test_scheduling_daily_catch_up_cap_and_interval(make_brain, approve_all):
    t = [BASE]  # Sunday 07:00
    b, ap = ap_with(make_brain, approve_all, t)
    calls = []

    async def runner(o):
        calls.append(o["id"])
        return {"ok": True, "summary": "ran"}

    ap.runners = {"morning_brief": runner, "demo_watch": runner, "system_watch": runner}
    ap.set_master(True)
    ap.set_order("morning_brief", {"enabled": True})  # 08:00 daily
    assert run(ap.tick()) == [] and calls == []  # before 08:00
    t[0] = BASE + 3600 * 1.5  # 08:30: late is fine, it is due
    assert [e["order"] for e in run(ap.tick())] == ["morning_brief"] and calls == ["morning_brief"]
    t[0] += 600
    assert run(ap.tick()) == []  # once per day
    t[0] = BASE + 86400 + 3600 * 1.2  # Monday 08:12
    assert len(run(ap.tick())) == 1
    ap.set_order("morning_brief", {"days": [0]})  # Mondays only
    t[0] = BASE + 2 * 86400 + 3600 * 2  # Tuesday: not a listed day
    assert run(ap.tick()) == []
    # interval order: due at once, then only after the interval, and never past its daily cap
    ap.set_order("demo_watch", {"enabled": True, "every_min": 60, "cap": 2})
    t[0] = BASE + 3 * 86400
    assert [e["order"] for e in run(ap.tick())] == ["demo_watch"]
    t[0] += 1800
    assert run(ap.tick()) == []
    t[0] += 1900
    assert [e["order"] for e in run(ap.tick())] == ["demo_watch"]
    t[0] += 7200
    assert run(ap.tick()) == []  # cap of 2 reached for today


def test_a_run_is_journaled_logged_and_failures_are_contained(make_brain, approve_all, monkeypatch):
    t = [BASE]
    b, ap = ap_with(make_brain, approve_all, t)
    sent = []

    async def notify(oid, text):
        sent.append((oid, text))
        return True

    ap._notify = notify

    async def good(o):
        return {"ok": True, "summary": "all fine", "findings": ["a"], "notify_text": "hello"}

    async def boom(o):
        raise RuntimeError("disk on fire")

    async def slow(o):
        await asyncio.sleep(1)

    ap.runners = {"morning_brief": good, "demo_watch": boom, "system_watch": slow}
    monkeypatch.setattr(AP, "RUN_TIMEOUT", 0.05)
    e1, e2, e3 = run(ap.run_order("morning_brief")), run(ap.run_order("demo_watch")), run(ap.run_order("system_watch"))
    assert e1["ok"] and e1["notified"] and sent == [("morning_brief", "hello")]
    assert not e2["ok"] and e2["summary"].startswith("failed: RuntimeError: disk on fire")
    assert not e3["ok"] and "took longer" in e3["summary"]
    assert [j["order"] for j in ap.journal(10)] == ["system_watch", "demo_watch", "morning_brief"]  # newest first
    assert [(e["order"], e["ok"]) for e in b.log.since(0) if e["event"] == "autopilot.run"] == [("morning_brief", True), ("demo_watch", False), ("system_watch", False)]

    async def bad_notify(oid, text):
        raise RuntimeError("telegram down")

    ap._notify = bad_notify
    e = run(ap.run_order("morning_brief"))
    assert e["ok"] and e["notified"] is False and "telegram down" in e["notify_error"]  # an alert failure never fails the routine

    async def declined(oid, text):
        return False  # alerts are off: nothing was sent, so the journal must not say it was

    ap._notify = declined
    assert run(ap.run_order("morning_brief"))["notified"] is False


def test_manual_runs_do_not_count_toward_the_cap_or_the_schedule(make_brain, approve_all):
    t = [BASE + 3600 * 2]
    b, ap = ap_with(make_brain, approve_all, t)

    async def r(o):
        return {"ok": True, "summary": "x"}

    ap.runners = {"morning_brief": r}
    ap.set_master(True)
    ap.set_order("morning_brief", {"enabled": True})
    run(ap.run_order("morning_brief", manual=True))
    assert ap.order("morning_brief")["runs_today"] == 0 and ap.order("morning_brief")["last_run"] is None
    assert len(run(ap.tick())) == 1  # the scheduled run still happens


def test_system_watch_reports_only_new_problems(make_brain, approve_all):
    b, ap = ap_with(make_brain, approve_all, [BASE])
    runners = AP.make_runners(b)

    state = {"disk": 95.0}

    async def snap():
        return {"disk": {"pct": state["disk"], "free": 3e10}, "battery": None}

    async def health():
        return {"warnings": [{"level": "warn", "text": "Kill phrase not set: the emergency phrase is not armed (npm run brain:kill-phrase)"}, {"level": "info", "text": "ignored"}]}

    b.system.snapshot, b.health = snap, health
    s1 = run(runners["system_watch"]({}))
    assert "disk 95% full" in s1["notify_text"] and "Kill phrase not set" in s1["notify_text"] and "ignored" not in s1["notify_text"]
    s2 = run(runners["system_watch"]({}))
    assert "notify_text" not in s2 and s2["summary"] == "Nothing new"  # the same problems do not nag every hour
    state["disk"] = 50.0
    assert run(runners["system_watch"]({}))["summary"] == "Nothing new"
    state["disk"] = 96.0
    assert "disk 96% full" in run(runners["system_watch"]({}))["notify_text"]  # a problem that returns is new again


def test_activity_counts_come_from_log_entries():
    e = lambda ev, **k: {"event": ev, "ts": 1.0, **k}  # noqa: E731
    a = activity([e("command"), e("command"), e("tool.result", ok=True, tool="battery"), e("tool.result", ok=True, tool="battery"), e("tool.result", ok=False, tool="phone_task", error="locked: the phone is locked"),
                  e("tool.authorize", tier="CONFIRM"), e("tool.authorize", tier="FREE"), e("hud.approval", approve=True), e("hud.approval", approve=False),
                  e("remote.task", task="t1", state="PLANNING"), e("remote.task", task="t1", state="COMPLETED"), e("remote.task", task="t2", state="FAILED"), e("remote.task", task="t2", state="FAILED"),
                  e("autopilot.run", ok=True), e("autopilot.run", ok=False), e("command.error"), e("killswitch.triggered")])
    assert (a["commands"], a["tool_calls"], a["tool_failures"], a["approvals_asked"], a["approved"], a["denied"]) == (2, 3, 1, 1, 1, 1)
    assert (a["engine_completed"], a["engine_failed"], a["autopilot_runs"], a["autopilot_failed"], a["errors"], a["kill_events"]) == (1, 1, 2, 1, 1, 1)  # a task counts once, by its last state
    assert a["top_tools"] == ["battery", "phone_task"] and a["failures"] == [{"tool": "phone_task", "error": "locked: the phone is locked"}]


def test_brief_text_is_composed_from_counted_facts_only(make_brain, approve_all, tmp_path):
    b, ap = ap_with(make_brain, approve_all, [BASE])
    t0 = time.time()
    b.log.record("command", text="x")
    b.log.record("tool.result", ok=True, tool="battery")
    b.log.record("tool.result", ok=False, tool="phone_task", error="locked")

    async def snap():
        return {"disk": {"pct": 92.0, "free": 3.9e10}, "battery": {"pct": 12, "on_ac": False}}

    b.system.snapshot = snap
    brief = run(build_brief(b, t0 - 5))
    assert brief["activity"]["commands"] == 1 and brief["activity"]["tool_failures"] == 1
    text = brief["text"]
    assert "1 command run on this Mac" in text and "2 tool calls, 1 of them failed" in text and "Demo add-on: 1 of 3 things done." in text
    att = " | ".join(brief["attention"])
    assert "disk is 92% full" in att and "battery is 12%" in att and "1 demo item waiting" in att
    assert "Kill phrase not set" in att and "1 failure" in att
    quiet = compose({"since": BASE - 3600, "generated": BASE, "activity": activity([]), "extra": [], "attention": []}, "sir")
    assert "nothing has been run" in quiet and quiet.endswith("Nothing needs your attention right now.")


def test_ws_autopilot_flow(make_brain, approve_all, tmp_path):
    from fastapi.testclient import TestClient

    from jarvis_brain.server import create_app

    b = make_brain(approve_all)
    add_demo_addon(b)

    async def keep():
        return "spoken"

    b.choose_provider = keep
    b.voice._key = lambda: None
    spoken = []

    async def fake_speak(text, fixed=False):
        spoken.append(text)
        return True

    b.voice._speak_here = fake_speak
    with TestClient(create_app(b, allowed_hosts={"testserver"})) as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "autopilot"})
        m = ws.receive_json()
        assert m["type"] == "autopilot" and m["master"] is False and len(m["orders"]) == 3 and m["journal"] == [] and m["brief"] is None and m["unread"] is False and "result" not in m
        ws.send_json({"type": "autopilot_master", "enabled": True})
        m = ws.receive_json()
        assert m["master"] is True and m["result"]["ok"] and "ON" in m["result"]["reason"]
        ws.send_json({"type": "autopilot_order", "id": "morning_brief", "patch": {"at": "9am"}})
        assert ws.receive_json()["result"]["ok"] is False
        ws.send_json({"type": "autopilot_order", "id": "morning_brief", "patch": {"enabled": True, "at": "07:45"}})
        m = ws.receive_json()
        assert m["result"]["ok"] and next(o for o in m["orders"] if o["id"] == "morning_brief")["schedule"]["at"] == "07:45"
        ws.send_json({"type": "brief_now"})
        m = ws.receive_json()
        assert m["result"]["ok"] and m["brief"]["text"].startswith(("Good morning", "Good afternoon", "Good evening")) and m["unread"] is False  # asked for by the user: already read
        ws.send_json({"type": "autopilot_run", "id": "system_watch"})
        got = [ws.receive_json(), ws.receive_json()]
        assert {g["type"] for g in got} == {"autopilot_event", "autopilot"}
        final = next(g for g in got if g["type"] == "autopilot")
        assert final["result"]["ok"] is True and final["journal"][0]["order"] == "system_watch" and final["journal"][0]["manual"] is True
        ws.send_json({"type": "brief_speak"})
        assert ws.receive_json()["result"]["ok"] is False  # voice has no key here: honest refusal
        ws.send_json({"type": "autopilot_run", "id": "ghost"})
        assert ws.receive_json()["result"] == {"ok": False, "reason": "unknown order"}


def test_unread_brief_is_mentioned_when_jarvis_wakes_and_tools_have_the_right_tiers(make_brain, approve_all, tmp_path):
    from fastapi.testclient import TestClient

    from jarvis_brain.security.tiers import Tier
    from jarvis_brain.server import create_app

    b = make_brain(approve_all)
    assert b.registry.get("brief_me").tier is Tier.FREE and b.registry.get("autopilot_status").tier is Tier.FREE and b.registry.get("autopilot_set").tier is Tier.CONFIRM
    assert b.registry.get("autopilot_set").describe({"enabled": True}) == "Turn autopilot ON" and b.registry.get("autopilot_set").describe({"enabled": False, "order": "system_watch"}) == "Disable standing order system_watch: "
    out = run(b.registry.get("autopilot_set").fn(enabled=True))
    assert out == {"autopilot_on": True} and run(b.registry.get("autopilot_status").fn())["autopilot_on"] is True
    b.vault.set("brief_unread", True)
    b.voice._key = lambda: "k"
    spoken = []

    async def fake_speak(text, fixed=False):
        spoken.append(text)
        return True

    async def keep():
        return "x"

    b.voice._speak_here = fake_speak
    b.choose_provider = keep
    with TestClient(create_app(b, allowed_hosts={"testserver"})) as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "wake", "source": "clap", "text": "Good evening, sir."})
        ws.send_json({"type": "ping", "t": 1})
        ws.receive_json()
    assert spoken == ["Good evening, sir. Your brief is ready; just ask me to brief you."]


def test_brain_notify_is_true_only_when_a_telegram_message_really_goes_out(make_brain, approve_all):
    b = make_brain(approve_all)
    sent = []

    async def fake_send(text, **k):
        sent.append(text)
        return {"ok": True}

    b.telegram.send = fake_send
    b.telegram.set_owner(5, 5, "dev", "Owner")
    b.vault.set("telegram_alerts", False)
    assert run(b._autopilot_notify("x", "hello")) is False and sent == []  # alerts off: not sent, not claimed
    b.vault.set("telegram_alerts", True)
    assert run(b._autopilot_notify("x", "hello")) is True and sent == ["FRIDAY autopilot: hello"]
    b.telegram.clear_owner()
    assert run(b._autopilot_notify("x", "hello")) is False  # nowhere to send

    async def failing(text, **k):
        return {"ok": False, "error": "chat not found"}

    b.telegram.send = failing
    b.telegram.set_owner(5, 5, "dev", "Owner")
    with pytest.raises(RuntimeError, match="chat not found"):
        run(b._autopilot_notify("x", "hello"))
