from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from jarvis_brain.brain import Brain
from jarvis_brain.llm.base import Turn
from jarvis_brain.voice import clean_for_speech, trim_sentences
from tests.conftest import KEY

run = asyncio.run


def make_brain(tmp_path, monkeypatch, key="fish_test_key_1234567890", handler=None):
    b = Brain(tmp_path, key_provider=lambda: KEY)
    b.voice._key = lambda: key
    if handler is not None:
        b.voice._transport = httpx.MockTransport(handler)
    return b


class FakeProv:
    cloud = True
    name = "fake"

    def __init__(self, text="Done. Chrome is open on the weather.", boom=False):
        self.text, self.boom, self.seen = text, boom, []

    async def chat(self, system, messages, tools):
        self.seen.append((system, messages, tools))
        if self.boom:
            raise RuntimeError("down")
        return Turn(text=self.text)


def test_clean_for_speech_strips_links_markup_symbols_and_secrets():
    t = clean_for_speech("✓ Done · **verified**\nSee https://example.com/x?a=1 and key sk-ant-abcdefghijklmnopqrstuvwxyz123")  # fake secret for the test; leakcheck: allow
    assert "http" not in t and "*" not in t and "✓" not in t and "sk-ant" not in t and "the link" in t


def test_trim_sentences_cuts_on_a_sentence_end():
    long = "First sentence is here and it is fairly long. " * 10
    out = trim_sentences(long, 100)
    assert out.endswith(".") and len(out) <= 100


def test_short_plain_text_is_spoken_as_is_without_calling_the_model(tmp_path, monkeypatch):
    b = make_brain(tmp_path, monkeypatch)
    b.agent.provider = FakeProv()
    assert run(b.voice.spoken("It is 10:47 PM, sir.")) == "It is 10:47 PM, sir."
    assert b.agent.provider.seen == []


def test_long_text_is_reworded_by_the_model_with_a_no_new_facts_rule(tmp_path, monkeypatch):
    b = make_brain(tmp_path, monkeypatch)
    prov = FakeProv()
    b.agent.provider = prov
    out = run(b.voice.spoken("✓ Done · verified. " + "Opened Chrome and searched for the weather in Hyderabad. " * 8))
    assert out == "Done. Chrome is open on the weather."
    system, msgs, tools = prov.seen[0]
    assert "Never add facts" in system and tools == [] and "sk-" not in msgs[0]["content"]


def test_rewrite_failure_falls_back_to_trimmed_plain_text(tmp_path, monkeypatch):
    b = make_brain(tmp_path, monkeypatch)
    b.agent.provider = FakeProv(boom=True)
    out = run(b.voice.spoken("Opened Chrome and searched the weather. " * 12))
    assert 0 < len(out) <= 221 and "Opened Chrome" in out


