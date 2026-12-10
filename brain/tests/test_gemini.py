from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from jarvis_brain.llm.base import ToolCall, ToolDef
from jarvis_brain.llm.gemini import GeminiProvider, clean_schema


def make(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GeminiProvider(client, "AIzaSECRETSECRETSECRETSECRETSECRET1", retry_wait=0, **kw)  # fake key for the test; leakcheck: allow


def run(coro):
    return asyncio.run(coro)


def test_schema_is_reduced_to_what_gemini_accepts():
    s = clean_schema({"type": "object", "additionalProperties": False, "properties": {"a": {"type": "string", "default": "x", "enum": ["x"]}, "n": {"type": "array", "items": {"type": "integer", "minimum": 1}}}, "required": ["a"]})
    assert s == {"type": "object", "properties": {"a": {"type": "string", "enum": ["x"]}, "n": {"type": "array", "items": {"type": "integer"}}}, "required": ["a"]}


def test_request_shape_key_in_header_and_tool_roundtrip():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["key"] = req.headers.get("x-goog-api-key")
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "hi "}, {"functionCall": {"name": "browser_search", "args": {"query": "cats"}}, "thoughtSignature": "sig1"}]}}]})

    p = make(handler)
    tools = [ToolDef("browser_search", "search", {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}), ToolDef("daily_briefing", "brief", {"type": "object", "properties": {}})]
    turn = run(p.chat("sys", [{"role": "user", "content": "find cats"}], tools))
    assert turn.text == "hi" and turn.tool_calls[0].name == "browser_search" and turn.tool_calls[0].args == {"query": "cats"}
    assert "AIza" not in seen["url"] and seen["key"].startswith("AIza")
    assert seen["body"]["systemInstruction"]["parts"][0]["text"] == "sys"
    decls = seen["body"]["tools"][0]["functionDeclarations"]
    assert "parameters" in decls[0] and "parameters" not in decls[1]  # empty-argument tools omit parameters

    # Second round: the tool call and its result go back as functionCall / functionResponse, signature included.
    call = turn.tool_calls[0]
    msgs = [{"role": "user", "content": "find cats"}, {"role": "assistant", "content": "", "tool_calls": [call]}, {"role": "tool", "id": call.id, "name": call.name, "content": "opened"}]
    run(p.chat("sys", msgs, tools))
    contents = seen["body"]["contents"]
    assert contents[1] == {"role": "model", "parts": [{"functionCall": {"name": "browser_search", "args": {"query": "cats"}}, "thoughtSignature": "sig1"}]}
    assert contents[2] == {"role": "user", "parts": [{"functionResponse": {"name": "browser_search", "response": {"result": "opened"}}}]}


def test_parallel_tool_results_are_merged_into_one_user_turn():
    p = make(lambda r: httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}))
    calls = [ToolCall("a", "x", {}), ToolCall("b", "y", {})]
    c = p._contents([{"role": "user", "content": "go"}, {"role": "assistant", "content": "", "tool_calls": calls}, {"role": "tool", "id": "a", "name": "x", "content": "1"}, {"role": "tool", "id": "b", "name": "y", "content": "2"}])
    assert len(c) == 3 and len(c[2]["parts"]) == 2


def test_rate_limit_retries_then_explains():
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        return httpx.Response(429, json={"error": {"message": "quota"}})

    with pytest.raises(RuntimeError, match="rate limit"):
        run(make(handler).chat("s", [{"role": "user", "content": "x"}], []))
    assert n["c"] == 3


def test_rate_limit_then_success():
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        if n["c"] == 1:
            return httpx.Response(429)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "fine"}]}}]})

    assert run(make(handler).chat("s", [{"role": "user", "content": "x"}], [])).text == "fine"


def test_bad_key_and_blocked_answers_raise_clear_errors_without_the_key():
    with pytest.raises(RuntimeError) as e:
        run(make(lambda r: httpx.Response(400, json={"error": {"message": "API key not valid."}})).chat("s", [{"role": "user", "content": "x"}], []))
    assert "API key not valid" in str(e.value) and "AIzaSECRET" not in str(e.value)
    with pytest.raises(RuntimeError, match="SAFETY"):
        run(make(lambda r: httpx.Response(200, json={"candidates": [{"finishReason": "SAFETY"}]})).chat("s", [{"role": "user", "content": "x"}], []))


