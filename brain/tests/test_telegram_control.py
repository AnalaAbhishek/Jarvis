"""Telegram as the command channel. Test doubles: FakeBot stands in for api.telegram.org (httpx.MockTransport),
ScriptedModel for the LLM, `t_*` tools for laptop actions and a fake transcriber for Apple speech recognition."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from jarvis_brain.llm.base import ToolCall, Turn
from jarvis_brain.remote.notify import Telegram
from jarvis_brain.remote.telegram_control import TelegramControl
from jarvis_brain.security.tiers import Tier, ToolSpec

OWNER_CHAT, OWNER_USER, STRANGER = 4242, 77, 999


class ScriptedModel:
    name = "scripted-test-double"
    cloud = False

    def __init__(self, *turns: Turn) -> None:
        self.turns = list(turns)

    async def chat(self, system: str, messages: list[dict[str, Any]], tools: Any) -> Turn:
        return self.turns.pop(0) if self.turns else Turn(text="Finished.")


def call(name: str, **args: Any) -> Turn:
    return Turn(tool_calls=[ToolCall(id=f"c_{name}", name=name, args=args)])


class FakeBot:
    """Records what JARVIS sends to Telegram."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.deleted: list[int] = []
        self.answers: list[dict[str, Any]] = []
        self._id = 100

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.startswith("/file/"):
            return httpx.Response(200, content=b"OggS-fake-voice")
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content or b"{}")
        ok = lambda r: httpx.Response(200, json={"ok": True, "result": r})  # noqa: E731
        if method == "getMe":
            return ok({"username": "jarvis_test_bot"})
        if method == "sendMessage":
            self._id += 1
            self.sent.append(body | {"message_id": self._id})
            return ok({"message_id": self._id})
        if method == "editMessageText":
            self.edits.append(body)
            return ok(True)
        if method == "deleteMessage":
            self.deleted.append(body["message_id"])
            return ok(True)
        if method == "answerCallbackQuery":
            self.answers.append(body)
            return ok(True)
        if method == "getFile":
            return ok({"file_path": "voice/file_1.oga", "file_size": 2000})
        return httpx.Response(404, json={"ok": False, "description": "unknown method"})

    def texts(self) -> list[str]:
        return [m["text"] for m in self.sent]


@pytest.fixture
async def env(make_brain, approve_all, stand_in_tools_cover_everything):
    brain = make_brain(approve_all)
    bot = FakeBot()
    heard: dict[str, Any] = {"text": "open chrome and search for cricket scores", "error": None}

    async def transcribe(path: Path) -> str:
        assert path.read_bytes().startswith(b"OggS")
        if heard["error"]:
            raise RuntimeError(heard["error"])
        return heard["text"]

    tg = Telegram(brain.egress, brain.vault, brain.log, token=lambda: "123:abc", transport=httpx.MockTransport(bot.handler))
    ctl = TelegramControl(brain, tg, transcribe=transcribe)
    brain.telegram, brain.telegram_control = tg, ctl  # the task engine reports to brain.telegram_control
    brain.notifier.telegram = tg
    ran: list[str] = []
    obj = {"type": "object", "properties": {"x": {"type": "string"}}}

    async def verified(x: str = "") -> dict[str, Any]:
        ran.append(f"verified:{x}")
        return {"verified": True, "evidence": f"saw {x}"}

    async def plain(x: str = "") -> str:
        ran.append(f"confirm:{x}")
        return "did it"

    brain.registry.register(ToolSpec("t_verified", Tier.FREE, "test", lambda a: f"Verified action {a.get('x')}", None, obj, verified))
    brain.registry.register(ToolSpec("t_confirm", Tier.CONFIRM, "test", lambda a: f"Quit {a.get('x')}", None, obj, plain))
    return brain, bot, ctl, ran, heard


_uid = [1000]


def msg(text: str = "", *, user: int = OWNER_USER, chat: int = OWNER_CHAT, voice: bool = False, update_id: int | None = None) -> dict[str, Any]:
    _uid[0] += 1
    m: dict[str, Any] = {"message_id": _uid[0], "chat": {"id": chat, "type": "private"}, "from": {"id": user, "username": "owner"}}
    if voice:
        m["voice"] = {"file_id": "voice-1", "duration": 4}
    else:
        m["text"] = text
    return {"update_id": update_id or _uid[0], "message": m}