def test_synth_request_shape_and_errors(tmp_path, monkeypatch):
    seen = {}

    def ok(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"], seen["model"], seen["body"] = str(req.url), req.headers["authorization"], req.headers["model"], json.loads(req.content)
        return httpx.Response(200, content=b"ID3audio")

    b = make_brain(tmp_path, monkeypatch, handler=ok)
    b.voice.set_voice("voice123")
    assert run(b.voice.synth("Hello sir")) == b"ID3audio"
    assert seen["url"] == "https://api.fish.audio/v1/tts" and seen["auth"] == "Bearer fish_test_key_1234567890"
    assert seen["model"] == "s2.1-pro-free" and seen["body"]["reference_id"] == "voice123" and seen["body"]["format"] == "mp3"
    assert "api.fish.audio" in b.egress._allowed
    for code, word in ((401, "rejected"), (402, "paid credit"), (503, "overloaded")):
        bad = make_brain(tmp_path, monkeypatch, handler=lambda r, c=code: httpx.Response(c, json={"message": "x"}))
        with pytest.raises(RuntimeError, match=word):
            run(bad.voice.synth("hi"))


def test_enabled_needs_a_key_and_respects_mute_and_kill_switch(tmp_path, monkeypatch):
    b = make_brain(tmp_path, monkeypatch, key=None)
    assert not b.voice.available and not b.voice.enabled and "off" in b.voice.status()
    b = make_brain(tmp_path / "x" if False else tmp_path, monkeypatch)
    assert b.voice.enabled
    b.voice.set_enabled(False)
    assert not b.voice.enabled and "muted" in b.voice.status()
    b.voice.set_enabled(True)
    b.voice._blocked = lambda: True
    assert not b.voice.enabled
    assert run(b.voice.speak_here("hello")) is False and run(b.voice.voice_note("hello")) is None


def test_voice_note_is_ogg_from_ffmpeg_and_failures_return_none(tmp_path, monkeypatch):
    b = make_brain(tmp_path, monkeypatch, handler=lambda r: httpx.Response(200, content=b"mp3"))

    async def fake_ogg(mp3):
        assert mp3 == b"mp3"
        return b"OggS"

    b.voice.to_ogg = fake_ogg
    assert run(b.voice.voice_note("Done, sir.")) == (b"OggS", "Done, sir.")
    bad = make_brain(tmp_path, monkeypatch, handler=lambda r: httpx.Response(402, json={}))
    assert run(bad.voice.voice_note("Done, sir.")) is None


def test_telegram_send_voice_uploads_multipart_to_the_owner_only(tmp_path, monkeypatch):
    seen = {}

    def tg(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["ctype"], seen["raw"] = str(req.url), req.headers["content-type"], req.content
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    b = make_brain(tmp_path, monkeypatch)
    b.telegram._token = lambda: "123:abc"
    b.telegram._transport = httpx.MockTransport(tg)
    assert run(b.telegram.send_voice(b"OggS", reply_to=5))["ok"] is False  # not linked: nothing is sent
    b.telegram.set_owner(42, 42, "dev", "Owner")
    res = run(b.telegram.send_voice(b"OggS", caption="Done sk-ant-abcdefghijklmnopqrstuvwxyz123", reply_to=5))  # fake secret for the test; leakcheck: allow
    assert res == {"ok": True, "message_id": 77}
    assert seen["url"].endswith("/bot123:abc/sendVoice") and seen["ctype"].startswith("multipart/form-data")
    assert b"OggS" in seen["raw"] and b'name="chat_id"' in seen["raw"] and b"sk-ant" not in seen["raw"]


def test_finished_task_is_also_sent_as_a_voice_note_and_voice_off_stays_silent(tmp_path, monkeypatch):
    b = make_brain(tmp_path, monkeypatch)
    sent = []

    async def fake_note(text):
        sent.append(text)
        return b"OggS", "words"

    async def fake_send_voice(ogg, caption="", reply_to=None, chat=None):
        sent.append(("voice", ogg, reply_to))
        return {"ok": True}

    async def fake_send(*a, **k):
        return {"ok": True}

    async def fake_delete(mid):
        return True

    b.voice.voice_note = fake_note
    b.telegram.send_voice, b.telegram.send, b.telegram.delete = fake_send_voice, fake_send, fake_delete
    t = {"id": "t_1", "state": "COMPLETED", "outcome": "ok", "report": "✓ opened", "reply": "Chrome is open, sir."}

    async def go():
        b.telegram_control._asked["t_1"] = 9
        await b.telegram_control._finish(t)
        await asyncio.gather(*list(b.telegram_control._bg))

    run(go())
    assert ("voice", b"OggS", 9) in sent and any(isinstance(x, str) and "Chrome is open" in x for x in sent)
    sent.clear()
    b.voice.set_enabled(False)
    run(go())
    assert sent == []


# ---------------------------------------------------------------- self-hearing (echo) protection


def test_echo_matching_only_catches_jarvis_own_words():
    from jarvis_brain.voice import is_echo_of

    spoken = "It is 11 18 PM, sir, and all systems are running."
    assert is_echo_of("it is 11 18 PM sir", spoken)  # the mic caught part of the reply
    assert is_echo_of("all systems are running", spoken)
    assert not is_echo_of("open chrome and search for cats", spoken)
    assert not is_echo_of("what time", spoken)  # too short to judge: let it through
    assert not is_echo_of("", spoken)


def test_speaking_window_and_echo_window_follow_the_clock(tmp_path, monkeypatch):
    b = make_brain(tmp_path, monkeypatch)
    now = [100.0]
    b.voice._now = lambda: now[0]
    assert not b.voice.speaking and not b.voice.is_echo("all systems are running")
    b.voice._spoken_text = "Good evening, sir. All systems are running."
    b.voice._ended = 100.0
    assert b.voice.speaking and b.voice.is_echo("all systems are running")
    now[0] = 102.0  # past the 1.5 s tail: mic and wake word may listen again, but an echo is still recognised
    assert not b.voice.speaking and b.voice.is_echo("all systems are running")
    now[0] = 130.0  # long after: the same words are an ordinary command again
    assert not b.voice.is_echo("all systems are running")


def test_speak_here_announces_start_and_end_even_when_it_fails(tmp_path, monkeypatch):
    events = []
    b = make_brain(tmp_path, monkeypatch, handler=lambda r: httpx.Response(402, json={}))
    b.voice.emit = events.append
    assert run(b.voice.speak_here("Done, sir.")) is False
    assert [e["on"] for e in events] == [True, False] and not b.voice._active
    events.clear()
    b.voice.set_enabled(False)  # muted: still balanced, so the screen app never waits on a voice that is not coming
    assert run(b.voice.speak_here("Done, sir.")) is False
    assert [e["on"] for e in events] == [True, False]


def test_server_marks_replies_as_spoken_and_ignores_the_echo(make_brain, approve_all, monkeypatch):
    from fastapi.testclient import TestClient

    from jarvis_brain.server import create_app

    b = make_brain(approve_all)
    b.agent.provider = FakeProv(text="All systems are running smoothly today, sir.")

    async def keep_fake_provider():  # the server picks a provider from the Keychain at startup: never the real Gemini in tests
        return "fake"

    b.choose_provider = keep_fake_provider
    b.voice._key = lambda: "fish_test_key_1234567890"

    async def fake_synth(text):
        return b"mp3"

    class P:
        async def wait(self):
            return 0

    async def fake_exec(*a, **k):
        return P()

    b.voice.synth = fake_synth
    monkeypatch.setattr("jarvis_brain.voice.asyncio.create_subprocess_exec", fake_exec)
    with TestClient(create_app(b, allowed_hosts={"testserver"})) as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()  # hello
        ws.send_json({"type": "command", "id": 1, "text": "how are things going today"})
        seen = []
        while not (seen and seen[-1].get("type") == "speaking" and seen[-1]["on"] is False):
            m = ws.receive_json()
            if m["type"] in ("response", "speaking"):
                seen.append(m)
        assert seen[0]["type"] == "response" and seen[0]["speaking"] is True  # told before the voice starts
        assert [m["on"] for m in seen[1:]] == [True, False]
        # The microphone now hears the reply and offers it back as a command: it must be dropped, not answered.
        ws.send_json({"type": "command", "id": 2, "text": "all systems are running smoothly today sir"})
        while True:
            m = ws.receive_json()
            if m["type"] == "response":
                break
        assert m["id"] == 2 and m["ignored"] is True and m["text"] == ""
    log = (b.log._path if hasattr(b.log, "_path") else None)
    assert log is None or "echo.ignored" in open(log).read()


# ---------------------------------------------------------------- spoken greeting on wake


def _wake_client(make_brain, approve_all, monkeypatch, enabled=True):
    from fastapi.testclient import TestClient

    from jarvis_brain.server import create_app

    b = make_brain(approve_all)
    b.voice._key = lambda: "fish_test_key_1234567890"
    b.voice.set_enabled(enabled)
    spoken = []

    async def fake_speak(text, fixed=False):
        spoken.append(text)
        return True

    async def keep():
        return "fake"

    b.voice._speak_here = fake_speak
    b.choose_provider = keep
    return b, spoken, TestClient(create_app(b, allowed_hosts={"testserver"}))


def test_wake_speaks_the_greeting_once_and_brackets_it_with_speaking_events(make_brain, approve_all, monkeypatch):
    b, spoken, tc = _wake_client(make_brain, approve_all, monkeypatch)
    events = []
    with tc as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()  # hello
        ws.send_json({"type": "wake", "source": "clap", "text": "Good evening, sir. At your service."})
        while len(events) < 2:
            m = ws.receive_json()
            if m["type"] == "speaking":
                events.append(m["on"])
    assert events == [True, False] and spoken == ["Good evening, sir. At your service."]


def test_wake_is_silent_when_muted_or_greeting_is_missing(make_brain, approve_all, monkeypatch):
    b, spoken, tc = _wake_client(make_brain, approve_all, monkeypatch, enabled=False)
    with tc as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "wake", "source": "clap", "text": "Good evening, sir."})
        ws.send_json({"type": "ping", "t": 1})
        assert ws.receive_json()["type"] == "pong"  # processed in order: the wake before it did nothing audible
    assert spoken == []
    b.voice.set_enabled(True)
    with tc as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "wake", "source": "clap"})  # no greeting text: nothing to say
        ws.send_json({"type": "ping", "t": 2})
        assert ws.receive_json()["type"] == "pong"
    assert spoken == []


