"""Nudges: FRIDAY speaks up on its own, briefly, when something needs you while you are at the computer.

Off until the owner turns it on ("Speak up on its own" in Settings). It never interrupts: it stays quiet while the screen is locked,
while you are away (no keyboard or mouse for two minutes), during quiet hours, while FRIDAY is already talking or a conversation is open,
and while the kill switch is on. At most one nudge every 20 minutes and 12 a day, and each kind has its own cooldown.

Every line is built from counted facts (battery level, minutes at the keyboard, disk use); nothing is made up by a model.
Private add-ons may add their own nudges with a `nudges(brain)` hook returning [{"id", "text", "cooldown_min"}, ...].
"""

from __future__ import annotations

import asyncio
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

GAP_S = 20 * 60  # never two nudges closer than this
DAILY_CAP = 12
PRESENT_IDLE_S = 120  # no input for this long: you are not at the computer, so FRIDAY doesn't talk to an empty room
BREAK_IDLE_S = 300  # no input for this long counts as a break
BREAK_AFTER_S = 90 * 60  # at the keyboard this long without a break: suggest one
PRESENCE_FRESH_S = 90  # the screen app reports every 30 s; older than this, FRIDAY assumes nobody is there
DEFAULT_QUIET = ("23:00", "07:00")


@dataclass
class Nudge:
    kind: str
    text: str
    cooldown_s: float


def _hhmm(s: str) -> int:
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", s)
    if not m:
        raise ValueError("time must look like 23:00")
    return int(m[1]) * 60 + int(m[2])


def in_quiet(now: datetime, start: str, end: str) -> bool:
    """True inside the quiet window, which may wrap past midnight (23:00 to 07:00)."""
    a, b, t = _hhmm(start), _hhmm(end), now.hour * 60 + now.minute
    if a == b:
        return False
    return a <= t < b if a < b else (t >= a or t < b)


def _pick(*lines: str) -> str:
    return random.choice(lines)


