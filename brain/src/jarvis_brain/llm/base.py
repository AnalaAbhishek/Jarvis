from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class Turn:
    """One model response: text and/or tool calls."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class ToolDef:
    name: str
    description: str
    params: dict[str, Any]


def clean_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Make a slice of conversation valid for every provider: it must start with a user message, every tool result must follow
    the assistant turn that made the call, and every call must be answered. Trimming history to the last N messages can cut a
    tool exchange in half; Gemini then refuses the whole request ("function response turn must come immediately after a
    function call turn"), and Claude refuses an unmatched tool_result the same way."""
    start = next((i for i, m in enumerate(messages) if m["role"] == "user"), len(messages))
    msgs = messages[start:]
    out: list[dict[str, Any]] = []
    for i, m in enumerate(msgs):
        if m["role"] == "tool":
            j = len(out) - 1
            while j >= 0 and out[j]["role"] == "tool":
                j -= 1
            if j >= 0 and any(c.id == m["id"] for c in out[j].get("tool_calls") or []):
                out.append(m)
            continue  # a result whose call is not there: drop it
        if m["role"] == "assistant" and m.get("tool_calls"):
            answered: set[str] = set()
            k = i + 1
            while k < len(msgs) and msgs[k]["role"] == "tool":
                answered.add(msgs[k]["id"])
                k += 1
            kept = [c for c in m["tool_calls"] if c.id in answered]
            if kept:
                out.append({**m, "tool_calls": kept})
            elif m.get("content"):
                out.append({"role": "assistant", "content": m["content"]})
            continue
        out.append(m)
    return out


class Provider(Protocol):
    name: str
    #: True when prompts leave this machine; the agent redacts secrets before calling such a provider.
    cloud: bool

    async def chat(self, system: str, messages: list[dict[str, Any]], tools: list[ToolDef]) -> Turn: ...
