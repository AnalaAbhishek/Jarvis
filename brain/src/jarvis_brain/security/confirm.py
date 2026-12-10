"""Confirmation gates. Risky actions wait here for the user; silence or expiry means NO."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field

from .tiers import Tier

Verifier = Callable[[str], Awaitable[bool]]
#: Lets a caller (e.g. a phone task, where the owner needs time to see the notification) wait longer than the HUD default.
approval_timeout: ContextVar[float | None] = ContextVar("approval_timeout", default=None)


@dataclass
class Pending:
    id: str
    summary: str
    tier: Tier
    future: asyncio.Future[bool] = field(repr=False)


class ConfirmationGate:
    def __init__(self, strong_verifier: Verifier, timeout: float = 30.0) -> None:
        self._verify = strong_verifier
        self._timeout = timeout
        self._pending: dict[str, Pending] = {}
        self._listeners: list[Callable[[str, Pending | None], None]] = []

    def on_change(self, fn: Callable[[str, Pending | None], None]) -> None:
        """fn('request', pending) when one opens; fn('resolved:<id>', None) when one closes."""
        self._listeners.append(fn)

    def _emit(self, kind: str, p: Pending | None) -> None:
        for fn in self._listeners:
            fn(kind, p)

    def pending(self) -> list[Pending]:
        return list(self._pending.values())

    async def request(self, summary: str, tier: Tier) -> bool:
        if tier not in (Tier.CONFIRM, Tier.STRONG):
            raise ValueError("only CONFIRM and STRONG tiers use the gate")
        pid = secrets.token_urlsafe(9)
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        p = Pending(pid, summary, tier, fut)
        self._pending[pid] = p
        self._emit("request", p)
        try:
            return await asyncio.wait_for(fut, approval_timeout.get() or self._timeout)
        except (TimeoutError, asyncio.CancelledError):
            return False
        finally:
            self._pending.pop(pid, None)
            self._emit(f"resolved:{pid}", None)

    async def resolve(self, pid: str, approve: bool) -> bool:
        """The user's answer from the HUD. Single use: an id can never be approved twice."""
        p = self._pending.pop(pid, None)
        if p is None or p.future.done():
            return False
        ok = bool(approve)
        if ok and p.tier is Tier.STRONG:
            # A click, a gesture or a spoken "yes" is not enough: the owner must authenticate.
            ok = await self._verify(p.summary)
        if not p.future.done():
            p.future.set_result(ok)
        return ok

    def deny_all(self) -> None:
        for p in list(self._pending.values()):
            if not p.future.done():
                p.future.set_result(False)
        self._pending.clear()
