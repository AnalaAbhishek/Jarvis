"""Control FRIDAY from Telegram: text or voice notes in, silent text results out.

The brain long-polls the Bot API (outbound HTTPS only; no port is opened on this Mac). Exactly one Telegram account is obeyed:
the one that sent `/link <code>` with a code printed on the Mac (`npm run brain:telegram -- link`). Anyone else is ignored.
Commands become tasks in the task engine, so the same policy, approvals, kill switch and action log apply.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..paths import data_dir
from .devices import PairingError
from .notify import Telegram
from .tasks import TERMINAL, S

if TYPE_CHECKING:
    from ..brain import Brain

ROOT = Path(__file__).resolve().parents[4]
MAX_VOICE_SECONDS = 120
HELP = (
    "FRIDAY: send me what to do, as text or a voice note.\n"
    "Examples: \"open chrome and search for the weather in Hyderabad\", \"quit Safari\", \"what's on my calendar today?\"\n\n"
    "/status  what the Mac is doing\n"
    "/tasks   recent tasks\n"
    "/cancel  cancel everything still running\n"
    "/voice   on or off: FRIDAY also sends its results as voice notes\n"
    "/stop    emergency stop (resume only on the Mac)\n"
    "/help    this message\n\n"
    "Risky actions ask you first with Approve / Reject buttons. Touch ID actions need you at the Mac."
)
_LABEL = {
    S.QUEUED: "⏳ Queued", S.PLANNING: "🧠 Thinking", S.RUNNING: "⚙️ Working", S.WAITING_FOR_APPROVAL: "✋ Waiting for your approval",
    S.VERIFYING: "🔎 Checking", S.COMPLETED: "✓ Done", S.FAILED: "✗ Failed", S.CANCELLED: "– Cancelled", S.NEEDS_USER: "! Needs you",
}
_OUTCOME = {"verified": "✓ Done · verified", "ok": "✓ Done", "unverified": "? Done · not confirmed", "partial": "◐ Partly done", "answer_only": "💬 Answer"}

Transcriber = Callable[[Path], Awaitable[str]]


def _ffmpeg() -> str | None:
    # The app starts the brain without Homebrew on PATH, so look in the usual places too.
    return shutil.which("ffmpeg") or next((p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg") if os.path.exists(p)), None)


async def transcribe_file(path: Path) -> str:
    """Telegram voice note (OGG/Opus) -> WAV (ffmpeg) -> text (Apple speech recognition, on this Mac). Raises RuntimeError."""
    if os.name == "nt":
        raise RuntimeError("voice notes can't be transcribed on Windows yet: send it as text")
    ff = _ffmpeg()
    if ff is None:
        raise RuntimeError("ffmpeg is not installed (brew install ffmpeg)")
    helper = Path(os.environ.get("JARVIS_TRANSCRIBE", ROOT / "bin" / "jarvis-transcribe"))
    if not helper.exists():
        raise RuntimeError("the transcriber is not built (npm run build:native)")
    wav = path.with_suffix(".wav")
    proc = await asyncio.create_subprocess_exec(ff, "-loglevel", "error", "-y", "-i", str(path), "-ar", "16000", "-ac", "1", str(wav),
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, err = await asyncio.wait_for(proc.communicate(), 60)
    if proc.returncode != 0:
        raise RuntimeError(f"could not read the audio: {err.decode(errors='replace')[:120]}")
    proc = await asyncio.create_subprocess_exec(str(helper), str(wav), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, _ = await asyncio.wait_for(proc.communicate(), 100)
    try:
        res = json.loads(out.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(f"the transcriber failed (exit {proc.returncode})") from None
    if not res.get("ok"):
        raise RuntimeError(str(res.get("error", "transcription failed")))
    return str(res.get("text", "")).strip()


class TelegramControl:
    def __init__(self, brain: Brain, tg: Telegram, transcribe: Transcriber = transcribe_file, poll_timeout: int = 25) -> None:
        self._b = brain
        self._tg = tg
        self._transcribe = transcribe
        self._poll_timeout = poll_timeout
        self._working: dict[str, int] = {}  # task id -> "working…" message (deleted when the result is sent)
        self._asked: dict[str, int] = {}  # task id -> the command message to reply to
        self._approvals: dict[str, dict[str, Any]] = {}  # task id -> {pid, summary, mid (0 until sent), open}
        self._shown: dict[str, str] = {}  # task id -> last text shown in its working message
        self._done: set[str] = set()
        self._answering: set[str] = set()  # approval ids being answered by a button tap right now
        self._stopping = False
        self._bg: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ who is obeyed

    def _owner(self) -> dict[str, Any] | None:
        o = self._tg.owner
        if o is None:
            return None
        if not any(d.id == o["device"] for d in self._b.devices.list()):
            return None  # revoked with `npm run brain:remote -- revoke`
        return o

    def _is_owner(self, chat: int | None, user: int | None) -> bool:
        o = self._owner()
        return o is not None and chat == o["chat"] and user == o["user"]

    def handles(self, t: dict[str, Any]) -> bool:
        """Tasks sent from Telegram are answered in their own thread here, so the generic alert must skip them."""
        o = self._owner()
        return o is not None and t.get("device") == o["device"]

    # ------------------------------------------------------------------ polling loop

    def stop(self) -> None:
        self._stopping = True

    async def run(self) -> None:
        backoff = 5.0
        connected: bool | None = None  # logged on every change, so "is Telegram working?" is answerable from the action log
        while not self._stopping:
            if not self._tg.configured:
                await asyncio.sleep(10)
                continue
            try:
                ups = await self._tg.updates(int(self._b.vault.get("telegram_offset", 0)), self._poll_timeout)
                backoff = 5.0
                if connected is not True:
                    self._b.log.record("telegram.connected")
                    connected = True
            except Exception as e:  # offline, kill switch (network severed), bad token
                if connected is not False:
                    self._b.log.record("telegram.poll_error", error=str(e)[:160])
                    connected = False
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)  # a fixed token or restored network is picked up within 30 s
                continue
            for u in ups:
                # Advance first: a crash while handling never replays a command (submit is idempotent anyway).
                self._b.vault.set("telegram_offset", int(u["update_id"]) + 1)
                try:
                    await self.handle(u)
                except Exception as e:
                    self._b.log.record("telegram.handle_error", error=repr(e)[:200])

    async def handle(self, u: dict[str, Any]) -> None:
        if "callback_query" in u:
            return await self._button(u["callback_query"])
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        frm = msg.get("from") or {}
        if chat.get("type") != "private" or frm.get("is_bot"):
            return
        text = (msg.get("text") or "").strip()
        if text.split(" ", 1)[0] in ("/link", "/link@"):
            return await self._link(int(chat["id"]), frm, text)
        if not self._is_owner(chat.get("id"), frm.get("id")):
            self._b.log.record("telegram.ignored", user=frm.get("id"))
            if self._owner() is None and text.startswith("/start"):
                await self._tg.send("This FRIDAY isn't linked yet. On your Mac run: npm run brain:telegram -- link", chat=int(chat["id"]))
            return
        if text.startswith("/voice"):
            return await self._voice_command(text, int(msg["message_id"]))
        if text.startswith("/"):
            return await self._command(text.split()[0].split("@")[0].lower(), int(msg["message_id"]))
        if msg.get("voice") or msg.get("audio"):
            text = await self._voice(msg)
        if text:
            await self._submit(text, f"tg-{u['update_id']}", int(msg["message_id"]))

    # ------------------------------------------------------------------ linking (one-time code from the Mac)

    async def _link(self, chat: int, frm: dict[str, Any], text: str) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            await self._tg.send("Send /link followed by the code shown on your Mac (npm run brain:telegram -- link).", chat=chat)
            return
        name = "Telegram " + (f"@{frm['username']}" if frm.get("username") else str(frm.get("first_name", "")))
        try:
            dev, _secret = self._b.devices.pair(parts[1], name)  # the secret is unused: Telegram identity is checked instead
        except PairingError as e:
            await self._tg.send(f"Not linked: {e}.", chat=chat)
            return
        old = self._tg.owner
        if old and old["device"] != dev.id:
            self._b.devices.revoke(old["device"])  # one Telegram owner at a time
        self._tg.set_owner(chat, int(frm["id"]), dev.id, name)
        await self._tg.send("✓ Linked. FRIDAY now takes orders from this Telegram account only.\n\n" + HELP, chat=chat)

    async def _voice_command(self, text: str, reply_to: int) -> None:
        arg = (text.split() + [""])[1].lower()
        v = self._b.voice
        if not v.available:
            return await self._tg.send("Voice is off: no Fish Audio key is stored. On the Mac run: npm run brain:voice -- key", reply_to=reply_to)
        if arg in ("on", "off"):
            v.set_enabled(arg == "on")
        await self._tg.send(f"Voice: {v.status()}.", reply_to=reply_to)

    # ------------------------------------------------------------------ commands

    async def _command(self, cmd: str, reply_to: int) -> None:
        tasks = self._b.tasks
        if cmd == "/status":
            prov = self._b.agent.provider
            running = [t for t in tasks.list(20) if t.state not in TERMINAL]
            lines = [
                f"Model: {prov.name if prov else 'none (start Ollama or add a Claude key)'}",
                "Kill switch: ACTIVE" if self._b.kill.active else "Kill switch: off",
                "Remote control: SUSPENDED (resume on the Mac)" if self._b.devices.suspended else "Remote control: active",
                f"Running: {len(running)}" + "".join(f"\n • {t.text[:60]} ({t.state.value.lower()})" for t in running),
            ]
            await self._tg.send("\n".join(lines), reply_to=reply_to)
        elif cmd == "/tasks":
            items = tasks.list(8)
            await self._tg.send("\n".join(f"{_label(t.public())}: {t.text[:70]}" for t in items) or "No tasks yet.", reply_to=reply_to)
        elif cmd == "/cancel":
            n = 0
            for t in tasks.list(30):
                if t.state not in TERMINAL and await tasks.cancel(t.id):
                    n += 1
            await self._tg.send(f"Cancelling {n} task(s)." if n else "Nothing is running.", reply_to=reply_to)
        elif cmd == "/stop":
            tasks.stop_all("emergency stop from Telegram")
            await self._tg.send("■ Emergency stop: every task cancelled and remote control suspended.\nResume on the Mac: npm run brain:remote -- resume", reply_to=reply_to)
        else:
            await self._tg.send(HELP, reply_to=reply_to)

    # ------------------------------------------------------------------ voice notes

    async def _voice(self, msg: dict[str, Any]) -> str:
        v = msg.get("voice") or msg.get("audio") or {}
        reply_to = int(msg["message_id"])
        if int(v.get("duration") or 0) > MAX_VOICE_SECONDS:
            await self._tg.send(f"That voice note is over {MAX_VOICE_SECONDS // 60} minutes; please keep commands short.", reply_to=reply_to)
            return ""
        tmp = Path(tempfile.mkdtemp(prefix="voice-", dir=data_dir()))  # private folder, deleted right after
        try:
            src = await self._tg.download(str(v["file_id"]), tmp / "note.ogg")
            text = await self._transcribe(src)
        except Exception as e:
            await self._tg.send(f"✗ Couldn't understand that voice note: {str(e)[:200]}", reply_to=reply_to)
            return ""
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if not text:
            await self._tg.send("I heard nothing I could turn into words. Try again, or type it.", reply_to=reply_to)
            return ""
        await self._tg.send(f"🎙 “{text}”", reply_to=reply_to)
        return text

    # ------------------------------------------------------------------ tasks

    async def _submit(self, text: str, request_id: str, reply_to: int) -> None:
        o = self._owner()
        if o is None:
            return
        try:
            t, created = self._b.tasks.submit(o["device"], text, request_id)
        except (PermissionError, OverflowError) as e:
            await self._tg.send(f"✗ Not run: {e}", reply_to=reply_to)
            return
        if not created:
            return  # the same Telegram message delivered twice
        self._asked[t.id] = reply_to
        if t.id in self._done:
            return
        shown = _working_text(t.public())
        res = await self._tg.send(shown, buttons=[[("Cancel", f"cx:{t.id}")]], reply_to=reply_to)
        if res.get("ok"):
            self._working[t.id] = int(res["message_id"])
            self._shown[t.id] = shown
            latest = self._b.tasks.get(t.id)
            if latest is not None:
                self.on_task(latest.public())  # catch up on anything that happened while we were sending

    def on_task(self, t: dict[str, Any]) -> None:
        """Task engine callback (in the event loop). Updates the task's Telegram thread."""
        if not self.handles(t):
            return
        tid, st = t["id"], S(t["state"])
        if st in TERMINAL:
            if tid not in self._done:
                self._done.add(tid)
                asyncio.ensure_future(self._finish(t))
            return
        ap = self._approvals.get(tid)
        if st is S.WAITING_FOR_APPROVAL and t.get("approval") and (ap is None or ap["pid"] != t["approval"]["id"]):
            self._approvals[tid] = {"pid": t["approval"]["id"], "summary": t["approval"]["summary"], "mid": 0, "open": True}
            asyncio.ensure_future(self._ask(t))
        elif st is not S.WAITING_FOR_APPROVAL and ap is not None and ap["open"] and ap["pid"] not in self._answering:
            asyncio.ensure_future(self._close_approval(tid, "Answered on the Mac."))
        mid = self._working.get(tid)
        shown = _working_text(t)
        if mid and self._shown.get(tid) != shown:
            self._shown[tid] = shown
            asyncio.ensure_future(self._tg.edit(mid, shown, [[("Cancel", f"cx:{tid}")]]))

    async def _ask(self, t: dict[str, Any]) -> None:
        a = t["approval"]
        if a["tier"] == "CONFIRM":
            text = f"✋ Approve this?\n\n{a['summary']}\n\n(for: “{t['text'][:120]}”)"
            buttons = [[("✓ Approve", f"ap:{a['id']}"), ("✗ Reject", f"rj:{a['id']}")]]
        else:
            text = f"🔒 This needs Touch ID on the Mac:\n\n{a['summary']}\n\nApprove it at the Mac, or reject it here."
            buttons = [[("✗ Reject", f"rj:{a['id']}")]]
        res = await self._tg.send(text, buttons=buttons, reply_to=self._asked.get(t["id"]))
        ap = self._approvals.get(t["id"])
        if res.get("ok") and ap is not None and ap["pid"] == a["id"]:
            ap["mid"] = int(res["message_id"])
            if not ap["open"]:  # answered elsewhere while this was being sent
                await self._tg.edit(ap["mid"], f"{ap.get('note', 'No longer pending.')}\n\n{ap['summary']}")

    async def _close_approval(self, tid: str, note: str) -> None:
        """Replace the approval prompt (and its buttons) with how it ended. Each prompt is closed once."""
        ap = self._approvals.get(tid)
        if ap is None or not ap["open"]:
            return
        ap["open"], ap["note"] = False, note
        if ap["mid"]:
            await self._tg.edit(ap["mid"], f"{note}\n\n{ap['summary']}")

    async def _finish(self, t: dict[str, Any]) -> None:
        mid = self._working.pop(t["id"], None)
        if mid and not await self._tg.delete(mid):
            await self._tg.edit(mid, _label(t))
        ap = self._approvals.get(t["id"])
        if ap is not None and ap["pid"] not in self._answering:
            await self._close_approval(t["id"], "No longer pending.")
            self._approvals.pop(t["id"], None)
        body = [f"{_label(t)}"]
        if t.get("report"):
            body.append(t["report"][:2500])
        if t.get("reply"):
            body.append(f"FRIDAY: {t['reply'][:1200]}")
        reply_to = self._asked.pop(t["id"], None)
        await self._tg.send("\n\n".join(body), reply_to=reply_to)
        self._shown.pop(t["id"], None)
        if self._b.voice.enabled:
            # Not awaited: a slow voice must never delay the text result that was just sent.
            task = asyncio.create_task(self._speak(f"{_label(t)}. {t.get('reply') or t.get('report') or ''}", reply_to))
            self._bg.add(task)
            task.add_done_callback(self._bg.discard)

    async def _speak(self, text: str, reply_to: int | None) -> None:
        note = await self._b.voice.voice_note(text)
        if note is not None:
            await self._tg.send_voice(note[0], reply_to=reply_to)

    # ------------------------------------------------------------------ buttons

    async def _button(self, cq: dict[str, Any]) -> None:
        frm = cq.get("from") or {}
        chat = ((cq.get("message") or {}).get("chat") or {}).get("id")
        if not self._is_owner(chat, frm.get("id")):
            self._b.log.record("telegram.ignored", user=frm.get("id"), kind="button")
            await self._tg.answer(str(cq.get("id")), "Not allowed.")
            return
        data = str(cq.get("data") or "")
        kind, _, ref = data.partition(":")
        mid = (cq.get("message") or {}).get("message_id")
        if kind in ("ap", "rj"):
            # The task resumes (or ends) as soon as the answer lands; until this prompt is updated here, its other
            # listeners must not overwrite it with "answered on the Mac" / "no longer pending".
            self._answering.add(ref)
            try:
                res = await self._b.tasks.resolve_approval(ref, kind == "ap")
                self._b.log.record("telegram.approval", approval=ref, approve=kind == "ap", result=res)
                note = {"approved": "✓ Approved", "rejected": "✗ Rejected", "needs_laptop": "🔒 Needs Touch ID at the Mac", "unknown": "No longer pending"}[res]
                await self._tg.answer(str(cq["id"]), note)
                if res != "needs_laptop":
                    tid = next((k for k, v in self._approvals.items() if v["pid"] == ref), None)
                    if tid is not None:
                        await self._close_approval(tid, note)
                    elif mid:
                        await self._tg.edit(int(mid), note)
            finally:
                self._answering.discard(ref)
        elif kind == "cx":
            ok = await self._b.tasks.cancel(ref)
            await self._tg.answer(str(cq["id"]), "Cancelling…" if ok else "Already finished.")
        else:
            await self._tg.answer(str(cq.get("id")), "")


def _label(t: dict[str, Any]) -> str:
    st = S(t["state"])
    if st is S.COMPLETED and t.get("outcome") in _OUTCOME:
        return _OUTCOME[t["outcome"]]
    return _LABEL.get(st, st.value)


def _working_text(t: dict[str, Any]) -> str:
    return f"{_label(t)}\n{t['text'][:300]}"