# ---------------------------------------------------------------------- speed: saved "right away" lines, pieces, cache


def test_there_are_at_least_five_saved_acknowledgements_and_none_repeats_back_to_back(tmp_path, monkeypatch):
    from jarvis_brain.voice import ACKS

    b = make_brain(tmp_path, monkeypatch)
    assert len(ACKS) >= 5 and all("{a}" in a or a for a in ACKS)
    seen = [b.voice.pick_ack() for _ in range(60)]
    assert len(set(seen)) >= 5, "every saved line gets used"
    assert all(seen[i] not in seen[max(0, i - 2) : i] for i in range(len(seen))), "never the same as either of the last two"
    assert all(x.endswith(".") and "{a}" not in x for x in seen) and sum("sir" in x for x in seen) >= len(seen) // 2  # the address is filled in


def test_split_chunks_puts_the_first_sentence_alone_keeps_order_and_drops_nothing():
    from jarvis_brain.voice import split_chunks

    text = "One is short. " + "Two is a longer sentence that goes on a bit. " * 6 + "Last one here."
    chunks = split_chunks(text)
    assert chunks[0] == "One is short." and 2 <= len(chunks) <= 3
    assert " ".join(chunks) == " ".join(text.split())
    assert split_chunks("Just one sentence") == ["Just one sentence"] and split_chunks("   ") == []


