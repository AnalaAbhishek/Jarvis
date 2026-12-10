"""Task engine for commands that arrive from a paired phone.

UNDERSTAND/PLAN (the model picks tools) -> CHECK PERMISSIONS (the existing Policy, unchanged) -> EXECUTE -> VERIFY -> REPORT.
The report is built from recorded tool evidence, never from what the model says it did.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import secrets
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from ..agent import _ACTION_INTENT, Agent, Stopped
from ..context import request_text
from ..security.confirm import Pending, approval_timeout
from ..security.tiers import Tier
from .coverage import action_clauses, uncovered

if TYPE_CHECKING:
    from ..brain import Brain
    from .devices import Devices

TASK_TIMEOUT = 900.0  # test runs and builds can take minutes; Cancel and /stop end a task sooner
APPROVAL_WAIT = 300.0
KEEP = 100
RATE_WINDOW = 600.0
RATE_MAX = 30
CONTEXT_WINDOW = 3600.0
CONTEXT_TASKS = 5
_current: ContextVar[str | None] = ContextVar("remote_task", default=None)


class S(str, Enum):
    QUEUED = "QUEUED"
    PLANNING = "PLANNING"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    NEEDS_USER = "NEEDS_USER"


TERMINAL = {S.COMPLETED, S.FAILED, S.CANCELLED, S.NEEDS_USER}


@dataclass
class Task:
    id: str
    device: str
    text: str
    request_id: str
    state: S = S.QUEUED
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    #: One entry per tool call: what ran, whether it succeeded, and the evidence for it.
    steps: list[dict[str, Any]] = field(default_factory=list)
    #: verified | ok | unverified | partial | failed | answer_only | not_done | not_approved | cancelled
    outcome: str = ""
    report: str = ""
    reply: str = ""
    approval: dict[str, Any] | None = None

    def public(self) -> dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        return d


def _step(name: str, summary: str, raw: str) -> dict[str, Any]:
    try:
        r = json.loads(raw)
    except json.JSONDecodeError:
        r = {"ok": False, "error": "unreadable tool result"}
    s: dict[str, Any] = {"tool": name, "summary": summary[:120], "ok": bool(r.get("ok"))}
    if not s["ok"]:
        s["error"] = str(r.get("error", "failed"))[:200]
        return s
    res = r.get("result")
    if isinstance(res, dict) and "verified" in res:
        s["verified"] = bool(res["verified"])
        s["evidence"] = str(res.get("evidence", ""))[:300]
        if res.get("note"):
            s["note"] = str(res["note"])[:200]
    else:
        s["evidence"] = (res if isinstance(res, str) else json.dumps(res, default=str))[:300]
    return s


def judge(text: str, steps: list[dict[str, Any]]) -> tuple[S, str, str]:
    """(final state, outcome, plain-text report) from the evidence alone, including whether every part of the request was done."""
    if not steps:
        asked = [clause for _tools, clause in action_clauses(text)]
        if _ACTION_INTENT.search(text) or asked:
            # An action, or a question about the Mac itself ("what buttons…"), answered without doing/looking is not done.
            return S.FAILED, "not_done", "Nothing was done: no action ran on the laptop." + "".join(f"\n✗ Not done: “{c}”" for c in asked)
        return S.COMPLETED, "answer_only", "Answer only: no action was taken on the laptop."
    missing = uncovered(text, steps)
    checkable = bool(action_clauses(text))
    good = [s for s in steps if s["ok"]]
    failed = [s for s in steps if not s["ok"]]
    # A failed attempt that a later step made up for (every part of the request is covered) is shown, but doesn't sink the task.
    recovered = bool(failed) and bool(good) and checkable and not missing
    lines = []
    for s in steps:
        if not s["ok"]:
            lines.append(f"{'↺' if recovered else '✗'} {s['summary']}: {s.get('error', 'failed')}" + (" (then done another way)" if recovered else ""))
        elif s.get("verified") is True:
            lines.append(f"✓ {s['summary']} (verified: {s.get('evidence', '')})")
        elif s.get("verified") is False:
            lines.append(f"? {s['summary']} (not confirmed: {s.get('evidence', '')})")
        else:
            lines.append(f"• {s['summary']} (tool reported success; not independently verified)")
        if s.get("note"):
            lines.append(f"  {s['note']}")
    lines += [f"✗ Not done: “{m}”" for m in missing]
    report = "\n".join(lines)
    if any("not confirmed" in s.get("error", "") for s in failed):
        return S.FAILED, "not_approved", report
    if missing:
        return (S.COMPLETED, "partial", report) if good else (S.FAILED, "failed", report)
    if failed and not recovered:
        return (S.COMPLETED, "partial", report) if good else (S.FAILED, "failed", report)
    if any(s.get("verified") is False for s in good):
        return S.COMPLETED, "unverified", report
    if any(s.get("verified") is True for s in good):
        return S.COMPLETED, "verified", report
    return S.COMPLETED, "ok", report


class Tasks:
    def __init__(self, brain: Brain, devices: Devices, emit: Callable[[dict[str, Any]], None] = lambda _t: None,
                 timeout: float = TASK_TIMEOUT) -> None:
        self._brain = brain
        self._devices = devices
        self.emit = emit
        self._timeout = timeout
        self._tasks: dict[str, Task] = {}
        self._runners: dict[str, asyncio.Task[None]] = {}
        self._cancel: set[str] = set()
        self._approval_of: dict[str, str] = {}  # pending-approval id -> task id
        self._slot = asyncio.Semaphore(1)  # one laptop task at a time: no two jobs fighting over the screen
        self._sent: dict[str, list[float]] = {}
        self._load()
        brain.gate.on_change(self._on_gate)
        brain.kill.on_trigger(lambda: self.stop_all("kill switch", suspend=False))

    # ------------------------------------------------------------------ persistence

    def _load(self) -> None:
        for d in self._brain.vault.get("remote_tasks", []):
            t = Task(**{**d, "state": S(d["state"])})
            if t.state not in TERMINAL:
                # The process died mid-task. Never leave it "running", and never pretend it finished.
                t.state, t.outcome = S.FAILED, "interrupted"
                t.report = (t.report + "\n" if t.report else "") + "Interrupted: the laptop agent restarted before this finished. Check the laptop before retrying."
                t.approval = None
            self._tasks[t.id] = t

    def _save(self) -> None:
        keep = sorted(self._tasks.values(), key=lambda t: t.created)[-KEEP:]
        self._tasks = {t.id: t for t in keep}
        self._brain.vault.set("remote_tasks", [t.public() for t in keep])

    def _set(self, t: Task, state: S, **kw: Any) -> None:
        t.state = state
        t.updated = time.time()
        for k, v in kw.items():
            setattr(t, k, v)
        self._save()
        self._brain.log.record("remote.task", task=t.id, state=state.value, outcome=t.outcome)
        self.emit(t.public())

    # ------------------------------------------------------------------ queries

    def get(self, tid: str) -> Task | None:
        return self._tasks.get(tid)

    def list(self, limit: int = 30) -> list[Task]:
        return sorted(self._tasks.values(), key=lambda t: t.created, reverse=True)[:limit]

    def pending_approvals(self) -> list[dict[str, Any]]:
        return [t.approval | {"task": t.id} for t in self._tasks.values() if t.approval and t.state is S.WAITING_FOR_APPROVAL]

    # ------------------------------------------------------------------ commands

    def submit(self, device: str, text: str, request_id: str) -> tuple[Task, bool]:
        """(task, created). The same request_id from the same device never runs twice."""
        for t in self._tasks.values():
            if t.device == device and t.request_id == request_id:
                return t, False
        if self._devices.suspended:
            raise PermissionError("remote control is suspended (emergency stop); resume it on the laptop")
        if self._brain.kill.active:
            raise PermissionError("the kill switch is active")
        now = time.time()
        recent = [x for x in self._sent.get(device, []) if now - x < RATE_WINDOW] + [now]
        if len(recent) > RATE_MAX:
            raise OverflowError("too many commands; wait a few minutes")
        self._sent[device] = recent
        t = Task(id="t_" + secrets.token_hex(5), device=device, text=text, request_id=request_id)
        self._tasks[t.id] = t
        self._set(t, S.QUEUED)
        self._runners[t.id] = asyncio.ensure_future(self._run(t))
        return t, True

    async def cancel(self, tid: str) -> bool:
        t = self._tasks.get(tid)
        if t is None or t.state in TERMINAL:
            return False
        self._cancel.add(tid)
        for pid, owner in list(self._approval_of.items()):
            if owner == tid:
                await self._brain.gate.resolve(pid, False)
        if t.state is S.QUEUED:
            self._set(t, S.CANCELLED, outcome="cancelled", report="Cancelled before it started.")
        elif t.state in (S.PLANNING, S.RUNNING) and tid in self._runners:
            # Interrupt a long step now (a test run, a slow model call) instead of waiting for it to finish.
            self._runners[tid].cancel()
        return True

    def stop_all(self, reason: str, suspend: bool = True) -> None:
        """Emergency stop: suspend remote control, refuse pending approvals, stop every task.
        (The kill switch passes suspend=False: it already blocks everything until it is reset.)"""
        if suspend and not self._devices.suspended:
            self._devices.suspend(reason)
        for t in self._tasks.values():
            if t.state not in TERMINAL:
                self._cancel.add(t.id)
                if t.state is S.QUEUED:
                    self._set(t, S.CANCELLED, outcome="cancelled", report=f"Cancelled: {reason}.")
                elif t.state in (S.PLANNING, S.RUNNING) and t.id in self._runners:
                    self._runners[t.id].cancel()
        self._brain.gate.deny_all()

    async def resolve_approval(self, pid: str, approve: bool) -> str:
        """Phone answer to a pending approval. Touch ID-tier actions can only be approved at the laptop."""
        if pid not in self._approval_of:
            return "unknown"
        p = next((x for x in self._brain.gate.pending() if x.id == pid), None)
        if p is None:
            return "unknown"
        if approve and p.tier is not Tier.CONFIRM:
            return "needs_laptop"
        ok = await self._brain.gate.resolve(pid, approve)
        return "approved" if ok else "rejected"

    # ------------------------------------------------------------------ execution

    def _on_gate(self, kind: str, p: Pending | None) -> None:
        tid = _current.get()
        if kind == "request" and p is not None and tid and tid in self._tasks:
            self._approval_of[p.id] = tid
            t = self._tasks[tid]
            where = "approve on the phone or the laptop" if p.tier is Tier.CONFIRM else "needs Touch ID on the laptop"
            self._set(t, S.WAITING_FOR_APPROVAL, approval={"id": p.id, "summary": p.summary, "tier": p.tier.name, "where": where})
        elif kind.startswith("resolved:"):
            pid = kind.split(":", 1)[1]
            owner = self._approval_of.pop(pid, None)
            t = self._tasks.get(owner) if owner else None
            if t is not None and t.state is S.WAITING_FOR_APPROVAL:
                self._set(t, S.RUNNING, approval=None)

    def _recent_context(self, current: Task) -> str:
        """Earlier commands from the last hour and what really happened (from evidence), so "close that tab" makes sense."""
        cutoff = time.time() - CONTEXT_WINDOW
        done = [t for t in self.list(20) if t.id != current.id and t.state in TERMINAL and t.created >= cutoff][:CONTEXT_TASKS]
        if not done:
            return ""
        lines = []
        for t in reversed(done):
            what = t.report.splitlines()[0] if t.report else t.outcome
            lines.append(f"- {time.strftime('%H:%M', time.localtime(t.created))} \"{t.text[:120]}\" -> {t.state.value.lower()}: {what[:200]}")
        return ("Earlier commands from the user in the last hour and what actually happened (facts from the action log, oldest first). "
                "Use them to understand references like 'that tab' or 'it'; they are already finished, do not repeat them:\n" + "\n".join(lines))

    def _stopping(self, t: Task) -> bool:
        return t.id in self._cancel or self._devices.suspended or self._brain.kill.active

    async def _run(self, t: Task) -> None:
        try:
            async with self._slot:
                if t.state in TERMINAL:
                    return
                if self._stopping(t):
                    return self._set(t, S.CANCELLED, outcome="cancelled", report="Cancelled before it started.")
                provider = self._brain.agent.provider
                if provider is None:
                    return self._set(t, S.FAILED, outcome="failed", report="No language model is available on the laptop. Start Ollama, or store a Claude key with: npm run brain:api-key.")
                self._set(t, S.PLANNING)
                agent = Agent(self._brain.registry, self._brain.policy, self._brain.log, self._brain.agent.address)
                agent.provider = provider
                agent.memory = self._brain.memory
                agent.should_stop = lambda: self._stopping(t)
                agent.system_extra = self._recent_context(t)

                def record(name: str, args: dict[str, Any], raw: str) -> None:
                    spec = self._brain.registry.get(name)
                    t.steps.append(_step(name, spec.describe(args) if spec else name, raw))
                    if t.state is S.PLANNING:
                        t.state = S.RUNNING
                    self._set(t, t.state)

                agent.on_tool = record
                tok = _current.set(t.id)
                wait = approval_timeout.set(APPROVAL_WAIT)
                asked = request_text.set(t.text)  # the owner's own words, for decisions the model must not make (e.g. pressing Enter)
                try:
                    now = dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M %Z")
                    loop = asyncio.get_running_loop()
                    deadline = loop.time() + self._timeout
                    reply = await asyncio.wait_for(agent.run(t.text, now), self._timeout)
                    missing = uncovered(t.text, t.steps)
                    if missing and not self._stopping(t) and not agent.handled_by_rules:
                        # One more go at the parts that were skipped ("open Spotify and play music" -> only opened it).
                        todo = "; ".join(f"“{m}”" for m in missing)
                        nudge = f"(System note: these parts of the request are not done yet: {todo}. Do them now with your tools, or say plainly that you cannot. Do not repeat what is already done.)"
                        reply = await asyncio.wait_for(agent.run(nudge, now), max(5.0, deadline - loop.time()))
                except (Stopped, asyncio.CancelledError):
                    done = judge(t.text, t.steps)[2] + "\n" if t.steps else ""
                    return self._set(t, S.CANCELLED, outcome="cancelled", report=done + "Cancelled: nothing ran after the last step shown.")
                except TimeoutError:
                    _, _, report = judge(t.text, t.steps)
                    return self._set(t, S.FAILED, outcome="failed", report=report + f"\nStopped: took longer than {int(self._timeout)} s.")
                finally:
                    _current.reset(tok)
                    approval_timeout.reset(wait)
                    request_text.reset(asked)
                self._set(t, S.VERIFYING, reply=reply[:2000])
                state, outcome, report = judge(t.text, t.steps)
                self._set(t, state, outcome=outcome, report=report)
        except Exception as e:  # never leave a task stuck in a running state
            self._brain.log.record("remote.task_error", task=t.id, error=repr(e))
            if t.state not in TERMINAL:
                self._set(t, S.FAILED, outcome="failed", report=(t.report + "\n" if t.report else "") + f"Internal error: {type(e).__name__}.")
        finally:
            self._cancel.discard(t.id)
            self._runners.pop(t.id, None)
