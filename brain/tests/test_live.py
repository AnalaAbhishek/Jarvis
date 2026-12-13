"""Live conversation against a stand-in Gemini Live server: no network, no microphone."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from jarvis_brain.live import END_TOOL, LiveConversation, LiveError, opener_for, pick_model


class FakeLive:
    """A Gemini Live socket: records what FRIDAY sends and replays scripted server messages."""

    def __init__(self, script: list[dict[str, Any]], setup_reply: dict[str, Any] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.inbox: asyncio.Queue[str] = asyncio.Queue()
        self.setup_reply = setup_reply or {"setupComplete": {}}
        self.script = script
        self.closed = False

    async def send(self, raw: str) -> None:
        m = json.loads(raw)
        self.sent.append(m)
        if "setup" in m:
            await self.inbox.put(json.dumps(self.setup_reply))
            for x in self.script:
                await self.inbox.put(json.dumps(x))

    async def recv(self) -> str:
        return await self.inbox.get()

    async def close(self) -> None:
        self.closed = True


def connector(sock: FakeLive) -> Any:
    async def connect(url: str, **kw: Any) -> FakeLive:
        assert "key=" in url and url.startswith("wss://generativelanguage.googleapis.com/")
        return sock

    return connect


async def run_conv(make_brain: Any, approve_all: Any, script: list[dict[str, Any]], opener: str = "", wait: float = 0.3) -> tuple[Any, FakeLive, list[dict[str, Any]], LiveConversation]:
    b = make_brain(approve_all)
    sock = FakeLive(script)
    events: list[dict[str, Any]] = []

    async def send(e: dict[str, Any]) -> None:
        events.append(e)

    conv = LiveConversation(b, send, key="k", model="gemini-3.8-live", connect=connector(sock))
    await conv.start(opener)
    await asyncio.sleep(wait)
    return b, sock, events, conv


def test_setup_carries_persona_rules_tools_and_voice(make_brain, approve_all):
    async def go() -> None:
        b, sock, events, conv = await run_conv(make_brain, approve_all, [])
        setup = sock.sent[0]["setup"]
        assert setup["model"] == "models/gemini-3.8-live" and setup["generationConfig"]["responseModalities"] == ["AUDIO"]
        assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Puck"
        names = {d["name"] for d in setup["tools"][0]["functionDeclarations"]}
        assert {"system_battery", "whatsapp_send", END_TOOL["name"]} <= names
        text = setup["systemInstruction"]["parts"][0]["text"]
        assert "live spoken conversation" in text and "never pretend to be a human" in text.lower()
        assert setup["inputAudioTranscription"] == {} and "slidingWindow" in setup["contextWindowCompression"]
        assert [e["status"] for e in events if e["type"] == "live_state"] == ["connecting", "open"]
        await conv.close()

    asyncio.run(go())


def test_audio_out_transcripts_and_history(make_brain, approve_all):
    script = [
        {"serverContent": {"inputTranscription": {"text": "how are "}}},
        {"serverContent": {"inputTranscription": {"text": "you"}}},
        {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": "AAAA"}}]}}},
        {"serverContent": {"outputTranscription": {"text": "Doing great."}}},
        {"serverContent": {"turnComplete": True}},
    ]

    async def go() -> None:
        b, sock, events, conv = await run_conv(make_brain, approve_all, script)
        assert {"type": "live_audio", "data": "AAAA"} in events
        assert {"type": "live_transcript", "who": "user", "text": "how are you"} in events
        assert any(e["type"] == "live_turn_done" for e in events)
        assert b.agent._history[-2:] == [{"role": "user", "content": "how are you"}, {"role": "assistant", "content": "Doing great."}]
        await conv.audio("QUJD")
        assert sock.sent[-1] == {"realtimeInput": {"audio": {"data": "QUJD", "mimeType": "audio/pcm;rate=16000"}}}
        await conv.close()

    asyncio.run(go())


def test_interruption_is_passed_to_the_screen_app(make_brain, approve_all):
    async def go() -> None:
        _b, _s, events, conv = await run_conv(make_brain, approve_all, [{"serverContent": {"interrupted": True}}])
        assert {"type": "live_interrupted"} in events
        await conv.close()

    asyncio.run(go())


def test_tool_calls_run_through_the_normal_tools_and_answer_back(make_brain, approve_all):
    script = [{"toolCall": {"functionCalls": [{"id": "c1", "name": "time_now", "args": {}}]}}]

    async def go() -> None:
        b, sock, events, conv = await run_conv(make_brain, approve_all, script, wait=0.6)
        resp = [m for m in sock.sent if "toolResponse" in m]
        assert resp and resp[0]["toolResponse"]["functionResponses"][0]["id"] == "c1"
        assert resp[0]["toolResponse"]["functionResponses"][0]["response"]["ok"] is True
        assert {"type": "tool_result", "name": "time_now", "ok": True, "reason": ""} in events
        await conv.close()

    asyncio.run(go())


def test_risky_tools_still_need_approval_in_a_conversation(make_brain, deny_all):
    script = [{"toolCall": {"functionCalls": [{"id": "c9", "name": "files_trash", "args": {"path": "~/Documents/x.txt"}}]}}]

    async def go() -> None:
        b = make_brain(deny_all)
        sock = FakeLive(script)
        events: list[dict[str, Any]] = []

        async def send(e: dict[str, Any]) -> None:
            events.append(e)

        conv = LiveConversation(b, send, key="k", model="m", connect=connector(sock))
        await conv.start()
        await asyncio.sleep(2.6)  # the approval card waits, then counts as refused
        r = [m for m in sock.sent if "toolResponse" in m][0]["toolResponse"]["functionResponses"][0]["response"]
        assert r["ok"] is False  # refused: nothing trashed
        await conv.close()

    asyncio.run(go())


def test_end_conversation_closes_after_the_goodbye(make_brain, approve_all):
    script = [{"toolCall": {"functionCalls": [{"id": "e", "name": END_TOOL["name"], "args": {}}]}},
              {"serverContent": {"outputTranscription": {"text": "Bye!"}}}, {"serverContent": {"turnComplete": True}}]

    async def go() -> None:
        _b, sock, events, conv = await run_conv(make_brain, approve_all, script, wait=1.0)
        assert conv.closed and sock.closed and {"type": "live_ended", "reason": "goodbye"} in events

    asyncio.run(go())


def test_the_kill_phrase_spoken_ends_everything(make_brain, approve_all):
    async def go() -> None:
        b = make_brain(approve_all)
        b.kill.matches = lambda text: "red alpha" in text  # type: ignore[method-assign]
        fired: list[str] = []
        b.kill.trigger = lambda why: fired.append(why)  # type: ignore[method-assign]
        sock = FakeLive([{"serverContent": {"inputTranscription": {"text": "red alpha now"}}}])
        events: list[dict[str, Any]] = []

        async def send(e: dict[str, Any]) -> None:
            events.append(e)

        conv = LiveConversation(b, send, key="k", model="m", connect=connector(sock))
        await conv.start()
        await asyncio.sleep(0.3)
        assert fired and conv.closed and {"type": "live_ended", "reason": "kill switch"} in events

    asyncio.run(go())


def test_a_refused_setup_is_an_error_not_a_silent_session(make_brain, approve_all):
    async def go() -> None:
        b = make_brain(approve_all)
        sock = FakeLive([], setup_reply={"error": {"message": "model not found"}})

        async def send(e: dict[str, Any]) -> None:
            pass

        with pytest.raises(LiveError):
            await LiveConversation(b, send, key="k", model="nope", connect=connector(sock)).start()

    asyncio.run(go())


def test_goaway_reconnects_with_the_resumption_handle(make_brain, approve_all):
    async def go() -> None:
        b = make_brain(approve_all)
        socks = [FakeLive([{"sessionResumptionUpdate": {"newHandle": "H1", "resumable": True}}, {"goAway": {"timeLeft": "5s"}}]), FakeLive([])]
        used: list[FakeLive] = []

        async def connect(url: str, **kw: Any) -> FakeLive:
            s = socks[len(used)]
            used.append(s)
            return s

        async def send(e: dict[str, Any]) -> None:
            pass

        conv = LiveConversation(b, send, key="k", model="m", connect=connect)
        await conv.start()
        await asyncio.sleep(0.4)
        assert len(used) == 2 and used[1].sent[0]["setup"]["sessionResumption"] == {"handle": "H1"}
        await conv.close()

    asyncio.run(go())


def test_the_best_live_model_is_picked_from_what_the_key_offers():
    async def fake(models: list[str]) -> Any:
        async def get(url: str) -> dict[str, Any]:
            return {"models": [{"name": f"models/{m}", "supportedGenerationMethods": ["bidiGenerateContent"]} for m in models]}
        return get

    async def go() -> None:
        assert await pick_model(await fake(["gemini-2.5-flash-native-audio-latest", "gemini-3.8-live"])) == "gemini-3.8-live"
        assert await pick_model(await fake(["gemini-9-live-preview"])) == "gemini-9-live-preview"
        with pytest.raises(LiveError):
            await pick_model(await fake(["genie-4"]))

    asyncio.run(go())


def test_the_laptop_opened_note_has_real_facts_and_tells_friday_to_speak_first(make_brain, approve_all):
    b = make_brain(approve_all)

    async def snap() -> dict[str, Any]:
        return {"battery": {"pct": 41, "state": "discharging", "remaining": "3:10", "on_ac": False}}  # the shape SystemProbe really returns

    b.system.snapshot = snap  # type: ignore[method-assign]
    note = asyncio.run(opener_for(b, "unlock"))
    assert "Speak first" in note and "Battery 41%, not charging" in note and "not from the user" in note