def test_server_overload_retries_then_explains():
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        return httpx.Response(503, json={"error": {"message": "high demand"}})

    with pytest.raises(RuntimeError, match="overloaded"):
        run(make(handler).chat("s", [{"role": "user", "content": "x"}], []))
    assert n["c"] == 3


def test_retired_model_gives_a_clear_error():
    msg = "This model models/x is no longer available to new users."
    with pytest.raises(RuntimeError, match="no longer available"):
        run(make(lambda r: httpx.Response(404, json={"error": {"message": msg}})).chat("s", [{"role": "user", "content": "x"}], []))


def test_choose_provider_prefers_gemini_and_allows_only_its_host(tmp_path, monkeypatch):
    import keyring

    from jarvis_brain.brain import Brain
    from tests.conftest import KEY

    store = {"gemini-api-key": "AIza" + "x" * 35}
    monkeypatch.setattr(keyring, "get_password", lambda svc, name: store.get(name))
    monkeypatch.delenv("JARVIS_PROVIDER", raising=False)
    b = Brain(tmp_path, key_provider=lambda: KEY)
    assert run(b.choose_provider()) == "gemini:gemini-3.5-flash-lite"
    assert "generativelanguage.googleapis.com" in b.egress._allowed and "api.anthropic.com" not in b.egress._allowed
    monkeypatch.setenv("JARVIS_GEMINI_MODEL", "gemini-2.5-flash-lite")
    assert run(b.choose_provider()) == "gemini:gemini-2.5-flash-lite"


# ---------------------------------------------------------------- trimmed history must stay valid (screenshot bug)


def _exchange(i):
    c = ToolCall(f"c{i}", "system_battery", {})
    return [{"role": "assistant", "content": "", "tool_calls": [c]}, {"role": "tool", "id": c.id, "name": c.name, "content": "41%"}]


def test_history_cut_through_a_tool_exchange_is_repaired():
    from jarvis_brain.llm.base import clean_history

    hist = [{"role": "user", "content": "battery?"}, *_exchange(1), {"role": "assistant", "content": "41 percent."}, {"role": "user", "content": "again"}, *_exchange(2), {"role": "assistant", "content": "still 41."}]
    cut = hist[2:]  # the slice now begins with the orphaned tool result, as hist[-24:] can after a long session
    assert cut[0]["role"] == "tool"
    fixed = clean_history(cut)
    assert fixed[0]["role"] == "user" and [m["role"] for m in fixed] == ["user", "assistant", "tool", "assistant"] or fixed[0]["content"] == "again"
    assert all(m["role"] != "tool" or any(c.id == m["id"] for p in fixed for c in p.get("tool_calls") or []) for m in fixed)


def test_unanswered_calls_and_orphan_results_are_dropped_and_good_history_is_untouched():
    from jarvis_brain.llm.base import clean_history

    good = [{"role": "user", "content": "x"}, *_exchange(1), {"role": "assistant", "content": "done"}]
    assert clean_history(good) == good
    lonely = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "checking", "tool_calls": [ToolCall("z", "t", {})]}, {"role": "user", "content": "never mind"}]
    out = clean_history(lonely)
    assert out == [{"role": "user", "content": "x"}, {"role": "assistant", "content": "checking"}, {"role": "user", "content": "never mind"}]
    assert clean_history([{"role": "tool", "id": "q", "name": "t", "content": "r"}]) == []


def test_gemini_request_after_a_cut_has_every_function_response_right_after_its_call():
    from jarvis_brain.llm.base import clean_history

    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    hist = [{"role": "user", "content": "battery?"}, *_exchange(1), {"role": "assistant", "content": "41 percent."}, {"role": "user", "content": "and now?"}]
    run(make(handler).chat("s", clean_history(hist[2:]), []))  # cut mid-exchange, exactly like the failing request
    contents = seen["body"]["contents"]
    assert contents[0]["role"] == "user"
    for i, c in enumerate(contents):
        if any("functionResponse" in p for p in c["parts"]):
            assert any("functionCall" in p for p in contents[i - 1]["parts"])


# ---------------------------------------------------------------- speed: a slow or failing model does not hold up the answer


def _ok(text):
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


def _model_of(req):
    return str(req.url).split("/models/")[1].split(":")[0]


