from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import httpx

from .base import ToolCall, ToolDef, Turn

HOST = "generativelanguage.googleapis.com"
URL = f"https://{HOST}/v1beta/models/{{model}}:generateContent"
# An alias that Google keeps pointed at the current Flash model; pinned names (gemini-2.5-flash) get retired for new keys.
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# Tried alongside the main model when it is slow or failing (Google's load differs a lot between models from hour to hour).
DEFAULT_FALLBACKS = ("gemini-3.5-flash", "gemini-3-flash-preview")
REQUEST_TIMEOUT = 30.0  # a call that has not answered by now is stuck, not slow: give up on it and use the other model
HEDGE_AFTER = 2.0  # seconds without an answer before a second model is asked as well; the first good answer wins
LEAD_FOR = 120.0  # a fallback that beat the main model stays first for this long, so slowness is not paid for again on every call
# Gemini 3 wants the thought signature of its own function call handed back. A call made by another model has none that fits,
# and Google documents this value as the way to say so.
DUMMY_SIGNATURE = "skip_thought_signature_validator"

# Gemini accepts only an OpenAPI subset of JSON Schema; anything else makes the whole request fail with a 400.
_SCHEMA_KEYS = {"type", "description", "properties", "items", "enum", "required", "format", "nullable"}


def clean_schema(s: Any) -> Any:
    if isinstance(s, list):
        return [clean_schema(x) for x in s]
    if not isinstance(s, dict):
        return s
    out: dict[str, Any] = {}
    for k, v in s.items():
        if k == "properties" and isinstance(v, dict):
            out[k] = {name: clean_schema(sub) for name, sub in v.items()}
        elif k in _SCHEMA_KEYS:
            out[k] = clean_schema(v) if k == "items" else v
    return out


def _tool_declaration(t: ToolDef) -> dict[str, Any]:
    d: dict[str, Any] = {"name": t.name, "description": t.description}
    params = clean_schema(t.params or {})
    # An object with no properties is rejected by Gemini, so tools without arguments simply omit `parameters`.
    if params.get("properties"):
        d["parameters"] = params
    return d


class _Transient(RuntimeError):
    """Rate limit or overload: worth trying again or asking another model."""


