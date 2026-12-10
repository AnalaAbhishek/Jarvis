"""Autopilot: standing orders that FRIDAY carries out on a schedule while you are away, a journal of every run, and the briefing.

Delegated authority, not unlimited access. The master switch is OFF until the user turns it on, each order is separately enabled, every order
has a daily cap, a run is skipped while the kill switch is active, and every run is written to a journal and to the tamper-evident action log.
The routines that exist today only READ (your files, the system, the action log) and REPORT. Anything that would send, pay, change production
or delete is not an autopilot routine: it stays behind the approval tiers.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .brief import build_brief
from .security.actionlog import ActionLog
from .security.vault import Vault

RUN_TIMEOUT = 120.0
ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]

DEFAULT_ORDERS: list[dict[str, Any]] = [
    {"id": "morning_brief", "title": "Morning brief", "kind": "morning_brief", "enabled": False, "schedule": {"type": "daily", "at": "08:00", "days": ALL_DAYS}, "cap": 1,
     "description": "Writes your brief (what FRIDAY did, what needs you), keeps it ready to read or hear, and sends it to Telegram if alerts are on. Read-only."},
    {"id": "system_watch", "title": "System watch", "kind": "system_watch", "enabled": False, "schedule": {"type": "interval", "every_min": 60}, "cap": 24,
     "description": "Checks the disk, battery and FRIDAY's own health and tells you only when a new problem appears. Read-only."},
]

#: Returns True only if the message was really sent (False: alerts are off or nowhere to send); raises if sending failed.
Notify = Callable[[str, str], Awaitable[bool]]


def _hhmm(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", s)
    if not m:
        raise ValueError("time must look like 08:00")
    return int(m[1]), int(m[2])


class Autopilot:
    def __init__(self, vault: Vault, journal: Path, log: ActionLog, *, brief_path: Path | None = None, blocked: Callable[[], bool] = lambda: False, notify: Notify | None = None, clock: Callable[[], float] = time.time) -> None:
        self._vault, self._journal, self._log, self._blocked, self._clock = vault, journal, log, blocked, clock
        self.brief_path = brief_path or journal.with_name("brief-latest.json")
        self._notify = notify
        self.runners: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {}
        #: Standing orders added by private add-ons; off until the owner turns them on, like the built-in ones.
        self.extra_orders: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ settings

    @property
    def master(self) -> bool:
        return bool(self._vault.get("autopilot_on", False))

    def set_master(self, on: bool) -> None:
        self._vault.set("autopilot_on", bool(on))
        self._log.record("autopilot.master", on=bool(on))

    def orders(self) -> list[dict[str, Any]]:
        over: dict[str, Any] = self._vault.get("autopilot_orders", {}) or {}
        out = []
        for d in DEFAULT_ORDERS + self.extra_orders:
            o = json.loads(json.dumps(d))
            patch = over.get(d["id"], {})
            for k in ("enabled", "cap"):
                if k in patch:
                    o[k] = patch[k]
            if "schedule" in patch:
                o["schedule"] = {**o["schedule"], **patch["schedule"]}
            o["last_run"] = self.last_run(o["id"])
            o["runs_today"] = self.runs_today(o["id"])
            out.append(o)
        return out

    def order(self, oid: str) -> dict[str, Any]:
        for o in self.orders():
            if o["id"] == oid:
                return o
        raise ValueError("unknown order")

    def set_order(self, oid: str, patch: dict[str, Any]) -> dict[str, Any]:
        o = self.order(oid)
        clean: dict[str, Any] = {}
        sched = dict(o["schedule"])
        for k, v in patch.items():
            if k == "enabled":
                if not isinstance(v, bool):
                    raise ValueError("enabled must be true or false")
                clean["enabled"] = v
            elif k == "cap":
                if not (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 48):
                    raise ValueError("daily cap must be a whole number from 1 to 48")
                clean["cap"] = v
            elif k == "at":
                if sched["type"] != "daily":
                    raise ValueError("this order runs on an interval, not at a time")
                _hhmm(str(v))
                sched["at"] = str(v)
            elif k == "every_min":
                if sched["type"] != "interval":
                    raise ValueError("this order runs at a time of day, not on an interval")
                if not (isinstance(v, int) and not isinstance(v, bool) and 15 <= v <= 1440):
                    raise ValueError("interval must be 15 to 1440 minutes")
                sched["every_min"] = v
            elif k == "days":
                if sched["type"] != "daily":
                    raise ValueError("this order has no days")
                if not (isinstance(v, list) and v and all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6 for d in v)):
                    raise ValueError("days must be a list of weekdays 0 (Monday) to 6 (Sunday)")
                sched["days"] = sorted(set(v))
            else:
                raise ValueError(f"{k} cannot be changed")
        if not clean and sched == o["schedule"]:
            raise ValueError("nothing to change")
        over = dict(self._vault.get("autopilot_orders", {}) or {})
        cur = dict(over.get(oid, {}))
        cur.update(clean)
        cur["schedule"] = sched
        over[oid] = cur
        self._vault.set("autopilot_orders", over)
        self._log.record("autopilot.order", order=oid, changes=sorted(patch))
        return self.order(oid)

    # ------------------------------------------------------------------ journal

    def journal(self, n: int = 40) -> list[dict[str, Any]]:
        if not self._journal.exists():
            return []
        rows: list[dict[str, Any]] = []
        with self._journal.open(encoding="utf-8") as f:
            for line in f.readlines()[-max(n, 1) * 3 :]:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
        return rows[-n:][::-1]

    def _append(self, entry: dict[str, Any]) -> None:
        self._journal.parent.mkdir(parents=True, exist_ok=True)
        with self._journal.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True, default=str) + "\n")

    def last_run(self, oid: str) -> float | None:
        return next((e["ts"] for e in self.journal(200) if e["order"] == oid and not e.get("manual")), None)

    def runs_today(self, oid: str) -> int:
        today = datetime.fromtimestamp(self._clock()).date()
        return sum(1 for e in self.journal(200) if e["order"] == oid and not e.get("manual") and datetime.fromtimestamp(e["ts"]).date() == today)

    # ------------------------------------------------------------------ scheduling

    def is_due(self, o: dict[str, Any], now: float | None = None) -> bool:
        now = now or self._clock()
        if not o["enabled"] or o["runs_today"] >= o["cap"]:
            return False
        s, last, dt = o["schedule"], o["last_run"], datetime.fromtimestamp(now)
        if s["type"] == "interval":
            return last is None or now - last >= s["every_min"] * 60
        if dt.weekday() not in s["days"]:
            return False
        h, m = _hhmm(s["at"])
        at = dt.replace(hour=h, minute=m, second=0, microsecond=0).timestamp()
        return now >= at and (last is None or last < at)  # a run missed while the Mac was asleep happens as soon as FRIDAY is back

    async def tick(self) -> list[dict[str, Any]]:
        if not self.master or self._blocked():
            return []
        done = []
        for o in self.orders():
            if self.is_due(o):
                done.append(await self.run_order(o["id"]))
        return done

    async def run_order(self, oid: str, manual: bool = False) -> dict[str, Any]:
        o = self.order(oid)
        runner = self.runners.get(o["kind"])
        entry: dict[str, Any] = {"ts": self._clock(), "order": oid, "kind": o["kind"], "title": o["title"], "manual": manual, "ok": False, "summary": "", "notified": False}
        try:
            if runner is None:
                raise RuntimeError("no routine is registered for this order")
            res = await asyncio.wait_for(runner(o), RUN_TIMEOUT)
            entry.update(ok=bool(res.get("ok", True)), summary=str(res.get("summary", ""))[:300], findings=res.get("findings", [])[:10])
            if res.get("notify_text") and self._notify is not None:
                try:
                    entry["notified"] = bool(await self._notify(oid, str(res["notify_text"])))  # recorded as sent only if it was
                except Exception as e:  # a failed alert never fails the routine, but it is written down
                    entry["notify_error"] = str(e)[:120]
        except asyncio.TimeoutError:
            entry["summary"] = f"stopped: took longer than {RUN_TIMEOUT:.0f} s"
        except Exception as e:
            entry["summary"] = f"failed: {type(e).__name__}: {str(e)[:160]}"
        self._append(entry)
        self._log.record("autopilot.run", order=oid, ok=entry["ok"], manual=manual)
        return entry

    # ------------------------------------------------------------------ brief state

    @property
    def unread_brief(self) -> bool:
        return bool(self._vault.get("brief_unread", False))

    def latest_brief(self) -> dict[str, Any] | None:
        try:
            return json.loads(self.brief_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def mark_read(self) -> None:
        self._vault.set("brief_unread", False)

    def snapshot(self) -> dict[str, Any]:
        return {"master": self.master, "orders": self.orders(), "journal": self.journal(30), "brief": self.latest_brief(), "unread": self.unread_brief, "now": self._clock()}


def make_runners(brain: Any) -> dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]]:
    """The routines. Each only reads and reports; the text they hand back is composed from counted facts."""

    async def morning_brief(order: dict[str, Any]) -> dict[str, Any]:
        b = await make_brief(brain)
        return {"ok": True, "summary": f"Brief ready ({len(b['attention'])} item{'s' if len(b['attention']) != 1 else ''} need you)", "notify_text": b["text"]}

    async def system_watch(order: dict[str, Any]) -> dict[str, Any]:
        problems: list[str] = []
        sysd = await brain.system.snapshot()
        if sysd.get("disk") and sysd["disk"]["pct"] >= 90:
            problems.append(f"disk {sysd['disk']['pct']:.0f}% full")
        bat = sysd.get("battery")
        if bat and bat["pct"] < 20 and not bat["on_ac"]:
            problems.append(f"battery {bat['pct']}% and not charging")
        h = await brain.health()
        problems += [w["text"].split(". ")[0][:100] for w in h["warnings"] if w["level"] == "warn"]
        prev = set(brain.vault.get("sw_sig") or [])
        brain.vault.set("sw_sig", sorted(problems))
        new = [p for p in problems if p not in prev]
        if new:
            return {"ok": True, "summary": "New: " + "; ".join(new), "findings": problems, "notify_text": "System watch: " + "; ".join(new) + "."}
        return {"ok": True, "summary": "Nothing new" if problems else "All clear", "findings": problems}

    return {"morning_brief": morning_brief, "system_watch": system_watch}


async def make_brief(brain: Any, mark_read: bool = False) -> dict[str, Any]:
    """Build the brief since the last one, store it as the latest and unread (or read, when the user asked for it themselves)."""
    now = time.time()
    since = float(brain.vault.get("last_brief_ts") or now - 24 * 3600)
    b = await build_brief(brain, since, now)
    p = brain.autopilot.brief_path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(b, default=str), encoding="utf-8")
    brain.vault.set("last_brief_ts", now)
    brain.vault.set("brief_unread", not mark_read)
    return b
