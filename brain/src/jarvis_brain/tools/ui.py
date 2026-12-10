"""Operate app controls through the macOS Accessibility API (bin/jarvis-ax): list a window's controls, press buttons, choose menu
items, type into fields. Controls are found by name or @id, never by screen coordinates.

A press only counts as verified when the window visibly changed (title, text or the control's value); otherwise the result says
the press was delivered but nothing observable changed. Clicking, menus and typing ask the user first: a button may be "Send".
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from ..context import asked_to_send
from ..security.tiers import Registry, Tier, ToolSpec
from .builtin import _APP, resolve_app

HELPER = Path(os.environ.get("JARVIS_AX", Path(__file__).resolve().parents[4] / "bin" / "jarvis-ax"))
PERMISSION = ("FRIDAY needs Accessibility permission to operate other apps: System Settings → Privacy & Security → Accessibility → turn on FRIDAY "
              "(after each rebuild of the app, turn it off and on again).")

Runner = Callable[..., Awaitable[dict[str, Any]]]


async def run_helper(*args: str) -> dict[str, Any]:
    if not HELPER.exists():
        raise RuntimeError("the Accessibility helper is not built (npm run build:native)")
    proc = await asyncio.create_subprocess_exec(str(HELPER), *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 20)
    except TimeoutError:
        proc.kill()
        raise RuntimeError("the app did not answer Accessibility requests in time") from None
    try:
        return dict(json.loads(out.decode().strip().splitlines()[-1]))
    except (ValueError, IndexError):
        raise RuntimeError(f"the Accessibility helper failed (exit {proc.returncode})") from None


def _clean(s: str) -> str:
    return s.replace("‎", "").replace("‏", "").strip()


_TEXT_ROLES = {"TextArea", "TextField", "SearchField", "ComboBox"}


def _same(s: str) -> str:
    """Comparable form of typed text: apps auto-capitalise, add spaces or invisible marks."""
    return "".join(_clean(s).lower().split())


class UI:
    def __init__(self, runner: Runner = run_helper) -> None:
        self._run = runner
        self._asked = False

    async def _call(self, *args: str) -> dict[str, Any]:
        r = await self._run(*args)
        if not r.get("ok"):
            if r.get("needsPermission"):
                if not self._asked:  # show macOS's own "allow FRIDAY to control this computer" request, once per run
                    self._asked = True
                    await self._run("trusted", "--prompt")
                raise PermissionError(PERMISSION)
            err = str(r.get("error", "failed"))
            if r.get("options"):
                err += f". Menu items here: {', '.join(r['options'][:25])}"
            raise RuntimeError(err)
        return r

    @staticmethod
    def _app(app: str) -> str:
        if not _APP.match(app):
            raise ValueError("invalid application name")
        try:
            return resolve_app(app)
        except LookupError:
            return app  # running apps that aren't in /Applications (helpers, dev builds) are still found by name

    async def inspect(self, app: str) -> dict[str, Any]:
        r = await self._call("tree", self._app(app))
        els = [f"{e['id']} {e['role']} “{_clean(e.get('title', ''))}”" + (f" = {_clean(e['value'])}" if e.get("value") else "") + (" (disabled)" if e.get("enabled") is False else "")
               for e in r.get("elements", [])][:120]
        text = [_clean(t) for t in r.get("texts", [])][:40]
        # Reading the window is its own evidence: this is what the app reports through Accessibility right now.
        return {"verified": True, "evidence": f"read {len(els)} controls and {len(text)} text items from {r.get('app')}'s window “{r.get('window')}”",
                "app": r.get("app"), "window": r.get("window"), "controls": els, "text": text}

    async def _snapshot(self, app: str) -> tuple[str, list[str]]:
        try:
            r = await self._call("tree", app)
            return str(r.get("window", "")), [_clean(t) for t in r.get("texts", [])]
        except Exception:
            return "", []

    async def click(self, app: str, target: str) -> dict[str, Any]:
        a = self._app(app)
        win0, text0 = await self._snapshot(a)
        r = await self._call("press", a, target)
        win1, text1 = await self._snapshot(a)
        changes = []
        if win1 != win0:
            changes.append(f"window “{win0}” → “{win1 or 'closed'}”")
        if r.get("valueAfter") != r.get("valueBefore"):
            changes.append(f"its value {r.get('valueBefore')!r} → {r.get('valueAfter')!r}")
        new = [t for t in text1 if t not in text0][:5]
        if new:
            changes.append("now showing: " + "; ".join(new))
        what = f"pressed “{_clean(str(r.get('pressed', target)))}” in {a}"
        if changes:
            return {"verified": True, "evidence": f"{what}; " + ", ".join(changes)}
        return {"verified": False, "evidence": f"{what}, but nothing visible changed in the window"}

    async def menu(self, app: str, path: str) -> dict[str, Any]:
        a = self._app(app)
        items = [p.strip() for p in path.replace("→", ">").split(">") if p.strip()]
        if not items:
            raise ValueError("give a menu path like 'File > New Window'")
        win0, _ = await self._snapshot(a)
        await self._call("menu", a, *items)
        win1, _ = await self._snapshot(a)
        chosen = " > ".join(items)
        if win1 != win0:
            return {"verified": True, "evidence": f"chose {chosen} in {a}; window “{win0}” → “{win1}”"}
        return {"verified": False, "evidence": f"chose {chosen} in {a}; the front window did not visibly change"}

    # ------------------------------------------------------------------ typing with the keyboard

    async def ensure_front(self, app: str) -> None:
        """Open the app if needed and bring it to the front; raise if it can't be made frontmost."""
        from .builtin import _run

        for attempt in range(12):
            r = await self._run("activate", app)
            if r.get("ok"):
                return
            if r.get("needsPermission"):
                await self._call("activate", app)  # raises the permission error
            if "not running" in str(r.get("error", "")) and attempt == 0:
                await _run("/usr/bin/open", "-a", app)
            await asyncio.sleep(0.5)
        raise RuntimeError(f"{app} did not come to the front, so nothing was typed")

    async def wait_field(self, app: str, seconds: float = 6.0) -> dict[str, Any]:
        """The focused text box in the app, once there is one (apps that just opened need a moment)."""
        deadline = asyncio.get_running_loop().time() + seconds
        while True:
            r = await self._call("focused", app)
            if r.get("focusedRole") in _TEXT_ROLES:
                return r
            if asyncio.get_running_loop().time() > deadline:
                raise RuntimeError(f"there is no text box selected in {app}, so nothing was typed. Click into the box once, or tell me which field (ui_inspect shows them).")
            await asyncio.sleep(0.5)

    async def type_text(self, app: str, text: str, press_enter: bool = False) -> dict[str, Any]:
        a = self._app(app)
        flat = " ".join(text.replace("\r", "").split("\n")).strip()  # a typed newline is Enter in chat apps: it would send early
        if not flat:
            raise ValueError("nothing to type")
        if len(flat) > 2000:
            raise ValueError("that is more than 2000 characters")
        await self.ensure_front(a)
        field = await self.wait_field(a)
        where = f"the {field.get('focusedLabel') or 'text'} box in {a}"
        r = await self._call("typetext", a, flat)
        value = r.get("focusedValue")
        if value is None:
            return {"verified": False, "evidence": f"typed into {where}, but it can't be read back to confirm" + ("; Enter was NOT pressed" if press_enter else "")}
        if _same(flat) not in _same(value):
            return {"verified": False, "evidence": f"typed into {where}, but it doesn't show the text" + ("; Enter was NOT pressed" if press_enter else "")}
        if not press_enter:
            return {"verified": True, "evidence": f"{where} now contains the text (not sent)"}
        await self._call("key", a, "return")
        cleared = await self.box_cleared(a, flat)
        if cleared:
            return {"verified": True, "evidence": f"typed it into {where} and pressed Enter; the box is now empty (sent)"}
        if cleared is False:
            return {"verified": False, "evidence": f"typed it into {where} and pressed Enter, but the text is still in the box (probably not sent)"}
        return {"verified": False, "evidence": f"typed it into {where} and pressed Enter, but the box couldn't be read afterwards: check {a} before trying again"}

    async def box_cleared(self, app: str, text: str, seconds: float = 3.0) -> bool | None:
        """After Enter: True if the message box no longer holds the text (sent), False if it still does, None if it can't be told.
        Apps update their box a moment after sending, so this watches it for a few seconds. Some apps (WhatsApp) report an empty
        box as having no value at all: that counts as empty, because the same box was readable and held the text just before."""
        deadline = asyncio.get_running_loop().time() + seconds
        state: bool | None = None
        while True:
            r = await self._call("focused", app)
            if r.get("focusedRole") in _TEXT_ROLES:
                v = r.get("focusedValue")
                if v is None or _same(text) not in _same(str(v)):
                    return True
                state = False
            if asyncio.get_running_loop().time() > deadline:
                return state
            await asyncio.sleep(0.4)

    async def key(self, app: str, keys: str) -> dict[str, Any]:
        a = self._app(app)
        await self.ensure_front(a)
        r = await self._call("key", a, keys.strip().lower())
        return {"evidence": f"pressed {keys} in {a}" + (f"; focus is now on {r.get('focusedRole')} “{r.get('focusedLabel', '')}”" if r.get("focusedRole") else "")}

    async def type(self, app: str, target: str, text: str) -> dict[str, Any]:
        a = self._app(app)
        r = await self._call("set", a, target, text)
        back = str(r.get("readBack", ""))
        ok = back == text
        return {"verified": ok, "evidence": f"the field “{_clean(str(r.get('field', target)))}” now reads {back[:80]!r}" + ("" if ok else f" (expected {text[:80]!r})")}