class Nudger:
    def __init__(self, vault: Any, log: Any, clock: Callable[[], float] = time.time) -> None:
        self._vault, self._log, self._clock = vault, log, clock
        self.presence: dict[str, Any] = {"idle_s": None, "locked": True, "ts": 0.0}
        self.active_since: float | None = None
        self.last_any = 0.0
        self.last_kind: dict[str, float] = {}
        self._day: date | None = None
        self._count = 0
        self._battery_warned: int | None = None  # 20 or 10 once warned on this discharge; cleared on the charger

    # ------------------------------------------------------------------ settings

    @property
    def enabled(self) -> bool:
        return bool(self._vault.get("nudges_on", False))

    def set_enabled(self, on: bool) -> None:
        self._vault.set("nudges_on", bool(on))

    @property
    def quiet(self) -> tuple[str, str]:
        q = self._vault.get("nudges_quiet")
        if isinstance(q, (list, tuple)) and len(q) == 2:
            try:
                _hhmm(str(q[0])), _hhmm(str(q[1]))
                return str(q[0]), str(q[1])
            except ValueError:
                pass
        return DEFAULT_QUIET

    def set_quiet(self, start: str, end: str) -> None:
        _hhmm(start), _hhmm(end)  # raises on a bad time; nothing is saved
        self._vault.set("nudges_quiet", [start, end])

    def status(self) -> dict[str, Any]:
        return {"on": self.enabled, "quiet": list(self.quiet), "today": self._count if self._day == date.fromtimestamp(self._clock()) else 0, "cap": DAILY_CAP}

    # ------------------------------------------------------------------ presence

    def update_presence(self, idle_s: float, locked: bool) -> None:
        now = self._clock()
        idle_s = max(0.0, float(idle_s))
        self.presence = {"idle_s": idle_s, "locked": bool(locked), "ts": now}
        if locked or idle_s >= BREAK_IDLE_S:
            self.active_since = None  # a break (or a locked screen) resets the "you've been at it" clock
        elif self.active_since is None:
            self.active_since = now - idle_s

    def present(self) -> bool:
        p = self.presence
        return (self._clock() - p["ts"] <= PRESENCE_FRESH_S and not p["locked"] and p["idle_s"] is not None and p["idle_s"] < PRESENT_IDLE_S)

    # ------------------------------------------------------------------ what could be said

    def candidates(self, snap: dict[str, Any] | None, extra: list[dict[str, Any]], brief_unread_since: float | None) -> list[Nudge]:
        """Everything worth saying right now, most urgent first. Pure: reads the facts it is given, changes nothing."""
        now, out = self._clock(), []
        bat = (snap or {}).get("battery") or None
        if isinstance(bat, dict) and bat.get("pct") is not None:
            pct, on_ac = int(bat["pct"]), bool(bat.get("on_ac"))
            if on_ac:
                pass
            elif pct <= 10 and self._battery_warned != 10:
                out.append(Nudge("battery:10", _pick(f"Battery's at {pct}% and not charging. Plug in soon or I'm gone.", f"{pct}% battery left. Charger, now-ish."), 0))
            elif pct <= 20 and self._battery_warned is None:
                out.append(Nudge("battery:20", _pick(f"Heads up, battery's at {pct}% and not charging.", f"Battery's down to {pct}%. Might want the charger."), 0))
        disk = (snap or {}).get("disk") or None
        if isinstance(disk, dict) and disk.get("pct") is not None and float(disk["pct"]) >= 95:
            out.append(Nudge("disk", f"Your disk is {float(disk['pct']):.0f}% full. Worth clearing some space before things start failing.", 24 * 3600))
        if self.active_since is not None and now - self.active_since >= BREAK_AFTER_S:
            mins = int((now - self.active_since) // 60)
            span = f"{mins // 60} hour{'s' if mins >= 120 else ''}" + (f" {mins % 60} minutes" if mins % 60 >= 10 else "") if mins >= 60 else f"{mins} minutes"
            out.append(Nudge("break", _pick(f"You've been at it for {span} straight. Stand up, water, two minutes.", f"{span} without a break. Stretch for a minute, I'll be here."), BREAK_AFTER_S))
        if brief_unread_since:
            out.append(Nudge(f"brief:{int(brief_unread_since)}", "Your brief is ready whenever you want it. Just ask.", 0))
        for e in extra:
            try:
                eid, text = str(e["id"])[:60], " ".join(str(e["text"]).split())[:220]
                mins = float(e.get("cooldown_min", 240))
            except (KeyError, TypeError, ValueError):
                continue
            if eid and text:
                out.append(Nudge(f"addon:{eid}", text, max(10.0, mins) * 60))
        return out

    def _ready(self, n: Nudge) -> bool:
        last = self.last_kind.get(n.kind)
        if n.cooldown_s <= 0:
            return last is None  # one-off kinds (a battery level, one brief) are said once
        return last is None or self._clock() - last >= n.cooldown_s

    # ------------------------------------------------------------------ the loop

    def allowed(self, *, busy: bool, blocked: bool) -> str | None:
        """None if FRIDAY may speak up now, otherwise why not."""
        now = self._clock()
        if not self.enabled:
            return "off"
        if blocked:
            return "kill switch or locked"
        if busy:
            return "already talking"
        if not self.present():
            return "you're away"
        if in_quiet(datetime.fromtimestamp(now), *self.quiet):
            return "quiet hours"
        if now - self.last_any < GAP_S:
            return "spoke recently"
        if self._day == date.fromtimestamp(now) and self._count >= DAILY_CAP:
            return "daily limit"
        return None

    async def tick(self, brain: Any, *, busy: bool) -> Nudge | None:
        """Pick at most one nudge to say now, and record it. The caller speaks it."""
        self._note_charger(brain)
        if self.allowed(busy=busy, blocked=bool(brain.kill.active or (brain.lock_required and not brain.unlocked))) is not None:
            return None

        async def guarded(coro: Awaitable[Any]) -> Any:
            try:
                return await asyncio.wait_for(coro, 5.0)
            except Exception:  # noqa: BLE001
                return None

        snap = await guarded(brain.system.snapshot())
        self._note_charger(brain, snap)
        extra: list[dict[str, Any]] = []
        addons = getattr(brain, "addons", None)
        for res in (await addons.gather("nudges", brain)) if addons else []:
            if isinstance(res, list):
                extra += [x for x in res if isinstance(x, dict)][:5]
        since = float(brain.vault.get("last_brief_ts") or 0) if brain.autopilot.unread_brief else None
        for n in self.candidates(snap, extra, since):
            if self._ready(n):
                self._record(n)
                return n
        return None

    def _note_charger(self, brain: Any, snap: dict[str, Any] | None = None) -> None:
        bat = (snap or {}).get("battery") if snap else None
        if isinstance(bat, dict) and bat.get("on_ac"):
            self._battery_warned = None
            for k in ("battery:10", "battery:20"):
                self.last_kind.pop(k, None)  # the next discharge may warn again

    def _record(self, n: Nudge) -> None:
        now = self._clock()
        today = date.fromtimestamp(now)
        if self._day != today:
            self._day, self._count = today, 0
        self._count += 1
        self.last_any = now
        self.last_kind[n.kind] = now
        if n.kind.startswith("battery:"):
            self._battery_warned = int(n.kind.split(":")[1])
        self._log.record("nudge", kind=n.kind.split(":")[0])  # only the kind: never the text