def test_fixed_phrases_are_synthesised_once_then_replayed_from_disk(tmp_path, monkeypatch):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(json.loads(req.content)["text"])
        return httpx.Response(200, content=b"MP3DATA")

    b = make_brain(tmp_path, monkeypatch, handler=handler)
    b.voice._cache_dir = tmp_path / "cache"
    assert run(b.voice.synth("Right away, sir.", cache=True)) == b"MP3DATA"
    assert run(b.voice.synth("Right away, sir.", cache=True)) == b"MP3DATA"
    assert calls == ["Right away, sir."], "the second play came from disk"
    run(b.voice.synth("A reply with private details.", cache=False))
    run(b.voice.synth("A reply with private details.", cache=False))
    assert calls.count("A reply with private details.") == 2, "replies are never cached"
    assert len(list((tmp_path / "cache").iterdir())) == 1


def test_fish_balanced_mode_falls_back_to_normal_once_if_refused(tmp_path, monkeypatch):
    modes = []

    def handler(req: httpx.Request) -> httpx.Response:
        mode = json.loads(req.content)["latency"]
        modes.append(mode)
        return httpx.Response(400, json={"message": "bad latency"}) if mode == "balanced" else httpx.Response(200, content=b"OK")

    b = make_brain(tmp_path, monkeypatch, handler=handler)
    assert run(b.voice.synth("Hello there.")) == b"OK"
    assert run(b.voice.synth("Hello again.")) == b"OK"
    assert modes == ["balanced", "normal", "normal"], "tried once, remembered, did not retry the refused mode"


