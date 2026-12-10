from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import getpass
import json
import os
import signal
import sys

import uvicorn

from .brain import Brain
from .paths import data_dir
from .server import PORT, create_app


def _admin(action: str, body: dict | None = None, timeout: float = 10.0) -> dict:
    """Call the running brain's loopback-only admin API with its per-run token."""
    import httpx

    try:
        token = (data_dir() / "brain.token").read_text(encoding="utf-8").strip()
    except OSError:
        raise SystemExit("The brain is not running (no token file). Start JARVIS first.") from None
    try:
        r = httpx.post(f"http://127.0.0.1:{PORT}/remote/{action}", json=body or {}, headers={"x-token": token}, timeout=timeout)
    except httpx.ConnectError:
        raise SystemExit("The brain is not running. Start JARVIS first.") from None
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.status_code)
        except Exception:
            detail = r.status_code
        raise SystemExit(f"Refused: {detail}")
    return r.json()


def _remote(args: argparse.Namespace) -> int:
    act = args.action
    if act == "devices":
        res = _admin("devices")
        print("Remote control:", "SUSPENDED (emergency stop)" if res["suspended"] else "active")
        print("Telegram:", json.dumps(res["telegram"]))
        for d in res["devices"] or []:
            seen = dt.datetime.fromtimestamp(d["last_seen"]).strftime("%Y-%m-%d %H:%M")
            print(f"  {d['id']}  {d['name']:<20} last seen {seen}")
        if not res["devices"]:
            print("  (nothing linked)")
    elif act == "revoke":
        if not args.device:
            raise SystemExit("usage: npm run brain:remote -- revoke <device id>")
        print("revoked" if _admin("revoke", {"device_id": args.device})["revoked"] else "no such device")
    elif act == "resume":
        _admin("resume")
        print("Remote control resumed.")
    return 0


def _telegram(args: argparse.Namespace) -> int:
    import keyring

    if args.action == "token":
        import re

        import httpx

        raw = getpass.getpass("Paste the token from @BotFather (not echoed; pasting its whole message is fine): ")
        # BotFather's message wraps the token in other text; keep only the token itself.
        m = re.search(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}", raw)
        if not m:
            print("No bot token found in what you pasted (it looks like 123456789:AAH…). Nothing saved.", file=sys.stderr)
            return 1
        tok = m.group(0)
        try:
            r = httpx.post(f"https://api.telegram.org/bot{tok}/getMe", timeout=15).json()
        except httpx.HTTPError as e:
            print(f"Could not reach Telegram to check the token ({type(e).__name__}). Nothing saved.", file=sys.stderr)
            return 1
        if not r.get("ok"):
            print(f"Telegram did not accept that token ({r.get('description', 'unknown error')}). Nothing saved.", file=sys.stderr)
            return 1
        keyring.set_password("JARVIS", "telegram-bot-token", tok)
        print(f"Saved to the macOS Keychain. Bot: @{r['result']['username']}.\nNow run: npm run brain:telegram -- link")
    elif args.action == "link":
        res = _admin("telegram-link", timeout=30)
        until = dt.datetime.fromtimestamp(res["expires"]).strftime("%H:%M:%S")
        print(f"\n  In Telegram, open @{res['bot']} and send:\n\n      /link {res['code']}\n\n  Valid until {until}, single use. Only the account that sends it will be obeyed.\n")
    elif args.action == "test":
        res = _admin("telegram-test", timeout=30)
        print("sent" if res.get("ok") else f"failed: {res.get('error')}")
    return 0


class _Server(uvicorn.Server):
    """Signals are handled once (in _serve), not by uvicorn itself."""

    @contextlib.contextmanager
    def capture_signals(self):  # type: ignore[no-untyped-def]
        yield


async def _serve(brain: Brain) -> None:
    servers = [_Server(uvicorn.Config(create_app(brain), host="127.0.0.1", port=PORT, log_level="warning", access_log=False))]

    def stop() -> None:
        for s in servers:
            s.should_exit = True

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop)
        except NotImplementedError:  # Windows: the app ends the brain by killing the process, which needs no handler
            signal.signal(sig, lambda *_: stop())
    telegram = asyncio.ensure_future(brain.telegram_control.run()) if os.environ.get("JARVIS_TELEGRAM", "1") != "0" else None
    try:
        await asyncio.gather(*(s.serve() for s in servers))
    finally:
        brain.telegram_control.stop()
        if telegram is not None:
            telegram.cancel()