def button(data: str, *, user: int = OWNER_USER, mid: int = 1) -> dict[str, Any]:
    _uid[0] += 1
    return {"update_id": _uid[0], "callback_query": {"id": f"cb{_uid[0]}", "from": {"id": user}, "data": data,
                                                      "message": {"message_id": mid, "chat": {"id": OWNER_CHAT}, "text": ""}}}


async def link(brain, ctl, bot) -> None:
    code, _ = brain.devices.new_code()
    await ctl.handle(msg(f"/link {code}"))
    assert "Linked" in bot.sent[-1]["text"]


async def until(cond, timeout: float = 3.0) -> None:
    end = asyncio.get_running_loop().time() + timeout
    while not cond():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


async def test_unlinked_bot_obeys_nobody_and_wrong_codes_fail(env):
    brain, bot, ctl, ran, _ = env
    await ctl.handle(msg("/start"))
    assert "isn't linked" in bot.sent[-1]["text"]
    await ctl.handle(msg("open safari"))
    assert brain.tasks.list() == [] and len(bot.sent) == 1
    brain.devices.new_code()
    await ctl.handle(msg("/link WRON-GCOD"))
    assert "Not linked" in bot.sent[-1]["text"] and brain.telegram.owner is None


async def test_only_the_linked_account_is_obeyed(env):
    brain, bot, ctl, ran, _ = env
    await link(brain, ctl, bot)
    n = len(bot.sent)
    await ctl.handle(msg("quit chrome", user=STRANGER, chat=STRANGER))
    await ctl.handle(msg("quit chrome", user=STRANGER))  # right chat id, wrong person
    assert brain.tasks.list() == [] and len(bot.sent) == n  # strangers get no reply at all
    assert any(d.name == "Telegram @owner" for d in brain.devices.list())


async def test_command_runs_and_reports_from_evidence(env):
    brain, bot, ctl, ran, _ = env
    await link(brain, ctl, bot)
    brain.agent.provider = ScriptedModel(call("t_verified", x="the search page"), Turn(text="Opened it, sir."))
    m = msg("open chrome and search for ai agents")
    await ctl.handle(m)
    working = next(s for s in bot.sent if s["text"].startswith(("⏳", "🧠", "⚙️")))
    assert working["reply_markup"]["inline_keyboard"][0][0]["text"] == "Cancel"
    await until(lambda: any(s["text"].startswith("✓ Done · verified") for s in bot.sent))
    final = bot.sent[-1]
    assert "saw the search page" in final["text"] and "FRIDAY: Opened it, sir." in final["text"]
    assert final["reply_parameters"]["message_id"] == m["message"]["message_id"]
    assert working["message_id"] in bot.deleted  # one result message per command, no leftover "working…"
    assert ran == ["verified:the search page"]


async def test_the_same_telegram_message_never_runs_twice(env):
    brain, bot, ctl, ran, _ = env
    await link(brain, ctl, bot)
    brain.agent.provider = ScriptedModel(call("t_verified", x="once"), Turn(text="ok"))
    u = msg("open chrome", update_id=555)
    await ctl.handle(u)
    await ctl.handle(u)
    await until(lambda: any(s["text"].startswith("✓ Done") for s in bot.sent))
    assert ran == ["verified:once"] and len(brain.tasks.list()) == 1