# Pressing these is "a big thing": it sends, pays, deletes, publishes or grants access. Everything else in an app just happens.
_RISKY = re.compile(
    r"\b(send|pay|buy|purchase|place order|order now|checkout|check out|delete|remove|erase|empty trash|move to trash|format|reset|sign out|log out|logout|"
    r"uninstall|submit|post|publish|share|transfer|confirm|approve|authorize|allow|grant|install|subscribe|donate|withdraw|deposit|wire|shut down|restart)\b", re.I)
# Fields FRIDAY never types into, whoever asks: passwords, codes, card numbers, keys.
_SECRET = re.compile(r"password|passcode|passphrase|\bpin\b|cvv|cvc|security code|card number|one-time|\botp\b|2fa|verification code|secret|api key|token", re.I)
_SEND_KEYS = re.compile(r"\b(return|enter)\b", re.I)
_DELETE_KEYS = re.compile(r"\b(delete|backspace)\b", re.I)


def _click_tier(a: dict[str, Any]) -> Tier:
    return Tier.CONFIRM if _RISKY.search(str(a.get("target", ""))) else Tier.FREE


def _menu_tier(a: dict[str, Any]) -> Tier:
    return Tier.CONFIRM if _RISKY.search(str(a.get("path", ""))) else Tier.FREE


