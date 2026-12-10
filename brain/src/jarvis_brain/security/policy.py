"""The single choke point. Every tool call is authorized here before it can run."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .actionlog import ActionLog
from .confirm import ConfirmationGate
from .killswitch import KillSwitch
from .tiers import Registry, Tier


@dataclass(frozen=True)
class Decision:
    allowed: bool
    tier: Tier
    reason: str


class Policy:
    def __init__(self, registry: Registry, gate: ConfirmationGate, log: ActionLog, kill: KillSwitch) -> None:
        self._registry = registry
        self._gate = gate
        self._log = log
        self._kill = kill

    async def authorize(self, name: str, args: dict[str, Any], source: str = "brain") -> Decision:
        spec = self._registry.get(name)
        if self._kill.active:
            return self._done(name, args, source, Decision(False, Tier.NEVER, "kill switch is active"))
        if spec is None:
            return self._done(name, args, source, Decision(False, Tier.NEVER, "unknown tool"))
        tier = spec.tier_for(args)
        if tier is Tier.NEVER:
            return self._done(name, args, source, Decision(False, tier, "this action is never performed automatically; do it yourself"))
        if tier is Tier.FREE:
            return self._done(name, args, source, Decision(True, tier, "free"))
        approved = await self._gate.request(spec.describe(args), tier)
        if self._kill.active:
            approved = False
        return self._done(
            name, args, source, Decision(approved, tier, "confirmed by user" if approved else "not confirmed (denied, expired or failed authentication)")
        )

    def _done(self, name: str, args: dict[str, Any], source: str, d: Decision) -> Decision:
        self._log.record("tool.authorize", tool=name, args=args, source=source, tier=d.tier.name, allowed=d.allowed, reason=d.reason)
        return d
