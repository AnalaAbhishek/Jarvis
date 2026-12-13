"""Real conversation: one Gemini Live session per conversation, spoken in a human voice and interruptible.

The screen app does the audio (microphone with echo cancellation, playback of FRIDAY's voice) and streams it here over the brain's
WebSocket; this module holds the Live session with Google. Tools run through the agent's normal `_execute`, so tiers, approval cards,
prechecks and the action log are exactly the same as for typed commands.

Wire protocol (verified against gemini-3.8-live): setup -> setupComplete; realtimeInput.audio (16 kHz PCM) in; serverContent.modelTurn
inlineData (24 kHz PCM) out, with input/output transcriptions, `interrupted` and `turnComplete`; toolCall -> toolResponse;
sessionResumptionUpdate gives a handle to reconnect with after goAway.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from .context import request_text
from .llm.gemini import HOST, _tool_declaration
from .persona import load as load_persona

URL = f"wss://{HOST}/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
PREFERRED = ("gemini-3.8-live", "gemini-3.1-flash-live-preview", "gemini-2.5-flash-native-audio-latest")
DEFAULT_VOICE = "Puck"
IN_RATE = 16000
SILENCE_CLOSE = 45.0  # seconds with nobody talking before the conversation closes itself

LIVE_RULES = """
You are now in a live spoken conversation with {address}, like a phone call with a friend who happens to run their Mac.
How to talk out loud:
- Short turns: one to three spoken sentences, then stop and let them talk. Never read lists, markdown, URLs or long numbers aloud; summarise.
- Sound like a person: react first ("oh nice", "hmm", "fair"), use contractions, vary your rhythm. Ask one thing at a time.
- If they interrupt, drop what you were saying and answer the new thing.
- When something needs a tool, use it and say the result in plain words. If an approval card is needed, tell them to check the screen.
- When they say goodbye or that's all, say a short goodbye and call end_conversation.
- You are FRIDAY, an AI. Never pretend to be a human or to be {address}.
"""

WAKE_NOTE = ("(System note, not from the user: {address} just said your wake word. Answer with a very short, natural acknowledgement, "
             "two to five words, like a friend looking up from their desk, then listen. Vary it every time.)")

END_TOOL = {"name": "end_conversation", "description": "End this spoken conversation after saying goodbye (the user said bye, thanks that's all, or similar)."}


class LiveError(RuntimeError):
    pass


async def pick_model(get_json: Callable[[str], Awaitable[dict[str, Any]]]) -> str:
    """The best Live model this key can use: Google renames these often, so ask instead of hard-coding one."""
    data = await get_json(f"https://{HOST}/v1beta/models")  # get_json adds the key and pageSize=1000 (the live models are past page one)
    have = {m["name"].removeprefix("models/") for m in data.get("models", []) if "bidiGenerateContent" in m.get("supportedGenerationMethods", [])}
    for name in PREFERRED:
        if name in have:
            return name
    live = sorted(n for n in have if "live" in n or "native-audio" in n)
    if not live:
        raise LiveError("this Gemini key has no live voice model")
    return live[-1]


class LiveConversation:
    """One open conversation. `send` delivers events to the screen app that started it."""

    def __init__(self, brain: Any, send: Callable[[dict[str, Any]], Awaitable[None]], *, key: str, model: str, voice: str = DEFAULT_VOICE,
                 connect: Callable[..., Any] | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.brain, self._send, self._key, self.model, self.voice = brain, send, key, model, voice
        self._connect = connect
        self._clock = clock
        self._ws: Any = None
        self._reader: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._handle: str | None = None
        self._closed = False
        self._ending = False
        self.last_activity = clock()
        self._user_turn: list[str] = []
        self._friday_turn: list[str] = []
        self.last_user_text = ""
        self.turns = 0

    # ------------------------------------------------------------------ setup

    def _system(self) -> str:
        from .agent import SYSTEM

        a = self.brain.agent
        now = datetime.now().strftime("%A %d %B %Y, %H:%M")
        return SYSTEM.format(persona=load_persona(a.address), address=a.address, now=now) + "\n" + LIVE_RULES.format(address=a.address)

    def _setup(self) -> dict[str, Any]:
        tools = [_tool_declaration(t) for t in self.brain.agent._tool_defs(cloud=True)] + [END_TOOL]
        setup: dict[str, Any] = {
            "model": f"models/{self.model}",
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voice}}}},
            "systemInstruction": {"parts": [{"text": self._system()}]},
            "tools": [{"functionDeclarations": tools}],
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "contextWindowCompression": {"slidingWindow": {}},
            "sessionResumption": {"handle": self._handle} if self._handle else {},
        }
        return {"setup": setup}

    async def _open_socket(self) -> None:
        self.brain.egress.allow(HOST)
        self.brain.egress.check(f"https://{HOST}/")  # the kill switch severs this too
        if self._connect is None:
            import websockets

            self._connect = websockets.connect
        ws = await asyncio.wait_for(self._connect(f"{URL}?key={self._key}", max_size=None, open_timeout=10), 15)
        await ws.send(json.dumps(self._setup()))
        first = json.loads(await asyncio.wait_for(ws.recv(), 15))
        if "setupComplete" not in first:
            await ws.close()
            raise LiveError(f"Gemini refused the live session: {json.dumps(first)[:200]}")
        self._ws = ws

    async def start(self, opener: str = "") -> None:
        await self._send({"type": "live_state", "status": "connecting"})
        await self._open_socket()
        self._reader = asyncio.create_task(self._read())
        self.brain.log.record("live.open", model=self.model, voice=self.voice, opener=bool(opener))
        await self._send({"type": "live_state", "status": "open", "model": self.model})
        if opener:
            await self.say_text(opener)

    # ------------------------------------------------------------------ input

    async def _out(self, msg: dict[str, Any]) -> None:
        if self._closed or self._ws is None:
            return
        try:
            await self._ws.send(json.dumps(msg))
        except Exception as e:  # noqa: BLE001
            await self.close(f"connection lost: {e}")

    async def audio(self, b64: str) -> None:
        if self.brain.kill.active:
            await self.close("kill switch")
            return
        await self._out({"realtimeInput": {"audio": {"data": b64, "mimeType": f"audio/pcm;rate={IN_RATE}"}}})

    async def say_text(self, text: str) -> None:
        """A typed message, or an instruction to FRIDAY (the "you just opened the laptop" opener)."""
        self.last_activity = self._clock()
        await self._out({"clientContent": {"turns": [{"role": "user", "parts": [{"text": text}]}], "turnComplete": True}})

    # ------------------------------------------------------------------ output

    async def _read(self) -> None:
        try:
            while not self._closed:
                raw = await self._ws.recv()
                await self._handle_msg(json.loads(raw))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            if not self._closed:
                if self._handle and not self._ending:
                    await self._resume(f"{e}")
                else:
                    await self.close(f"connection lost: {e}")

    async def _resume(self, why: str) -> None:
        """Google closes connections every ~10 minutes (goAway): reconnect with the resumption handle so the conversation carries on."""
        self.brain.log.record("live.resume", why=why[:120])
        try:
            if self._ws is not None:
                try:
                    await self._ws.close()
                except Exception:  # noqa: BLE001
                    pass
            await self._open_socket()
            self._reader = asyncio.create_task(self._read())
        except Exception as e:  # noqa: BLE001
            await self.close(f"could not reconnect: {e}")

    async def _handle_msg(self, m: dict[str, Any]) -> None:
        if "sessionResumptionUpdate" in m:
            u = m["sessionResumptionUpdate"]
            if u.get("resumable") and u.get("newHandle"):
                self._handle = u["newHandle"]
        if "goAway" in m:
            task = asyncio.create_task(self._resume("goAway"))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return
        if "toolCall" in m:
            calls = m["toolCall"].get("functionCalls", [])
            if any(c.get("name") == END_TOOL["name"] for c in calls):
                self._ending = True  # set now, not in the task: the goodbye's turnComplete can arrive before the task runs
                self._spawn(self._close_later(8.0))
            task = asyncio.create_task(self._run_tools(calls))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        sc = m.get("serverContent")
        if not sc:
            return
        heard = (sc.get("inputTranscription") or {}).get("text")
        if heard:
            self.last_activity = self._clock()
            self._user_turn.append(heard)
            self.last_user_text = "".join(self._user_turn).strip()
            if self.brain.kill.matches(self.last_user_text):
                self.brain.kill.trigger("kill phrase spoken in a live conversation")
                await self.close("kill switch")
                return
            await self._send({"type": "live_transcript", "who": "user", "text": self.last_user_text})
        said = (sc.get("outputTranscription") or {}).get("text")
        if said:
            self._friday_turn.append(said)
            await self._send({"type": "live_transcript", "who": "friday", "text": "".join(self._friday_turn).strip()})
        for p in (sc.get("modelTurn") or {}).get("parts", []):
            data = (p.get("inlineData") or {}).get("data")
            if data:
                self.last_activity = self._clock()
                await self._send({"type": "live_audio", "data": data})
        if sc.get("interrupted"):
            await self._send({"type": "live_interrupted"})
        if sc.get("turnComplete"):
            await self._turn_done()

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _close_later(self, seconds: float) -> None:
        """A goodbye whose last turn never arrives still ends the conversation."""
        await asyncio.sleep(seconds)
        await self.close("goodbye")

    async def _turn_done(self) -> None:
        user, friday = "".join(self._user_turn).strip(), "".join(self._friday_turn).strip()
        self._user_turn, self._friday_turn = [], []
        if user or friday:
            self.turns += 1
            self.brain.log.record("live.turn", heard=user[:300], said=friday[:300])
            hist = self.brain.agent._history  # the typed/one-shot path sees what was said here
            if user:
                hist.append({"role": "user", "content": user})
            if friday:
                hist.append({"role": "assistant", "content": friday})
        await self._send({"type": "live_turn_done"})
        if self._ending:
            await asyncio.sleep(0.3)
            await self.close("goodbye")

    async def _run_tools(self, calls: list[dict[str, Any]]) -> None:
        responses = []
        for c in calls:
            name, args, cid = str(c.get("name", "")), dict(c.get("args") or {}), c.get("id")
            if name == END_TOOL["name"]:
                self._ending = True
                result: dict[str, Any] = {"ok": True, "result": "the conversation ends after your goodbye"}
            else:
                request_text.set(self.last_user_text or None)  # tools that check "did the owner say this" see the spoken words
                try:
                    result = json.loads(await self.brain.agent._execute(name, args))
                except Exception as e:  # noqa: BLE001
                    result = {"ok": False, "error": str(e)}
                await self._send({"type": "tool_result", "name": name, "ok": bool(result.get("ok")), "reason": str(result.get("error", ""))[:200]})
            responses.append({"id": cid, "name": name, "response": result})
        await self._out({"toolResponse": {"functionResponses": responses}})

    # ------------------------------------------------------------------ end

    def idle_for(self) -> float:
        return self._clock() - self.last_activity

    async def close(self, reason: str = "closed") -> None:
        if self._closed:
            return
        self._closed = True
        me = asyncio.current_task()
        for t in list(self._tasks):
            if t is not me:  # close() may itself run inside one of these tasks (the goodbye timer)
                t.cancel()
        if self._reader is not None and self._reader is not asyncio.current_task():
            self._reader.cancel()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001
                pass
        self.brain.log.record("live.close", reason=reason[:120], turns=self.turns)
        try:
            await self._send({"type": "live_ended", "reason": reason})
        except Exception:  # noqa: BLE001
            pass

    @property
    def closed(self) -> bool:
        return self._closed


async def opener_for(brain: Any, reason: str) -> str:
    """What FRIDAY is told when the laptop opens, so it can speak first with what actually matters right now. Each part is best-effort."""
    now = datetime.now()
    facts = [f"It is {now.strftime('%A %H:%M')}."]

    async def guarded(coro: Awaitable[Any], timeout: float = 2.5) -> Any:
        try:
            return await asyncio.wait_for(coro, timeout)
        except Exception:  # noqa: BLE001
            return None

    snap = await guarded(brain.system.snapshot())
    bat = (snap or {}).get("battery") or {}
    if isinstance(bat, dict) and bat.get("pct") is not None:
        facts.append(f"Battery {bat['pct']}%{' and on the charger' if bat.get('on_ac') else ', not charging'}.")
    addons = getattr(brain, "addons", None)
    for extra in (await addons.gather("greeting", brain)) if addons else []:
        facts += [str(x)[:200] for x in extra if x][:3]
    if brain.autopilot.unread_brief:
        facts.append("An unread brief is ready (offer it, don't read it).")
    when = "first time today" if reason == "start" else "back at the laptop"
    return (f"(System note, not from the user: {brain.agent.address} just opened the laptop; {when}. Speak first: greet them like a friend "
            f"in one short sentence, then at most one or two things that matter right now, in your own words. Then stop and listen. "
            f"Facts: {' '.join(facts)})")