async def _voice_cli(brain: Brain, args: argparse.Namespace) -> int:
    import keyring

    v, act, rest = brain.voice, args.action, " ".join(args.rest)
    if act == "key":
        key = getpass.getpass("Fish Audio API key (not echoed): ").strip().strip("\"'`").strip()
        print(f"Received {len(key)} characters.")
        if len(key) < 16 or any(c.isspace() for c in key):
            print("That is too short or contains spaces; paste only the key. Nothing saved.", file=sys.stderr)
            return 1
        ok, why = await v.check_key(key)
        if not ok:
            print(f"{why}. Nothing saved.", file=sys.stderr)
            return 1
        keyring.set_password("JARVIS", "fish-api-key", key)
        print("Saved to the macOS Keychain. Pick a voice: npm run brain:voice -- list   then   -- use <id>. Restart the brain.")
        return 0
    if act == "list":
        for x in await v.list_voices(rest):
            print(f"  {x['id']}  {x['title'][:40]:<40} {', '.join(x['tags'])}")
        return 0
    if act == "use":
        if not rest:
            print("usage: npm run brain:voice -- use <voice id>   (or: use default)", file=sys.stderr)
            return 1
        v.set_voice(None if rest == "default" else rest)
        print(f"Voice set to {rest}. Restart the brain.")
        return 0
    if act in ("on", "off"):
        v.set_enabled(act == "on")
    if act == "say":
        if not v.available:
            print("No Fish Audio key stored.", file=sys.stderr)
            return 1
        ok = await v.speak_here(rest or "Good evening, sir. All systems are running.")
        print("spoke" if ok else "did not play (see actions.log, voice.failed)")
        return 0 if ok else 1
    print(f"Voice: {v.status()}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="jarvis_brain")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="run the brain (default)")
    sub.add_parser("set-kill-phrase", help="set the emergency phrase (stored only as a salted hash)")
    sub.add_parser("set-api-key", help="store an Anthropic API key in the macOS Keychain (optional; otherwise local Ollama is used)")
    sub.add_parser("set-gemini-key", help="store a Google Gemini API key in the macOS Keychain (used before Anthropic and Ollama)")
    sub.add_parser("verify-log", help="check the action log hash chain")
    rp = sub.add_parser("remote", help="remote control (Telegram): devices | revoke <id> | resume")
    rp.add_argument("action", choices=["devices", "revoke", "resume"])
    rp.add_argument("device", nargs="?")
    tp = sub.add_parser("telegram", help="Telegram alerts: token | link | test")
    tp.add_argument("action", choices=["token", "link", "test"])
    vp = sub.add_parser("voice", help="FRIDAY's voice (Fish Audio): key | list [name] | use <voice id> | on | off | say <text>")
    vp.add_argument("action", choices=["key", "list", "use", "on", "off", "say", "status"])
    vp.add_argument("rest", nargs="*")
    args = ap.parse_args()
    cmd = args.cmd or "serve"
    if cmd == "remote":
        return _remote(args)
    if cmd == "telegram":
        return _telegram(args)
    brain = Brain()

    if cmd == "set-kill-phrase":
        phrase = getpass.getpass("New kill phrase (3+ words, not echoed): ")
        again = getpass.getpass("Repeat it: ")
        if phrase != again:
            print("Phrases did not match. Nothing changed.", file=sys.stderr)
            return 1
        try:
            brain.kill.set_phrase(phrase)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        print("Kill phrase saved (hashed). It cannot be read back; set a new one to change it.")
        return 0

    if cmd == "voice":
        return asyncio.run(_voice_cli(brain, args))

    if cmd == "set-api-key":
        import keyring

        key = getpass.getpass("Anthropic API key (not echoed): ").strip()
        if not key.startswith("sk-"):
            print("That does not look like an Anthropic key. Nothing saved.", file=sys.stderr)
            return 1
        keyring.set_password("JARVIS", "anthropic-api-key", key)
        print("Saved to the macOS Keychain. Restart the brain to use Claude.")
        return 0

    if cmd == "set-gemini-key":
        import keyring

        import httpx

        # Strip stray quotes/spaces from a paste. The format is not checked (Google has changed it before); Google decides.
        key = getpass.getpass("Gemini API key (not echoed): ").strip().strip("\"'`").strip()
        if key.lower().startswith("export "):
            key = key.split("=", 1)[-1].strip().strip("\"'`")
        print(f"Received {len(key)} characters.")
        if len(key) < 20 or any(c.isspace() for c in key):
            print("That is too short or contains spaces; paste only the key itself. Nothing saved.", file=sys.stderr)
            return 1
        try:
            r = httpx.get("https://generativelanguage.googleapis.com/v1beta/models", params={"pageSize": 1}, headers={"x-goog-api-key": key}, timeout=15)
        except httpx.HTTPError as e:
            print(f"Could not reach Google to check the key ({type(e).__name__}). Nothing saved; check your internet and retry.", file=sys.stderr)
            return 1
        if r.status_code != 200:
            try:
                why = r.json()["error"]["message"]
            except Exception:
                why = f"HTTP {r.status_code}"
            print(f"Google rejected this key: {why} Nothing saved.", file=sys.stderr)
            return 1
        keyring.set_password("JARVIS", "gemini-api-key", key)
        print("Saved to the macOS Keychain. Restart the brain to use Gemini.")
        return 0

    if cmd == "verify-log":
        ok = brain.log.verify()
        print("action log: intact" if ok else "action log: TAMPERED")
        return 0 if ok else 2

    brain.write_token()
    if not brain.kill.configured:
        print("note: no kill phrase set. Run: npm run brain:kill-phrase", file=sys.stderr)
    brain.log.record("brain.start")
    asyncio.run(_serve(brain))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