async def test_approve_button_runs_the_action(env):
    brain, bot, ctl, ran, _ = env
    await link(brain, ctl, bot)
    brain.agent.provider = ScriptedModel(call("t_confirm", x="Safari"), Turn(text="Quit."))
    await ctl.handle(msg("quit safari"))
    await until(lambda: any("Approve this?" in s["text"] for s in bot.sent))
    ask = next(s for s in bot.sent if "Approve this?" in s["text"])
    assert "Quit Safari" in ask["text"] and ran == []
    data = ask["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert data.startswith("ap:")
    await ctl.handle(button(data, mid=ask["message_id"]))
    await until(lambda: any(s["text"].startswith("✓ Done") for s in bot.sent))
    assert ran == ["confirm:Safari"]
    assert any(e["message_id"] == ask["message_id"] and e["text"].startswith("✓ Approved") for e in bot.edits)
    assert not any(e["message_id"] == ask["message_id"] and "on the Mac" in e["text"] for e in bot.edits)


async def test_reject_button_means_it_never_runs(env):
    brain, bot, ctl, ran, _ = env
    await link(brain, ctl, bot)
    brain.agent.provider = ScriptedModel(call("t_confirm", x="Safari"), Turn(text="Quit!"))
    await ctl.handle(msg("quit safari"))
    await until(lambda: any("Approve this?" in s["text"] for s in bot.sent))
    ask = next(s for s in bot.sent if "Approve this?" in s["text"])
    reject = ask["reply_markup"]["inline_keyboard"][0][1]["callback_data"]
    await ctl.handle(button(reject, mid=ask["message_id"]))
    await until(lambda: any(s["text"].startswith("✗ Failed") for s in bot.sent))
    assert ran == []
    assert any(e["message_id"] == ask["message_id"] and e["text"].startswith("✗ Rejected") for e in bot.edits)


async def test_strangers_cannot_press_the_buttons(env):
    brain, bot, ctl, ran, _ = env
    await link(brain, ctl, bot)
    brain.agent.provider = ScriptedModel(call("t_confirm", x="Safari"), Turn(text="Quit."))
    await ctl.handle(msg("quit safari"))
    await until(lambda: any("Approve this?" in s["text"] for s in bot.sent))
    ask = next(s for s in bot.sent if "Approve this?" in s["text"])
    await ctl.handle(button(ask["reply_markup"]["inline_keyboard"][0][0]["callback_data"], user=STRANGER))
    assert bot.answers[-1]["text"] == "Not allowed." and ran == []
    assert brain.tasks.pending_approvals()  # still waiting for the real owner
    t = brain.tasks.list()[0]
    await brain.tasks.cancel(t.id)


async def test_stop_suspends_and_commands_are_refused(env):
    brain, bot, ctl, ran, _ = env
    await link(brain, ctl, bot)
    await ctl.handle(msg("/stop"))
    assert "Emergency stop" in bot.sent[-1]["text"] and brain.devices.suspended
    await ctl.handle(msg("open chrome"))
    assert bot.sent[-1]["text"].startswith("✗ Not run") and "suspended" in bot.sent[-1]["text"]
    assert ran == []


async def test_revoking_the_device_cuts_telegram_off(env):
    brain, bot, ctl, ran, _ = env
    await link(brain, ctl, bot)
    brain.devices.revoke(brain.telegram.owner["device"])
    n = len(bot.sent)
    await ctl.handle(msg("open chrome"))
    assert brain.tasks.list() == [] and len(bot.sent) == n


async def test_voice_note_is_transcribed_shown_and_run(env):
    brain, bot, ctl, ran, heard = env
    await link(brain, ctl, bot)
    brain.agent.provider = ScriptedModel(call("t_verified", x="scores"), Turn(text="Done."))
    await ctl.handle(msg(voice=True))
    assert any(s["text"] == "🎙 “open chrome and search for cricket scores”" for s in bot.sent)
    await until(lambda: any(s["text"].startswith("✓ Done") for s in bot.sent))
    assert brain.tasks.list()[0].text == "open chrome and search for cricket scores"


async def test_failed_transcription_runs_nothing(env):
    brain, bot, ctl, ran, heard = env
    await link(brain, ctl, bot)
    heard["error"] = "Speech Recognition permission not granted"
    await ctl.handle(msg(voice=True))
    assert "Couldn't understand" in bot.sent[-1]["text"] and brain.tasks.list() == []


async def test_status_and_help(env):
    brain, bot, ctl, ran, _ = env
    await link(brain, ctl, bot)
    await ctl.handle(msg("/status"))
    assert "Remote control: active" in bot.sent[-1]["text"]
    await ctl.handle(msg("/whatever"))
    assert "/stop" in bot.sent[-1]["text"]
