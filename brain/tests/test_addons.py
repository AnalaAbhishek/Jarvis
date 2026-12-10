"""Private add-ons: loaded from <data folder>/addons/, a broken one never stops FRIDAY."""

from __future__ import annotations

import asyncio

from jarvis_brain.brief import build_brief
from jarvis_brain.live import opener_for
from jarvis_brain.security.tiers import Tier

GOOD = '''
from jarvis_brain.security.tiers import Tier, ToolSpec

def setup(brain):
    async def hello():
        return "hi"
    brain.registry.register(ToolSpec("addon_hello", Tier.FREE, "test tool", lambda a: "Say hi", None, {"type": "object", "properties": {}}, hello))

    async def brief(_b):
        return {"line": "Side project: 2 of 5 done.", "attention": ["side project review due"]}

    async def greeting(_b):
        return ["Side project deadline in 4 days."]

    async def watch(order):
        return {"ok": True, "summary": "watched"}

    return {"brief": brief, "greeting": greeting, "runners": {"side_watch": watch},
            "orders": [{"id": "side_watch", "title": "Side watch", "kind": "side_watch", "enabled": False,
                        "schedule": {"type": "interval", "every_min": 60}, "cap": 4, "description": "test"}]}
'''


def test_addons_load_and_feed_tools_brief_greeting_and_autopilot(tmp_path, make_brain, approve_all, monkeypatch):
    monkeypatch.delenv("JARVIS_ADDONS", raising=False)
    (tmp_path / "addons").mkdir()
    (tmp_path / "addons" / "side.py").write_text(GOOD)
    (tmp_path / "addons" / "broken.py").write_text("raise RuntimeError('nope')\n")
    (tmp_path / "addons" / "nosetup.py").write_text("x = 1\n")
    (tmp_path / "addons" / "_private_helper.py").write_text("raise SystemExit('must not be imported')\n")
    b = make_brain(approve_all)
    assert b.addons.status()["loaded"] == ["side"]
    assert {f["name"] for f in b.addons.failed} == {"broken", "nosetup"}
    assert b.registry.get("addon_hello").tier is Tier.FREE
    assert "side_watch" in {o["id"] for o in b.autopilot.orders()} and b.autopilot.order("side_watch")["enabled"] is False
    assert "side_watch" in b.autopilot.runners
    brief = asyncio.run(build_brief(b, 0))
    assert "Side project: 2 of 5 done." in brief["text"] and "side project review due" in brief["attention"]
    assert "Side project deadline in 4 days." in asyncio.run(opener_for(b, "start"))
    warnings = " ".join(w["text"] for w in asyncio.run(b.health())["warnings"])
    assert "Add-on broken did not load" in warnings and "Add-on nosetup did not load" in warnings
    events = [e["event"] for e in b.log.since(0)]
    assert events.count("addon.loaded") == 1 and events.count("addon.failed") == 2


def test_addons_can_be_switched_off(tmp_path, make_brain, approve_all, monkeypatch):
    monkeypatch.setenv("JARVIS_ADDONS", "0")
    (tmp_path / "addons").mkdir()
    (tmp_path / "addons" / "side.py").write_text(GOOD)
    b = make_brain(approve_all)
    assert b.addons.status() == {"loaded": [], "failed": []}


def test_a_slow_or_failing_hook_is_skipped(tmp_path, make_brain, approve_all, monkeypatch):
    monkeypatch.setenv("JARVIS_ADDONS", "0")
    b = make_brain(approve_all)

    async def boom(_b):
        raise RuntimeError("file missing")

    async def slow(_b):
        await asyncio.sleep(10)

    async def ok(_b):
        return {"line": "fine", "attention": []}

    monkeypatch.setattr("jarvis_brain.addons.HOOK_TIMEOUT", 0.05)
    b.addons.loaded += [{"name": n, "hooks": {"brief": f}} for n, f in (("a", boom), ("b", slow), ("c", ok))]
    assert asyncio.run(b.addons.gather("brief", b)) == [{"line": "fine", "attention": []}]
