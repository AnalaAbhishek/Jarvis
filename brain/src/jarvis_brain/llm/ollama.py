from __future__ import annotations

import json
import re
from typing import Any

import httpx

from .base import ToolCall, ToolDef, Turn

BASE = "http://127.0.0.1:11434"


class OllamaProvider:
    cloud = False

    def __init__(self, client: httpx.AsyncClient, model: str) -> None:
        self._client = client
        self.model = model
        self.name = f"ollama:{model}"

    @staticmethod
    async def discover(client: httpx.AsyncClient, preferred: tuple[str, ...] = ("qwen2.5:7b", "llama3.1", "qwen2.5", "llama3")) -> str | None:
        """Pick an installed chat model that is known to support tool calling, if Ollama is running."""
        try:
            r = await client.get(f"{BASE}/api/tags", timeout=1.5)
            names = [m["name"] for m in r.json().get("models", [])]
        except (httpx.HTTPError, ValueError, KeyError):
            return None
        for want in preferred:
            if want in names:
                return want
        for want in preferred:
            base = want.split(":")[0]
            for n in names:
                if n.split(":")[0] == base:
                    return n
        return None

    async def chat(self, system: str, messages: list[dict[str, Any]], tools: list[ToolDef]) -> Turn:
        msgs: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "tool":
                msgs.append({"role": "tool", "content": m["content"], "tool_name": m["name"]})
            elif m["role"] == "assistant" and m.get("tool_calls"):
                msgs.append(
                    {
                        "role": "assistant",
                        "content": m.get("content", ""),
                        "tool_calls": [{"function": {"name": c.name, "arguments": c.args}} for c in m["tool_calls"]],
                    }
                )
            else:
                msgs.append({"role": m["role"], "content": m["content"]})
        body: dict[str, Any] = {"model": self.model, "messages": msgs, "stream": False, "options": {"temperature": 0.4}}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.params}} for t in tools]
        r = await self._client.post(f"{BASE}/api/chat", json=body, timeout=120)
        r.raise_for_status()
        msg = r.json()["message"]
        calls = []
        for i, c in enumerate(msg.get("tool_calls") or []):
            args = c["function"].get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            calls.append(ToolCall(id=f"call_{i}", name=c["function"]["name"], args=args if isinstance(args, dict) else {}))
        text = (msg.get("content") or "").strip()
        if not calls and tools:
            recovered = text_tool_call(text, {t.name for t in tools})
            if recovered is not None:
                return Turn(text="", tool_calls=[recovered])
        return Turn(text=text, tool_calls=calls)


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$|^<tool_call>\s*|\s*</tool_call>$", re.I)
_NAME_ARGS = re.compile(r"^([a-z_][a-z0-9_]*)\s*\(?\s*(\{.*\})\s*\)?$", re.S)


def text_tool_call(text: str, offered: set[str]) -> ToolCall | None:
    """Small local models sometimes write a tool call as plain text instead of calling it: `ui_inspect {"app": "TextEdit"}`,
    `{"name": "ui_inspect", "arguments": {...}}` (maybe fenced or in <tool_call> tags). Recover it only when the whole reply is
    exactly one call to a tool that was offered. It then goes through the same policy and approvals as any other call."""
    t = _FENCE.sub("", text.strip()).strip()
    try:
        obj = json.loads(t)
        if isinstance(obj, dict) and obj.get("name") in offered:
            args = obj.get("arguments", obj.get("parameters", {}))
            if isinstance(args, str):
                args = json.loads(args)
            if isinstance(args, dict):
                return ToolCall(id="call_text", name=obj["name"], args=args)
    except (json.JSONDecodeError, TypeError):
        pass
    m = _NAME_ARGS.match(t)
    if m and m.group(1) in offered:
        try:
            args = json.loads(m.group(2))
        except json.JSONDecodeError:
            return None
        if isinstance(args, dict):
            return ToolCall(id="call_text", name=m.group(1), args=args)
    return None
