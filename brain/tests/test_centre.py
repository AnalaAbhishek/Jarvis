from __future__ import annotations

import asyncio
import json
import time

import pytest

from jarvis_brain import system as S
from jarvis_brain.hudtasks import HudTasks

run = asyncio.run

TOP = """Processes: 675 total, 3 running, 672 sleeping, 3000 threads
Load Avg: 1.93, 1.88, 1.44
CPU usage: 12.50% user, 8.33% sys, 79.17% idle

Processes: 675 total, 2 running, 673 sleeping, 3001 threads
Load Avg: 1.93, 1.88, 1.44
CPU usage: 4.10% user, 3.30% sys, 92.60% idle
"""
VM = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               12345.
Pages active:                            300000.
Pages inactive:                          280000.
Pages speculative:                         1000.
Pages wired down:                        150000.
Pages occupied by compressor:            100000.
"""
NETSTAT = """Name       Mtu   Network       Address            Ipkts Ierrs     Ibytes    Opkts Oerrs     Obytes  Coll
lo0        16384 <Link#1>                          1000     0     200000     1000     0     200000     0
en0        1500  <Link#6>    aa:bb:cc:dd:ee:ff   5000     0   12345678     4000     0    2345678     0
en0        1500  192.168.1     192.168.1.57       5000     -   12345678     4000     -    2345678     -
"""
PMSET = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=21954659)\t70%; discharging; 19:49 remaining present: true\n"
PS = """    1   0.0  0.1 /sbin/launchd
 3303  12.9  0.5 /Applications/My App.app/Contents/MacOS/My App
  568   9.5  0.2 /usr/sbin/coreaudiod
