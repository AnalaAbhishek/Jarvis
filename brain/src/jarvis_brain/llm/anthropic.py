from __future__ import annotations

from typing import Any

import httpx

from .base import ToolCall, ToolDef, Turn

URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-sonnet-5-5"


class AnthropicProvider:
    cloud = True

    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str = DEFAULT_MODEL) -> None:
        self._client = client
        self._key = api_key
        self.model = model
        self.name = f"anthropic:{model}"

    async def chat(self, system: str, messages: list[dict[str, Any]], tools: list[ToolDef]) -> Turn:
        out: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["id"], "content": m["content"]}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
            elif m["role"] == "assistant" and m.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.args} for c in m["tool_calls"]]
                out.append({"role": "assistant", "content": blocks})
            else:
                out.append({"role": m["role"], "content": m["content"]})
        body: dict[str, Any] = {"model": self.model, "max_tokens": 1024, "system": system, "messages": out}
        if tools:
            body["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.params} for t in tools]
        r = await self._client.post(
            URL,
            json=body,
            headers={"x-api-key": self._key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            timeout=60,
        )
        r.raise_for_status()
        text, calls = "", []
        for b in r.json().get("content", []):
            if b["type"] == "text":
                text += b["text"]
            elif b["type"] == "tool_use":
                calls.append(ToolCall(id=b["id"], name=b["name"], args=b.get("input") or {}))
        return Turn(text=text.strip(), tool_calls=calls)
