"""Silent notifications to the owner: a live feed for the phone app, and the Telegram Bot API client.

Telegram is optional. It stays off until a bot token is stored in the Keychain and the owner links their chat with a
one-time code (see telegram_control.py). Only the owner's linked chat ever receives anything; nothing here messages other people.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ..security.actionlog import ActionLog
from ..security.egress import EgressGuard
from ..security.redact import redact
from ..security.vault import Vault

TG_HOST = "api.telegram.org"


def _keychain_token() -> str | None:
    try:
        import keyring

        return keyring.get_password("JARVIS", "telegram-bot-token")
    except Exception:
        return None


class Hub:
    """Fan-out of task events to every connected phone (Server-Sent Events)."""

    def __init__(self) -> None:
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subs.discard(q)

    @property
    def listeners(self) -> int:
        return len(self._subs)

    def publish(self, event: dict[str, Any]) -> None:
        for q in list(self._subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass  # a stuck client misses events; it re-reads the task list when it reconnects


class Telegram:
    def __init__(self, egress: EgressGuard, vault: Vault, log: ActionLog, token: Callable[[], str | None] | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._egress = egress
        self._vault = vault
        self._log = log
        # Looked up at call time (not bound here) so tests can block the real Keychain token.
        self._token = token or (lambda: _keychain_token())
        self._transport = transport  # tests only: a stand-in for the real Telegram API

    # ------------------------------------------------------------------ owner (set by TelegramControl on /link)

    @property
    def chat_id(self) -> int | None:
        c = self._vault.get("telegram_chat_id")
        return int(c) if c is not None else None

    @property
    def owner(self) -> dict[str, Any] | None:
        """{chat, user, device, name} of the one Telegram account FRIDAY obeys, or None."""
        return self._vault.get("telegram_owner")

    def set_owner(self, chat: int, user: int, device: str, name: str) -> None:
        self._vault.set("telegram_owner", {"chat": chat, "user": user, "device": device, "name": name})
        self._vault.set("telegram_chat_id", chat)
        self._log.record("telegram.linked", device=device, name=name)

    def clear_owner(self) -> None:
        self._vault.delete("telegram_owner")
        self._vault.delete("telegram_chat_id")

    def status(self) -> dict[str, Any]:
        o = self.owner
        return {"token": bool(self._token()), "linked": o is not None, "user": o["name"] if o else None}

    # ------------------------------------------------------------------ Bot API

    def _client(self, timeout: float = 40) -> httpx.AsyncClient:
        self._egress.allow(TG_HOST)
        if self._transport is not None:
            return httpx.AsyncClient(transport=self._transport, timeout=timeout)
        return self._egress.client(timeout=timeout)

    async def _call(self, method: str, **params: Any) -> Any:
        tok = self._token()
        if not tok:
            raise RuntimeError("no Telegram bot token stored (npm run brain:telegram -- token)")
        async with self._client(timeout=float(params.get("timeout", 0)) + 15) as c:
            r = await c.post(f"https://{TG_HOST}/bot{tok}/{method}", json=params)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram refused {method}: {str(data.get('description', r.status_code))[:120]}")
        return data["result"]

    @property
    def configured(self) -> bool:
        return bool(self._token())

    async def me(self) -> dict[str, Any]:
        return dict(await self._call("getMe"))

    async def updates(self, offset: int, timeout: int = 25) -> list[dict[str, Any]]:
        return list(await self._call("getUpdates", offset=offset, timeout=timeout, allowed_updates=["message", "callback_query"]))

    async def send(self, text: str, buttons: list[list[tuple[str, str]]] | None = None, reply_to: int | None = None, chat: int | None = None) -> dict[str, Any]:
        """Send to the owner's chat (or `chat`). Never raises: failures are returned and logged, not hidden."""
        chat = chat if chat is not None else self.chat_id
        if chat is None:
            return {"ok": False, "error": "Telegram is not linked"}
        params: dict[str, Any] = {"chat_id": chat, "text": redact(text).text[:3900], "disable_web_page_preview": True}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]}
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        try:
            res = await self._call("sendMessage", **params)
        except Exception as e:
            self._log.record("telegram.send_failed", error=str(e)[:160])
            return {"ok": False, "error": str(e)[:160]}
        self._log.record("telegram.sent", message_id=res.get("message_id"))
        return {"ok": True, "message_id": res.get("message_id")}

    async def send_voice(self, ogg: bytes, caption: str = "", reply_to: int | None = None, chat: int | None = None) -> dict[str, Any]:
        """Send an OGG/Opus voice note to the owner's chat. Never raises: failures are returned and logged."""
        chat = chat if chat is not None else self.chat_id
        tok = self._token()
        if chat is None or not tok:
            return {"ok": False, "error": "Telegram is not linked"}
        data: dict[str, Any] = {"chat_id": str(chat)}
        if caption:
            data["caption"] = redact(caption).text[:900]
        if reply_to:
            data["reply_parameters"] = json.dumps({"message_id": reply_to, "allow_sending_without_reply": True})
        try:
            async with self._client(timeout=60) as c:
                r = await c.post(f"https://{TG_HOST}/bot{tok}/sendVoice", data=data, files={"voice": ("jarvis.ogg", ogg, "audio/ogg")})
            body = r.json()
            if not body.get("ok"):
                raise RuntimeError(str(body.get("description", r.status_code))[:120])
        except Exception as e:
            self._log.record("telegram.voice_failed", error=str(e)[:160])
            return {"ok": False, "error": str(e)[:160]}
        self._log.record("telegram.voice_sent", message_id=body["result"].get("message_id"))
        return {"ok": True, "message_id": body["result"].get("message_id")}

    async def edit(self, message_id: int, text: str, buttons: list[list[tuple[str, str]]] | None = None) -> bool:
        chat = self.chat_id
        if chat is None:
            return False
        params: dict[str, Any] = {"chat_id": chat, "message_id": message_id, "text": redact(text).text[:3900], "disable_web_page_preview": True,
                                  "reply_markup": {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons or []]}}
        try:
            await self._call("editMessageText", **params)
            return True
        except Exception as e:
            if "not modified" not in str(e) and "not found" not in str(e):  # a finished task's message was already removed
                self._log.record("telegram.edit_failed", error=str(e)[:160])
            return False

    async def delete(self, message_id: int) -> bool:
        chat = self.chat_id
        if chat is None:
            return False
        try:
            await self._call("deleteMessage", chat_id=chat, message_id=message_id)
            return True
        except Exception:
            return False

    async def answer(self, callback_id: str, text: str = "") -> None:
        try:
            await self._call("answerCallbackQuery", callback_query_id=callback_id, text=text[:180])
        except Exception:
            pass  # the button just stops spinning a little later

    async def download(self, file_id: str, dest: Path, max_bytes: int = 20_000_000) -> Path:
        info = await self._call("getFile", file_id=file_id)
        if int(info.get("file_size") or 0) > max_bytes:
            raise ValueError("that file is too large")
        tok = self._token()
        async with self._client(timeout=60) as c:
            r = await c.get(f"https://{TG_HOST}/file/bot{tok}/{info['file_path']}")
        r.raise_for_status()
        dest.write_bytes(r.content[:max_bytes])
        return dest