"""


def test_parsers_read_real_macos_output():
    cpu = S.parse_top_cpu(TOP)
    assert cpu["pct"] == 7.4 and cpu["user"] == 4.1  # the LAST sample (the first is an average since boot)
    mem = S.parse_vm_stat(VM, 17179869184)
    assert mem["used"] == 550000 * 16384 and mem["pct"] == 52.5 and mem["approx"] is True
    assert S.parse_swap("vm.swapusage: total = 2048.00M  used = 1081.25M  free = 966.75M  (encrypted)") == {"used_mb": 1081.2, "total_mb": 2048.0, "pct": 52.8}
    assert S.parse_swap("vm.swapusage: total = 0.00M  used = 0.00M  free = 0.00M")["pct"] == 0.0
    assert S.parse_default_iface("   route to: default\n  interface: en0\n") == "en0"
    assert S.parse_netstat(NETSTAT, "en0") == (12345678, 2345678) and S.parse_netstat(NETSTAT, "lo0") == (200000, 200000)  # with or without an address column
    assert S.parse_pmset(PMSET) == {"pct": 70, "state": "discharging", "remaining": "19:49", "on_ac": False}
    assert S.parse_pmset("Now drawing from 'AC Power'\n") is None  # a desktop Mac has no battery
    assert S.parse_pmset("Now drawing from 'AC Power'\n -InternalBattery-0\t100%; charged; 0:00 remaining present: true")["state"] == "charged"
    assert S.parse_pmset("x\t70%; discharging; (no estimate) present: true")["remaining"] is None
    assert S.parse_boot_seconds("{ sec = 1795326731, usec = 123456 } Sun Nov 22 10:00:00 2026") == 1795326731
    ps = S.parse_ps(PS)
    assert ps["count"] == 3 and ps["top"][1] == {"pid": 3303, "cpu": 12.9, "mem": 0.5, "name": "My App"}
    for bad in (S.parse_top_cpu, S.parse_swap, S.parse_default_iface, S.parse_boot_seconds):
        with pytest.raises(ValueError):
            bad("garbage")


class Cmds:
    """A fake `run`: answers each macOS command with canned output, counts calls, and can fail one command."""

    def __init__(self, fail=None):
        self.calls, self.fail, self.net = [], fail, 0

    async def __call__(self, argv, timeout=8.0):
        self.calls.append(argv[0])
        if argv[0] == self.fail:
            raise RuntimeError(f"{argv[0]} unavailable")
        if argv[0] == "top":
            return TOP
        if argv[0] == "sysctl":
            return "17179869184\n" if argv[-1] == "hw.memsize" else ("vm.swapusage: total = 0.00M  used = 0.00M  free = 0.00M" if "vm.swapusage" in argv else "{ sec = 1000, usec = 0 }")
        if argv[0] == "vm_stat":
            return VM
        if argv[0] == "route":
            return "  interface: en0\n"
        if argv[0] == "netstat":
            self.net += 1_000_000
            return f"Name Mtu Network Address Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll\nen0 1500 <Link#6> aa:bb 1 0 {10_000_000 + self.net} 1 0 {5_000_000 + self.net // 2} 0\n"
        if argv[0] == "pmset":
            return PMSET
        if argv[0] == "ps":
            return PS
        raise AssertionError(argv)


def test_probe_returns_real_values_marks_gpu_and_temperature_unavailable_and_isolates_failures():
    t = [100.0]
    probe = S.SystemProbe(Cmds(), clock=lambda: t[0], now=lambda: 5000.0)
    a = run(probe.snapshot())
    assert a["cpu"]["pct"] == 7.4 and a["mem"]["pct"] == 52.5 and a["battery"]["pct"] == 70 and a["uptime_s"] == 4000
    assert a["processes"]["count"] == 3 and a["net"] == {"iface": "en0", "down_bps": None, "up_bps": None}  # a rate needs two samples
    assert a["gpu"] is None and a["temperature"] is None and "sudo" in a["unavailable"]["gpu"] and a["errors"] == {}
    t[0] = 110.0  # past the cache: a second sample gives real rates
    b = run(probe.snapshot())
    assert b["net"]["down_bps"] == 100_000 and b["net"]["up_bps"] == 50_000  # 1,000,000 bytes in 10 s and 500,000 out
    bad = S.SystemProbe(Cmds(fail="top"), clock=lambda: 0.0)
    c = run(bad.snapshot())
    assert c["cpu"] is None and "top unavailable" in c["errors"]["cpu"] and c["mem"]["pct"] == 52.5  # one broken metric hides nothing else


def test_probe_caches_for_a_moment_so_polling_cannot_hammer_the_system():
    cmds, t = Cmds(), [0.0]
    probe = S.SystemProbe(cmds, clock=lambda: t[0], ttl=2.5)
    run(probe.snapshot())
    n = len(cmds.calls)
    t[0] = 1.0
    run(probe.snapshot())
    assert len(cmds.calls) == n
    t[0] = 3.0
    run(probe.snapshot())
    assert len(cmds.calls) == 2 * n


def test_hud_tasks_follow_the_agents_real_events_and_never_invent_progress():
    now = [10.0]
    h = HudTasks(clock=lambda: now[0])
    rec = h.start(1, "what time is it", queued=False)
    assert rec["state"] == "RUNNING" and rec["steps"] == [] and rec["device"] == "hud"
    now[0] = 11.0
    h.on_event({"type": "steps", "id": 1, "name": "Get the time", "status": "running"})
    assert rec["steps"][0]["status"] == "running" and rec["steps"][0]["ok"] is False
    h.on_event({"type": "steps", "id": 1, "name": "Get the time", "status": "done"})
    assert len(rec["steps"]) == 1 and rec["steps"][0]["ok"] is True and rec["updated"] == 11.0
    assert h.on_event({"type": "state"}) is None
    done = h.finish(rec, True, "It is noon, sir.")
    assert done["state"] == "COMPLETED" and done["reply"] == "It is noon, sir." and h.on_event({"type": "steps", "id": 9, "name": "late", "status": "done"}) is None
    # A command that waits behind another is QUEUED, and only starts RUNNING when the agent itself announces its start.
    q = h.start(2, "second", queued=True)
    assert q["state"] == "QUEUED"
    assert h.on_event({"type": "steps", "reset": True}) is q and q["state"] == "RUNNING"
    failed = h.finish(q, False, "ValueError: boom")
    assert failed["state"] == "FAILED" and failed["outcome"] == "failed"
    assert [r["id"] for r in h.list()] == ["hud_2", "hud_1"]


def test_health_reports_real_components_and_real_warnings(make_brain, approve_all):
    b = make_brain(approve_all)
    h = run(b.health())
    json.dumps(h, default=str)  # must be sendable
    assert h["brain"]["ok"] and h["model"]["name"] is None and h["addons"] == {"loaded": [], "failed": []} and h["kill"]["configured"] is False
    texts = [w["text"] for w in h["warnings"]]
    assert any("Kill phrase not set" in t for t in texts) and any("Telegram is not linked" in t for t in texts) and any("No language model" in t for t in texts)
    assert {w["level"] for w in h["warnings"]} <= {"warn", "info"}


def _client(make_brain, approve_all, monkeypatch):
    from fastapi.testclient import TestClient

    from jarvis_brain.llm.base import Turn
    from jarvis_brain.server import create_app

    b = make_brain(approve_all)

    class P:
        cloud = False
        name = "fake"

        async def chat(self, system, messages, tools):
            return Turn(text="It is noon, sir.")

    b.agent.provider = P()

    async def keep():
        return "fake"

    b.choose_provider = keep
    b.voice._key = lambda: None
    return b, TestClient(create_app(b, allowed_hosts={"testserver"}))


def test_ws_serves_system_health_and_tasks_and_streams_task_events(make_brain, approve_all, monkeypatch):
    b, tc = _client(make_brain, approve_all, monkeypatch)

    async def fake_snapshot():
        return {"ts": 1.0, "cpu": {"pct": 7.4}, "gpu": None}

    b.system.snapshot = fake_snapshot
    with tc as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()  # hello
        ws.send_json({"type": "system"})
        m = ws.receive_json()
        assert m["type"] == "system" and m["cpu"]["pct"] == 7.4 and m["gpu"] is None
        ws.send_json({"type": "health"})
        m = ws.receive_json()
        assert m["type"] == "health" and m["model"]["name"] == "fake" and "warnings" in m
        ws.send_json({"type": "command", "id": 7, "text": "hello there"})
        states = []
        while True:
            m = ws.receive_json()
            if m["type"] == "task":
                states.append(m["task"]["state"])
                if m["task"]["state"] == "COMPLETED":
                    assert m["task"]["text"] == "hello there" and m["task"]["reply"] == "It is noon, sir." and m["task"]["id"] == "hud_7"
                    break
        assert states[0] == "RUNNING" and states[-1] == "COMPLETED"
        ws.send_json({"type": "tasks"})
        while True:
            m = ws.receive_json()
            if m["type"] == "tasks":
                break
        assert [t["id"] for t in m["tasks"]] == ["hud_7"] and m["tasks"][0]["state"] == "COMPLETED"
        ws.send_json({"type": "task_cancel", "id": "hud_7"})
        while True:
            m = ws.receive_json()
            if m["type"] == "task_cancel_result":
                break
        assert m["ok"] is False and "kill switch" in m["reason"]  # an honest refusal, not a pretend cancel
        ws.send_json({"type": "task_cancel", "id": "t_nonexistent"})
        while True:
            m = ws.receive_json()
            if m["type"] == "task_cancel_result":
                break
        assert m["ok"] is False


def test_engine_task_events_reach_the_screen(make_brain, approve_all, monkeypatch):
    b, tc = _client(make_brain, approve_all, monkeypatch)
    with tc as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        b.ui_event({"type": "task", "task": {"id": "t_1", "state": "PLANNING"}})  # what Brain.task_event now also does
        m = ws.receive_json()
        assert m == {"type": "task", "task": {"id": "t_1", "state": "PLANNING"}}


def test_ws_voice_set_mutes_and_reports_the_new_state(make_brain, approve_all, monkeypatch):
    b, tc = _client(make_brain, approve_all, monkeypatch)
    b.voice._key = lambda: "fish_test_key_1234567890"
    with tc as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "voice_set", "enabled": False})
        m = ws.receive_json()
        assert m["type"] == "health" and m["voice"]["enabled"] is False and "muted" in m["voice"]["status"]
        ws.send_json({"type": "voice_set", "enabled": True})
        assert ws.receive_json()["voice"]["enabled"] is True
    b2, tc2 = _client(make_brain, approve_all, monkeypatch)  # no Fish key: there is nothing to mute, and nothing is pretended
    with tc2 as c, c.websocket_connect(f"/ws?token={b2.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "voice_set", "enabled": True})
        assert ws.receive_json()["voice"]["available"] is False
