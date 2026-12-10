"""Autopilot tools: ask for the briefing, see what autopilot is doing, and (only with approval) change what it may do."""

from __future__ import annotations

from typing import Any

from ..autopilot import make_brief
from ..security.tiers import Registry, Tier, ToolSpec


def register_autopilot(reg: Registry, brain: Any) -> None:
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731

    async def brief_me() -> dict[str, Any]:
        b = await make_brief(brain, mark_read=True)
        return {"brief": b["text"], "needs_attention": b["attention"]}

    async def status() -> dict[str, Any]:
        ap = brain.autopilot
        return {"autopilot_on": ap.master, "orders": [{"id": o["id"], "title": o["title"], "enabled": o["enabled"], "schedule": o["schedule"], "runs_today": o["runs_today"], "cap": o["cap"]} for o in ap.orders()],
                "recent": [{"order": e["order"], "ok": e["ok"], "summary": e["summary"], "manual": e.get("manual", False)} for e in ap.journal(5)], "unread_brief": ap.unread_brief}

    async def set_autopilot(enabled: bool, order: str = "") -> dict[str, Any]:
        ap = brain.autopilot
        if order:
            ap.set_order(order, {"enabled": bool(enabled)})
            return {"order": order, "enabled": bool(enabled)}
        ap.set_master(bool(enabled))
        return {"autopilot_on": ap.master}

    reg.register(ToolSpec("brief_me", Tier.FREE, "Give the user their briefing: what FRIDAY did since the last brief and what needs their attention. Use when the user asks to be briefed or asks what happened.",
                          lambda a: "Prepare your brief", None, obj({}), brief_me))
    reg.register(ToolSpec("autopilot_status", Tier.FREE, "Show whether autopilot (FRIDAY working on a schedule while the user is away) is on, which standing orders exist, and what ran recently.",
                          lambda a: "Check autopilot", None, obj({}), status))
    reg.register(ToolSpec("autopilot_set", Tier.CONFIRM, "Turn autopilot on or off, or enable or disable one standing order (by id, e.g. morning_brief or system_watch). This changes what FRIDAY may do without asking.",
                          lambda a: ("Turn autopilot " if not a.get("order") else f"{'Enable' if a.get('enabled') else 'Disable'} standing order {a.get('order')}: ") + ("" if a.get("order") else ("ON" if a.get("enabled") else "OFF")), None,
                          obj({"enabled": {"type": "boolean"}, "order": {"type": "string", "description": "order id, or empty for the master switch"}}, ["enabled"]), set_autopilot))