_ICON = {"COMPLETED": "✓", "FAILED": "✗", "CANCELLED": "–", "NEEDS_USER": "!", "WAITING_FOR_APPROVAL": "?"}


def alert_text(t: dict[str, Any]) -> str:
    st = t["state"]
    head = {
        "COMPLETED": "Done" if t.get("outcome") == "verified" else f"Finished ({t.get('outcome', '').replace('_', ' ')})",
        "FAILED": "Failed",
        "CANCELLED": "Cancelled",
        "NEEDS_USER": "Needs you",
        "WAITING_FOR_APPROVAL": "Needs your approval",
    }.get(st, st)
    body = [f"{_ICON.get(st, '')} {head}: {t['text'][:200]}"]
    if st == "WAITING_FOR_APPROVAL" and t.get("approval"):
        a = t["approval"]
        body.append(f"Action: {a['summary']}\n({a['where']}; open the FRIDAY app)")
    if t.get("report"):
        body.append(t["report"][:1500])
    if t.get("reply"):
        body.append(f"FRIDAY: {t['reply'][:600]}")
    body.append(f"task {t['id']}")
    return "\n\n".join(body)


class Notifier:
    """Decides what reaches the owner: every change goes to the live feed, only results and approvals go to Telegram."""

    def __init__(self, hub: Hub, telegram: Telegram | None, handled: Callable[[dict[str, Any]], bool] = lambda _t: False, alerts: Callable[[], bool] = lambda: True) -> None:
        self.hub = hub
        self.telegram = telegram
        #: The owner's switch for Telegram alerts about tasks (commands sent from Telegram always get their reply).
        self._alerts = alerts
        #: True for tasks whose updates another channel already delivers (commands sent from Telegram reply in their own thread).
        self._handled = handled
        self._sent: set[tuple[str, str]] = set()  # (task, state): one alert per state, never repeats

    def task_event(self, t: dict[str, Any]) -> None:
        self.hub.publish({"type": "task", "task": t})
        if self._handled(t):
            return
        st = t["state"]
        if st not in ("COMPLETED", "FAILED", "NEEDS_USER", "WAITING_FOR_APPROVAL"):
            return
        key = (t["id"], st + (t["approval"]["id"] if st == "WAITING_FOR_APPROVAL" and t.get("approval") else ""))
        if key in self._sent:
            return
        self._sent.add(key)
        if self._alerts() and self.telegram is not None and self.telegram.chat_id is not None:
            asyncio.ensure_future(self.telegram.send(alert_text(t)))
