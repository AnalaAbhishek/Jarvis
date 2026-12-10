from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import IntEnum
from typing import Any


class Tier(IntEnum):
    """How much friction an action gets. Higher = more friction."""

    FREE = 0  # runs immediately (reading, searching, opening apps, volume)
    CONFIRM = 1  # needs an explicit confirmation on the HUD (click / held gesture / "confirm")
    STRONG = 2  # needs Touch ID (or the Mac password); gestures and voice are never enough
    NEVER = 3  # refused outright; the user must do it themselves


@dataclass(frozen=True)
class ToolSpec:
    name: str
    tier: Tier
    description: str
    #: Human-readable summary of what a specific call will do, shown in the confirmation prompt.
    summarize: Callable[[dict[str, Any]], str] | None = None
    #: Optional per-call tier, e.g. shell commands escalate by content. Overrides `tier` when set.
    classify: Callable[[dict[str, Any]], Tier] | None = None
    #: JSON Schema for the arguments (given to the LLM) and the implementation. Both optional for pure-policy tools.
    params: dict[str, Any] | None = None
    fn: Callable[..., Awaitable[Any]] | None = None
    #: Optional fix-up of the model's arguments before authorization (so the approval shows what will really happen).
    prepare: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    #: Optional async check that runs BEFORE anyone is asked to approve: raise to refuse a call that could not succeed
    #: (a number that isn't the contact's, a malformed number), so the owner never approves something that is bound to fail.
    precheck: Callable[[dict[str, Any]], Awaitable[None]] | None = None

    def tier_for(self, args: dict[str, Any]) -> Tier:
        return self.classify(args) if self.classify else self.tier

    def describe(self, args: dict[str, Any]) -> str:
        if self.summarize:
            return self.summarize(args)
        return f"{self.name} {args}" if args else self.name


class Registry:
    """All tools FRIDAY can run. A tool that is not registered cannot run."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"duplicate tool: {spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[ToolSpec]:
        return [self._tools[n] for n in self.names()]