def test_prewarm_makes_every_acknowledgement_ahead_of_time(tmp_path, monkeypatch):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(json.loads(req.content)["text"])
        return httpx.Response(200, content=b"MP3")

    b = make_brain(tmp_path, monkeypatch, handler=handler)
    b.voice._cache_dir = tmp_path / "cache"
    run(b.voice.prewarm())
    assert sorted(calls) == sorted(b.voice.ack_phrases())
    run(b.voice.prewarm())
    assert len(calls) == len(b.voice.ack_phrases()), "second prewarm costs nothing"


def test_a_long_reply_plays_in_order_and_speech_starts_after_the_first_piece(tmp_path, monkeypatch):
    texts = []

    def handler(req: httpx.Request) -> httpx.Response:
        t = json.loads(req.content)["text"]
        texts.append(t)
        return httpx.Response(200, content=t.encode())

    b = make_brain(tmp_path, monkeypatch, handler=handler)
    played = []

    async def fake_play(mp3):
        played.append(mp3.decode())

    b.voice._play = fake_play
    reply = "First part is here. " + "Then a good deal more is said here. " * 5 + "The end."  # under the length that triggers a model rewrite
    assert run(b.voice.speak_here(reply)) is True
    assert played[0] == "First part is here." and " ".join(played) == " ".join(reply.split())
    assert sorted(texts) == sorted(played)


def test_slow_looking_command_gets_an_instant_acknowledgement_before_the_answer(make_brain, approve_all, monkeypatch):
    from jarvis_brain.agent import likely_slow

    assert likely_slow("open Safari and search for flights") and likely_slow("how is my battery")
    assert not likely_slow("hello") and not likely_slow("thanks")
    b, spoken, tc = _wake_client(make_brain, approve_all, monkeypatch)
    spoken_fixed = []

    async def fake_speak(text, fixed=False):
        spoken_fixed.append((text, fixed))
        return True

    b.voice.speak_here = fake_speak

    async def agent_run(text, now):
        return "Chrome is open."

    b.agent.run = agent_run
    with tc as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "command", "id": "c1", "text": "open chrome"})
        kinds = []
        while "response" not in kinds:
            m = ws.receive_json()
            if m["type"] in ("ack", "response"):
                kinds.append(m["type"])
                if m["type"] == "ack":
                    assert m["id"] == "c1" and m["text"] in b.voice.ack_phrases()
    assert kinds == ["ack", "response"], "acknowledged first, answered second"
    assert any(f and t in b.voice.ack_phrases() for t, f in spoken_fixed), "the acknowledgement was spoken as a fixed, cached phrase"


def test_quick_chat_gets_no_acknowledgement(make_brain, approve_all, monkeypatch):
    b, spoken, tc = _wake_client(make_brain, approve_all, monkeypatch)

    async def agent_run(text, now):
        return "Hello, sir."

    b.agent.run = agent_run
    with tc as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "command", "id": "c2", "text": "hello"})
        seen = []
        while "response" not in seen:
            seen.append(ws.receive_json()["type"])
    assert "ack" not in seen


# ---------------------------------------------------------------------- hearing itself (the echo came back on 24 Nov)


