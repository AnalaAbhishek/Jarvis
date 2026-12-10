"""The briefing: what FRIDAY did while you were away, and what needs you now.

Everything is counted from the tamper-evident action log and read from the live components (health, system, and any private add-ons). The text
is composed from those numbers with fixed sentences: no model writes it, so it cannot claim anything that did not happen.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from datetime import datetime
from typing import Any

TERMINAL = {"COMPLETED", "FAILED"}


def activity(entries: list[dict[str, Any]]) -> dict[str, Any]:
    cmds = [e for e in entries if e["event"] == "command"]
    results = [e for e in entries if e["event"] == "tool.result"]
    fails = [e for e in results if e.get("ok") is not True]
    asked = [e for e in entries if e["event"] == "tool.authorize" and e.get("tier") in ("CONFIRM", "STRONG")]
    answers = [e for e in entries if e["event"] in ("hud.approval", "telegram.approval", "remote.approval")]
    last: dict[str, str] = {}
    for e in entries:
        if e["event"] == "remote.task" and e.get("state") in TERMINAL:
            last[str(e.get("task"))] = str(e["state"])  # a task counts once, by its final state
    ap = [e for e in entries if e["event"] == "autopilot.run"]
    return {
        "commands": len(cmds),
        "tool_calls": len(results),
        "tool_failures": len(fails),
        "failures": [{"tool": str(e.get("tool", "?")), "error": str(e.get("error", "failed"))[:100]} for e in fails[-5:]],
        "top_tools": [t for t, _ in Counter(str(e.get("tool")) for e in results).most_common(5)],
        "approvals_asked": len(asked),
        "approved": sum(1 for e in answers if e.get("approve") is True),
        "denied": sum(1 for e in answers if e.get("approve") is False),
        "engine_completed": sum(1 for s in last.values() if s == "COMPLETED"),
        "engine_failed": sum(1 for s in last.values() if s == "FAILED"),
        "errors": sum(1 for e in entries if e["event"] in ("command.error", "remote.task_error")),
        "autopilot_runs": len(ap),
        "autopilot_failed": sum(1 for e in ap if e.get("ok") is not True),
        "kill_events": sum(1 for e in entries if e["event"].startswith("killswitch.")),
    }


def part_of_day(h: int) -> str:
    return "Good morning" if 5 <= h < 12 else "Good afternoon" if 12 <= h < 17 else "Good evening"


def compose(b: dict[str, Any], address: str = "sir") -> str:
    a, when = b["activity"], datetime.fromtimestamp(b["generated"])
    since = datetime.fromtimestamp(b["since"])
    label = since.strftime("%H:%M today") if since.date() == when.date() else since.strftime("%a %H:%M")
    s = [f"{part_of_day(when.hour)}, {address}."]
    if a["commands"] or a["tool_calls"] or a["engine_completed"] or a["engine_failed"]:
        bits = []
        if a["commands"]:
            bits.append(f"{a['commands']} command{'s' if a['commands'] != 1 else ''} run on this Mac")
        if a["tool_calls"]:
            bits.append(f"{a['tool_calls']} tool call{'s' if a['tool_calls'] != 1 else ''}" + (f", {a['tool_failures']} of them failed" if a["tool_failures"] else ""))
        if a["engine_completed"] or a["engine_failed"]:
            bits.append(f"{a['engine_completed']} Telegram task{'s' if a['engine_completed'] != 1 else ''} completed" + (f" and {a['engine_failed']} failed" if a["engine_failed"] else ""))
        s.append(f"Since {label}: " + "; ".join(bits) + ".")
    else:
        s.append(f"Since {label} nothing has been run.")
    if a["autopilot_runs"]:
        s.append(f"Autopilot ran {a['autopilot_runs']} routine{'s' if a['autopilot_runs'] != 1 else ''}" + (f" ({a['autopilot_failed']} failed)." if a["autopilot_failed"] else "."))
    if a["approvals_asked"]:
        s.append(f"You were asked to approve {a['approvals_asked']} action{'s' if a['approvals_asked'] != 1 else ''}: {a['approved']} approved, {a['denied']} denied.")
    s += [line for line in b.get("extra", []) if line]
    if b["attention"]:
        s.append("Needs your attention: " + "; ".join(b["attention"]) + ".")
    else:
        s.append("Nothing needs your attention right now.")
    return " ".join(s)


async def build_brief(brain: Any, since: float, now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    act = activity(brain.log.since(since))
    attention: list[str] = []
    pending = len(brain.gate.pending())
    if pending:
        attention.append(f"{pending} approval{'s' if pending != 1 else ''} waiting for you")
    try:
        health = await brain.health()
        attention += [w["text"].split(". ")[0][:120] for w in health["warnings"] if w["level"] == "warn"]
    except Exception:
        health = None
    try:
        sysd = await brain.system.snapshot()
        if sysd.get("disk") and sysd["disk"]["pct"] >= 90:
            attention.append(f"disk is {sysd['disk']['pct']:.0f}% full ({sysd['disk']['free'] / 1e9:.0f} GB free)")
        bat = sysd.get("battery")
        if bat and bat["pct"] < 20 and not bat["on_ac"]:
            attention.append(f"battery is {bat['pct']}% and not charging")
    except Exception:
        pass
    extra: list[str] = []
    addons = getattr(brain, "addons", None)
    for part in (await addons.gather("brief", brain)) if addons else []:
        if isinstance(part, dict):
            if part.get("line"):
                extra.append(str(part["line"])[:300])
            attention += [str(x)[:160] for x in part.get("attention", [])][:5]
    if act["tool_failures"] or act["errors"]:
        attention.append(f"{act['tool_failures'] + act['errors']} failure{'s' if act['tool_failures'] + act['errors'] != 1 else ''} to look at")
    brief = {"since": since, "generated": now, "activity": act, "extra": extra, "attention": attention, "health_ok": health is not None}
    brief["text"] = compose(brief, getattr(brain.agent, "address", "sir"))
    return brief


def dumps(brief: dict[str, Any]) -> str:
    return json.dumps(brief, default=str)