def make_hedged(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GeminiProvider(client, "AIzaSECRETSECRETSECRETSECRETSECRET1", model="main", retry_wait=0, fallbacks=("fast", "other"), hedge_after=0.05, **kw)  # fake key for the test; leakcheck: allow


def test_a_slow_main_model_loses_to_a_faster_one_and_the_faster_one_leads_next_time():
    seen = []

    async def handler(req):
        m = _model_of(req)
        seen.append(m)
        if m == "main":
            await asyncio.sleep(0.5)  # slow
        return _ok(f"from {m}")

    async def go():
        p = make_hedged(handler)
        first = await p.chat("s", [{"role": "user", "content": "x"}], [])
        seen.clear()
        second = await p.chat("s", [{"role": "user", "content": "x"}], [])
        return first.text, second.text

    first, second = run(go())
    assert first == "from fast"
    assert second == "from fast" and seen[0] == "fast", "the model that won leads for a while, so slowness is not paid again"


def test_a_failing_main_model_falls_over_at_once_without_waiting_for_the_hedge_delay():
    async def handler(req):
        return httpx.Response(503) if _model_of(req) == "main" else _ok("fine")

    p = make_hedged(handler)
    p._hedge_after = 30  # would hang the test if it waited
    assert run(asyncio.wait_for(p.chat("s", [{"role": "user", "content": "x"}], []), 5)).text == "fine"


def test_a_fast_main_model_is_never_doubled_up():
    seen = []

    def handler(req):
        seen.append(_model_of(req))
        return _ok("quick")

    p = make_hedged(handler)
    p._hedge_after = 5
    assert run(p.chat("s", [{"role": "user", "content": "x"}], [])).text == "quick"
    assert seen == ["main"], "no second request, so no extra quota is used"


def test_every_model_failing_gives_the_usual_clear_error():
    with pytest.raises(RuntimeError, match="overloaded"):
        run(make_hedged(lambda r: httpx.Response(503)).chat("s", [{"role": "user", "content": "x"}], []))
    with pytest.raises(RuntimeError, match="API key not valid"):
        run(make_hedged(lambda r: httpx.Response(400, json={"error": {"message": "API key not valid."}})).chat("s", [{"role": "user", "content": "x"}], []))


def test_a_retired_fallback_is_dropped_and_never_asked_again():
    seen = []

    async def handler(req):
        m = _model_of(req)
        seen.append(m)
        if m == "main":
            await asyncio.sleep(0.3)
            return _ok("from main")
        return httpx.Response(404, json={"error": {"message": "gone"}}) if m == "fast" else httpx.Response(503)

    async def go():
        p = make_hedged(handler)
        a = await p.chat("s", [{"role": "user", "content": "x"}], [])
        seen.clear()
        b = await p.chat("s", [{"role": "user", "content": "x"}], [])
        return a.text, b.text, p._dead

    a, b, dead = run(go())
    assert a == b == "from main" and "fast" in dead and "fast" not in seen


def test_a_tool_call_made_by_one_model_is_handed_to_another_with_the_documented_placeholder_signature():
    from jarvis_brain.llm.gemini import DUMMY_SIGNATURE

    bodies = {}

    def handler(req):
        m = _model_of(req)
        bodies[m] = json.loads(req.content)
        if m == "main":
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"functionCall": {"name": "t", "args": {}}, "thoughtSignature": "real-sig"}]}}]})
        return _ok("done")

    async def go():
        p = make_hedged(handler)
        turn = await p.chat("s", [{"role": "user", "content": "x"}], [])
        call = turn.tool_calls[0]
        msgs = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "", "tool_calls": [call]}, {"role": "tool", "id": call.id, "name": "t", "content": "ok"}]
        p._lead, p._lead_until = "fast", 1e12  # the other model answers the follow-up
        await p.chat("s", msgs, [])

    run(go())
    assert bodies["fast"]["contents"][1]["parts"][0]["thoughtSignature"] == DUMMY_SIGNATURE


def test_a_stalled_call_is_treated_like_an_overload_and_the_other_model_answers():
    def handler(req):
        if _model_of(req) == "main":
            raise httpx.ReadTimeout("stuck")
        return _ok("from fast")

    assert run(make_hedged(handler).chat("s", [{"role": "user", "content": "x"}], [])).text == "from fast"
    with pytest.raises(RuntimeError, match="did not answer"):
        run(make(lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("stuck"))).chat("s", [{"role": "user", "content": "x"}], []))
