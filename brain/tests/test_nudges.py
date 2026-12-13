"""FRIDAY speaking up on its own: only when you're there, never too often, never in quiet hours, and only with true facts."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from jarvis_brain.nudges import BREAK_AFTER_S, DAILY_CAP, GAP_S, Nudger, in_quiet


class Vault(dict):
    def set(self, k: str, v: Any) -> None:
        self[k] = v


class Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def record(self, event: str, **kw: Any) -> None:
        self.events.append((event, kw))


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 14, 15, 0).timestamp()  # a Monday afternoon, outside quiet hours

    def __call__(self) -> float:
        return self.t


def make(snap: dict[str, Any] | None = None, *, on: bool = True, addon: list[dict[str, Any]] | None = None, unread: bool = False):
    clock, vault, log = Clock(), Vault(nudges_on=on, last_brief_ts=1000.0), Log()
    n = Nudger(vault, log, clock)

    async def snapshot() -> dict[str, Any]:
        return snap or {}

    async def gather(key: str, brain: Any) -> list[Any]:
        return [addon] if key == "nudges" and addon else []

    brain = SimpleNamespace(
        kill=SimpleNamespace(active=False), lock_required=False, unlocked=True, vault=vault,
        system=SimpleNamespace(snapshot=snapshot), addons=SimpleNamespace(gather=gather),
        autopilot=SimpleNamespace(unread_brief=unread),
    )
    return n, brain, clock, log


def tick(n: Nudger, brain: Any, busy: bool = False):
    return asyncio.run(n.tick(brain, busy=busy))


def later(n: Nudger, clock: Clock, seconds: float) -> None:
    """Time passes with you at the keyboard (the app reports every 30 s)."""
    clock.t += seconds
    n.update_presence(5, False)


LOW = {"battery": {"pct": 17, "on_ac": False}}


def test_off_by_default_says_nothing():
    n, brain, clock, _ = make(LOW, on=False)
    n.update_presence(5, False)
    assert tick(n, brain) is None
    assert n.allowed(busy=False, blocked=False) == "off"


def test_low_battery_is_said_once_with_the_real_number():
    n, brain, clock, log = make(LOW)
    n.update_presence(5, False)
    said = tick(n, brain)
    assert said is not None and said.kind == "battery:20" and "17%" in said.text
    later(n, clock, GAP_S + 1)
    assert n.allowed(busy=False, blocked=False) is None
    assert tick(n, brain) is None  # same discharge, same level: not again
    assert log.events == [("nudge", {"kind": "battery"})]  # the log keeps the kind, never the text


def test_battery_warns_again_at_ten_and_after_a_charge():
    n, brain, clock, _ = make(LOW)
    n.update_presence(5, False)
    assert tick(n, brain).kind == "battery:20"
    brain.system.snapshot = lambda: _ret({"battery": {"pct": 9, "on_ac": False}})
    later(n, clock, GAP_S + 1)
    assert tick(n, brain).kind == "battery:10"
    brain.system.snapshot = lambda: _ret({"battery": {"pct": 60, "on_ac": True}})
    later(n, clock, GAP_S + 1)
    assert tick(n, brain) is None
    brain.system.snapshot = lambda: _ret(LOW)
    later(n, clock, GAP_S + 1)
    assert tick(n, brain).kind == "battery:20"  # a new discharge may warn again


async def _ret(v: Any) -> Any:
    return v


def test_quiet_when_away_locked_busy_or_blocked():
    n, brain, clock, _ = make(LOW)
    assert tick(n, brain) is None  # the app hasn't reported anyone at the computer
    n.update_presence(600, False)
    assert n.allowed(busy=False, blocked=False) == "you're away"
    n.update_presence(5, True)
    assert n.allowed(busy=False, blocked=False) == "you're away"
    n.update_presence(5, False)
    assert n.allowed(busy=True, blocked=False) == "already talking"
    assert n.allowed(busy=False, blocked=True) == "kill switch or locked"
    clock.t += 200  # the app stopped reporting (asleep, quit): assume nobody is there
    assert n.allowed(busy=False, blocked=False) == "you're away"


def test_quiet_hours_wrap_past_midnight():
    assert in_quiet(datetime(2026, 1, 1, 23, 30), "23:00", "07:00")
    assert in_quiet(datetime(2026, 1, 1, 3, 0), "23:00", "07:00")
    assert not in_quiet(datetime(2026, 1, 1, 7, 0), "23:00", "07:00")
    assert in_quiet(datetime(2026, 1, 1, 13, 0), "12:00", "14:00")
    assert not in_quiet(datetime(2026, 1, 1, 13, 0), "08:00", "08:00")
    n, brain, clock, _ = make(LOW)
    clock.t = datetime(2026, 12, 14, 23, 30).timestamp()
    n.update_presence(5, False)
    assert n.allowed(busy=False, blocked=False) == "quiet hours"


def test_break_after_ninety_minutes_and_reset_by_a_real_break():
    n, brain, clock, _ = make()
    n.update_presence(5, False)
    clock.t += BREAK_AFTER_S - 60
    n.update_presence(5, False)
    assert tick(n, brain) is None
    clock.t += 120
    n.update_presence(5, False)
    said = tick(n, brain)
    assert said is not None and said.kind == "break" and "1 hour" in said.text
    n.update_presence(400, False)  # five minutes away from the keyboard counts as a break
    assert n.active_since is None


def test_one_nudge_per_twenty_minutes_and_a_daily_cap():
    extra = [{"id": f"x{i}", "text": f"Thing {i}", "cooldown_min": 600} for i in range(3)]
    n, brain, clock, _ = make(addon=extra)
    n.update_presence(5, False)
    assert tick(n, brain).text == "Thing 0"
    clock.t += 60
    n.update_presence(5, False)
    assert tick(n, brain) is None  # too soon
    clock.t += GAP_S
    n.update_presence(5, False)
    assert tick(n, brain).text == "Thing 1"
    n._count = DAILY_CAP
    clock.t += GAP_S + 1
    n.update_presence(5, False)
    assert n.allowed(busy=False, blocked=False) == "daily limit"


def test_unread_brief_is_mentioned_once_and_bad_addon_items_are_skipped():
    n, brain, clock, _ = make(addon=[{"text": "no id"}, "not a dict"], unread=True)  # type: ignore[list-item]
    n.update_presence(5, False)
    said = tick(n, brain)
    assert said is not None and said.kind.startswith("brief:")
    later(n, clock, GAP_S + 1)
    assert n.allowed(busy=False, blocked=False) is None
    assert tick(n, brain) is None


def test_settings_validate_quiet_hours():
    n, *_ = make()
    n.set_quiet("22:00", "06:30")
    assert n.quiet == ("22:00", "06:30")
    try:
        n.set_quiet("25:00", "06:00")
        raise AssertionError("a bad time must be refused")
    except ValueError:
        pass
    assert n.quiet == ("22:00", "06:30")


def test_brain_settings_and_presence_reach_the_nudger(make_brain, approve_all):
    """Through the real WebSocket: the switch is off by default, can be turned on, and the app's presence report is recorded."""
    import json

    from fastapi.testclient import TestClient

    from jarvis_brain.server import create_app

    b = make_brain(approve_all)
    with TestClient(create_app(b, allowed_hosts={"testserver"})) as client, client.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "settings_get"}))
        s = json.loads(ws.receive_text())
        assert s["nudges"]["on"] is False and s["nudges"]["quiet"] == ["23:00", "07:00"]
        ws.send_text(json.dumps({"type": "settings_set", "key": "nudges_on", "value": True}))
        s = json.loads(ws.receive_text())
        assert s["result"]["ok"] and s["nudges"]["on"] is True
        ws.send_text(json.dumps({"type": "settings_set", "key": "nudges_quiet", "value": ["25:00", "07:00"]}))
        assert json.loads(ws.receive_text())["result"]["ok"] is False
        ws.send_text(json.dumps({"type": "presence_state", "idle_s": 12, "locked": False}))
        ws.send_text(json.dumps({"type": "presence_state", "idle_s": "junk", "locked": False}))  # ignored, never crashes the brain
        ws.send_text(json.dumps({"type": "ping", "t": 1}))
        assert json.loads(ws.receive_text())["type"] == "pong"
    assert b.nudger.presence["idle_s"] == 12 and b.nudger.present()