def test_echo_guard_catches_the_recognisers_garbled_versions_of_what_friday_said():
    from jarvis_brain.voice import is_echo_of

    said = "God's Eye View is offline, so I cannot check for recent earthquakes, sir."
    # Real lines the microphone returned from the action log, each of which the word-by-word check let through:
    assert is_echo_of("God iview is off-line so I cannot check for recent earthquake, sir", said)
    assert is_echo_of("God's view is not running at the local address, sir you can start it from the te", "God's Eye View is not running at the local address, sir. You can start it from the terminal.")
    assert is_echo_of("WCAG 2.2 I did nine new success criteria, focusing on mobile accessibility", "WCAG 2.2 added nine new success criteria focusing on mobile accessibility, cognitive disabilities and low vision.")


def test_echo_guard_does_not_swallow_real_commands_that_share_a_few_words():
    from jarvis_brain.voice import is_echo_of

    said = "It is 11:47 in the morning on Tuesday, November 24, 2026, sir."
    for cmd in ["what time is it", "what is my battery", "open Safari and search for cheap flights", "remind me on Tuesday to call the agency", "how is my project going", "Friday what time is it"]:
        assert not is_echo_of(cmd, said), cmd
    assert not is_echo_of("yes", said) and not is_echo_of("ok go", said)  # too short to judge: never ignored


def test_a_year_or_a_time_is_spoken_as_written_not_reworded_by_the_model(tmp_path, monkeypatch):
    b = make_brain(tmp_path, monkeypatch)
    b.agent.provider = FakeProv()
    assert run(b.voice.spoken("It is 11:47 in the morning on Tuesday, November 24, 2026.")) == "It is 11:47 in the morning on Tuesday, November 24, 2026."
    assert b.agent.provider.seen == [], "no model round trip: no seconds lost and no words added"
    assert run(b.voice.spoken("Call 919876543210 now")) != "Call 919876543210 now" or b.agent.provider.seen  # a long number string is still reworded


def test_speaking_stays_on_from_the_acknowledgement_until_the_answer_is_said(make_brain, approve_all, monkeypatch):
    b, spoken, tc = _wake_client(make_brain, approve_all, monkeypatch)

    async def agent_run(text, now):
        await asyncio.sleep(0.2)  # the acknowledgement finishes long before the answer arrives
        return "Chrome is open."

    b.agent.run = agent_run

    async def slow_speak(text, fixed=False):  # not the real speak_here: the real one is what emits the events
        await asyncio.sleep(0.05)
        return True

    b.voice._speak_here = slow_speak
    events = []
    with tc as c, c.websocket_connect(f"/ws?token={b.token}") as ws:
        ws.receive_json()
        ws.send_json({"type": "command", "id": "h1", "text": "open chrome"})
        got_response = False
        while True:
            m = ws.receive_json()
            if m["type"] == "speaking":
                events.append(m["on"])
            if m["type"] == "response":
                got_response = True
            if got_response and events and events[-1] is False:
                break
    assert events[-1] is False and events.count(False) == 1, f"speaking ends once, after the answer; never in the gap before it: {events}"


def test_a_command_is_not_mistaken_for_an_echo_just_because_several_replies_used_its_words(tmp_path, monkeypatch):
    b = make_brain(tmp_path, monkeypatch)
    v = b.voice
    for said in ["It is 10:57 in the morning, sir.", "Battery is at 53 percent and charging, sir.", "You have 122 prospects, with 58 sent."]:
        v._recent_spoken.append(said)
    v._ended = v._now()
    assert not v.is_echo("what time is it") and not v.is_echo("what is my battery") and not v.is_echo("how many are sent")
    assert v.is_echo("battery is at 53 percent and charging sir")
    v._recent_spoken[:] = ["On it, sir.", "It is 11:47 on Tuesday, sir."]
    assert v.is_echo("on it sir it is 11:47 on tuesday sir"), "acknowledgement and answer heard as one sentence"