class GeminiProvider:
    cloud = True

    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str = DEFAULT_MODEL, *, retry_wait: float = 5.0, fallbacks: tuple[str, ...] = (), hedge_after: float = HEDGE_AFTER) -> None:
        self._client = client
        self._key = api_key
        self.model = model
        self.name = f"gemini:{model}"
        self._retry_wait = retry_wait
        self._fallbacks = tuple(m for m in fallbacks if m != model)
        self._hedge_after = hedge_after
        self._dead: set[str] = set()  # fallback models Google no longer serves
        self._lead = model
        self._lead_until = 0.0
        #: Gemini has no tool-call ids; newer models also want their `thoughtSignature` handed back with the call.
        self._sigs: dict[str, str] = {}
        self._sig_model: dict[str, str] = {}
        self._n = 0

    def _contents(self, messages: list[dict[str, Any]], model: str | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "tool":
                part = {"functionResponse": {"name": m["name"], "response": {"result": m["content"]}}}
                if out and out[-1]["role"] == "user" and out[-1]["parts"] and "functionResponse" in out[-1]["parts"][0]:
                    out[-1]["parts"].append(part)
                else:
                    out.append({"role": "user", "parts": [part]})
            elif m["role"] == "assistant":
                parts: list[dict[str, Any]] = []
                if m.get("content"):
                    parts.append({"text": m["content"]})
                for c in m.get("tool_calls") or []:
                    p: dict[str, Any] = {"functionCall": {"name": c.name, "args": c.args}}
                    if c.id in self._sigs:
                        # A call that another model made carries that model's signature: send the "none that fits" value instead.
                        p["thoughtSignature"] = DUMMY_SIGNATURE if model and self._sig_model.get(c.id, model) != model else self._sigs[c.id]
                    parts.append(p)
                if parts:
                    out.append({"role": "model", "parts": parts})
            elif m.get("content"):
                out.append({"role": "user", "parts": [{"text": m["content"]}]})
        return out

    def _body(self, model: str, system: str, messages: list[dict[str, Any]], tools: list[ToolDef]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": self._contents(messages, model),
            "generationConfig": {"temperature": 0.4, "maxOutputTokens": 1024},
        }
        if os.environ.get("JARVIS_GEMINI_THINKING"):  # optional: minimal|low|medium|high (measured: no speed-up on 3.5 flash)
            body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": os.environ["JARVIS_GEMINI_THINKING"]}
        if tools:
            body["tools"] = [{"functionDeclarations": [_tool_declaration(t) for t in tools]}]
        return body

    async def _once(self, model: str, system: str, messages: list[dict[str, Any]], tools: list[ToolDef]) -> Turn:
        """One request to one model. Raises _Transient for rate limits and overload, RuntimeError for everything else."""
        body = self._body(model, system, messages, tools)
        # The key goes in a header, never in the URL, so it cannot end up in logs or error messages.
        headers = {"x-goog-api-key": self._key, "content-type": "application/json"}
        try:
            r = await self._client.post(URL.format(model=model), json=body, headers=headers, timeout=REQUEST_TIMEOUT)
        except httpx.TimeoutException:
            raise _Transient(f"Gemini did not answer within {REQUEST_TIMEOUT:.0f} s. Try again in a moment.") from None
        if r.status_code == 429:
            raise _Transient("Gemini free-tier rate limit reached (too many requests per minute or per day). Try again shortly.")
        if r.status_code in (500, 502, 503, 504):
            raise _Transient(f"Gemini is overloaded or down right now (HTTP {r.status_code}). Try again in a minute.")
        if r.status_code in (400, 401, 403, 404):
            if r.status_code == 404:
                self._dead.add(model)
            try:
                detail = r.json()["error"]["message"]
            except Exception:
                detail = f"HTTP {r.status_code}"
            raise RuntimeError(f"Gemini refused the request: {detail}")
        r.raise_for_status()
        data = r.json()
        cands = data.get("candidates") or []
        if not cands or "content" not in cands[0]:
            reason = (cands[0].get("finishReason") if cands else None) or (data.get("promptFeedback") or {}).get("blockReason") or "no answer"
            raise RuntimeError(f"Gemini returned no answer ({reason}).")
        text, calls = "", []
        for i, p in enumerate(cands[0]["content"].get("parts") or []):
            if p.get("thought"):
                continue
            if "text" in p:
                text += p["text"]
            elif "functionCall" in p:
                fc = p["functionCall"]
                self._n += 1
                cid = f"call_{self._n}_{i}"
                if p.get("thoughtSignature"):
                    self._sigs[cid] = p["thoughtSignature"]
                    self._sig_model[cid] = model
                calls.append(ToolCall(id=cid, name=fc["name"], args=fc.get("args") or {}))
        return Turn(text=text.strip(), tool_calls=calls)

    def _order(self) -> list[str]:
        """Models to try, best first: whichever recently beat the slow one, then the main model, then the fallbacks."""
        pool = [m for m in (self.model, *self._fallbacks) if m not in self._dead] or [self.model]
        if time.monotonic() < self._lead_until and self._lead in pool:
            pool.remove(self._lead)
            pool.insert(0, self._lead)
        return pool

    async def _hedged(self, models: list[str], system: str, messages: list[dict[str, Any]], tools: list[ToolDef]) -> Turn:
        """Ask the first model; if it is slow (or fails fast) ask the next as well. The first good answer wins and the rest are dropped."""
        names: dict[asyncio.Task[Turn], str] = {}

        def launch(m: str) -> None:
            names[asyncio.create_task(self._once(m, system, messages, tools))] = m

        launch(models[0])
        nxt, errors, pending = 1, [], set(names)
        try:
            while pending:
                done, pending = await asyncio.wait(pending, timeout=self._hedge_after if nxt < len(models) else None, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    try:
                        turn = t.result()
                    except Exception as e:
                        errors.append(e)
                        continue
                    if names[t] != models[0] or time.monotonic() < self._lead_until:
                        self._lead, self._lead_until = names[t], time.monotonic() + LEAD_FOR
                    return turn
                if nxt < len(models):  # nobody has answered yet (slow) or the one that did failed: bring in the next model
                    launch(models[nxt])
                    nxt += 1
                    pending = {t for t in names if not t.done()}
        finally:
            for t in names:
                if not t.done():
                    t.cancel()
        raise next((e for e in errors if not isinstance(e, _Transient)), errors[-1] if errors else RuntimeError("Gemini gave no answer."))

    async def chat(self, system: str, messages: list[dict[str, Any]], tools: list[ToolDef]) -> Turn:
        last: Exception = RuntimeError("Gemini gave no answer.")
        for attempt in range(3):
            models = self._order()
            try:
                if len(models) == 1:
                    return await self._once(models[0], system, messages, tools)
                return await self._hedged(models, system, messages, tools)
            except _Transient as e:
                last = e
                if attempt < 2:
                    await asyncio.sleep(self._retry_wait)
        raise last