def _type_tier(a: dict[str, Any]) -> Tier:
    return Tier.NEVER if _SECRET.search(str(a.get("target", ""))) else Tier.FREE


def _key_tier(a: dict[str, Any]) -> Tier:
    keys = str(a.get("keys", ""))
    if _DELETE_KEYS.search(keys) and re.search(r"cmd|command", keys, re.I):
        return Tier.CONFIRM  # cmd+delete trashes things
    if _SEND_KEYS.search(keys) and not asked_to_send():
        return Tier.CONFIRM  # Return sends a message or submits a form: only without asking when the request itself says to send
    return Tier.FREE


def register_ui(reg: Registry, ui: UI | None = None) -> UI:
    u = ui or UI()
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    s = {"type": "string"}
    reg.register(ToolSpec("ui_inspect", Tier.FREE,
                          "List the buttons, fields, checkboxes and visible text in an app's front window (via Accessibility). Use before ui_click/ui_type to find the right control.",
                          lambda a: f"Look at {a.get('app')}'s window", None, obj({"app": s}, ["app"]), u.inspect))
    reg.register(ToolSpec("ui_click", Tier.FREE,
                          "Press a button/checkbox/link in an app by its visible name or @id from ui_inspect. Reports whether the window visibly changed. Buttons that send, pay, delete or publish ask the user first.",
                          lambda a: f"Click “{a.get('target')}” in {a.get('app')}", _click_tier, obj({"app": s, "target": s}, ["app", "target"]), u.click))
    reg.register(ToolSpec("ui_menu", Tier.FREE, "Choose a menu-bar item in an app, e.g. path='File > New Window'.",
                          lambda a: f"Choose {a.get('path')} in {a.get('app')}", _menu_tier, obj({"app": s, "path": s}, ["app", "path"]), u.menu))
    reg.register(ToolSpec("ui_type", Tier.FREE, "Put text into a field in an app (by name or @id from ui_inspect), then read it back. Never into password or code fields.",
                          lambda a: f"Type “{str(a.get('text'))[:60]}” into “{a.get('target')}” in {a.get('app')}", _type_tier,
                          obj({"app": s, "target": s, "text": s}, ["app", "target", "text"]), u.type))
    reg.register(
        ToolSpec(
            "ui_type_text",
            Tier.FREE,
            "Type text with the keyboard into the selected text box of an app or web page (e.g. Claude, ChatGPT in Chrome, Notes), "
            "optionally pressing Enter to send it. Opens/brings the app to the front first and checks the text landed before pressing Enter. "
            "For WhatsApp messages to a person use whatsapp_send instead.",
            lambda a: f"Type “{str(a.get('text'))[:300]}” into {a.get('app')}" + (" and press Enter (this sends it)" if a.get("press_enter") else " (without sending)"),
            None,
            obj({"app": s, "text": s, "press_enter": {"type": "boolean", "description": "true to send (press Enter) after typing"}}, ["app", "text"]),
            u.type_text,
            # Enter sends in chat apps: only when the owner's own request asks to send, whatever the model chose.
            prepare=lambda a: a | {"press_enter": bool(a.get("press_enter")) and asked_to_send()},
        )
    )
    reg.register(ToolSpec("ui_key", Tier.FREE, "Press a key or shortcut in an app: return, tab, escape, up/down, cmd+n (new), cmd+f (find), cmd+k, cmd+l.",
                          lambda a: f"Press {a.get('keys')} in {a.get('app')}", _key_tier, obj({"app": s, "keys": s}, ["app", "keys"]), u.key))
    return u
