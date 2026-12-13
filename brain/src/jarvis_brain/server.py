"""Local WebSocket API for the HUD. Loopback only, token required, Host header checked."""

from __future__ import annotations

import asyncio
import copy
import hmac
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect

from .autopilot import make_brief
from .agent import likely_slow
from .brain import Brain
from .hudtasks import HudTasks
from .context import request_text
from .live import DEFAULT_VOICE, SILENCE_CLOSE, WAKE_NOTE, LiveConversation, LiveError, opener_for, pick_model
from .llm.gemini import HOST as GEMINI_HOST
from .security.confirm import Pending
from .state import State

PORT = int(os.environ.get("JARVIS_PORT", "8765"))
_ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


def create_app(brain: Brain, allowed_hosts: set[str] | None = None) -> FastAPI:
    voice_tasks: set[asyncio.Task[Any]] = set()  # keeps running speech tasks from being garbage collected
    hud = HudTasks()  # commands typed or spoken at the Mac, listed beside the task engine's tasks
    loop_ref: dict[str, asyncio.AbstractEventLoop] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        loop_ref["loop"] = asyncio.get_running_loop()
        try:
            await brain.choose_provider()
        except Exception as e:  # never let provider discovery stop the brain from starting
            brain.log.record("brain.provider_error", error=repr(e))

        async def autopilot_loop() -> None:
            """Every 30 s: run whatever standing orders are due (nothing runs unless the master switch is on and the kill switch is off)."""
            while True:
                try:
                    for entry in await brain.autopilot.tick():
                        fire({"type": "autopilot_event", "entry": entry})
                except Exception as e:  # the scheduler itself must never die
                    brain.log.record("autopilot.error", error=repr(e)[:160])
                await asyncio.sleep(30)

        async def live_watch() -> None:
            """Closes a live conversation nobody has spoken in for a while (privacy, and the per-minute cost)."""
            while True:
                await asyncio.sleep(5)
                conv = live.get("conv")
                if conv is not None and not conv.closed and conv.idle_for() > SILENCE_CLOSE:
                    await conv.close("silence")

        async def nudge_loop() -> None:
            """Every 30 s: if something needs the owner and they're at the computer, FRIDAY says it (off unless they turned it on)."""
            while True:
                await asyncio.sleep(30)
                try:
                    conv = live.get("conv")
                    busy = brain.voice.speaking or (conv is not None and not conv.closed)
                    n = await brain.nudger.tick(brain, busy=busy)
                    if n is not None:
                        fire({"type": "nudge", "kind": n.kind.split(":")[0], "text": n.text})
                        if brain.voice.enabled and not brain.voice.speaking:
                            task = asyncio.create_task(brain.voice.speak_here(n.text))
                            voice_tasks.add(task)
                            task.add_done_callback(voice_tasks.discard)
                except Exception as e:  # never let the loop die
                    brain.log.record("nudge.error", error=repr(e)[:160])

        loop_task = asyncio.create_task(autopilot_loop())
        nudge_task = asyncio.create_task(nudge_loop())
        live_task = asyncio.create_task(live_watch())
        warm_task = asyncio.create_task(brain.voice.prewarm())  # the "right away" phrases are made now, so the first one is instant
        yield
        loop_task.cancel()
        nudge_task.cancel()
        live_task.cancel()
        warm_task.cancel()
        if live.get("conv") is not None:
            await live["conv"].close("brain stopping")

    app = FastAPI(title="FRIDAY brain", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    hosts = allowed_hosts or _ALLOWED_HOSTS
    clients: set[WebSocket] = set()
    #: The one open live conversation (if any) and the screen-app connection it talks to.
    live: dict[str, Any] = {"conv": None, "ws": None, "model": None}

    async def broadcast(msg: dict[str, Any]) -> None:
        data = json.dumps(msg)
        for ws in list(clients):
            try:
                await ws.send_text(data)
            except Exception:
                clients.discard(ws)

    def fire(msg: dict[str, Any]) -> None:
        loop = loop_ref.get("loop")
        if loop and loop.is_running():
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(broadcast(msg)))

    def on_state(s: State) -> None:
        fire({"type": "state", "state": s.value})

    def on_gate(kind: str, p: Pending | None) -> None:
        if kind == "request" and p:
            fire({"type": "confirm_request", "id": p.id, "summary": p.summary, "tier": p.tier.name})
        elif kind.startswith("resolved:"):
            fire({"type": "confirm_resolved", "id": kind.split(":", 1)[1]})

    def on_kill() -> None:
        conv = live.get("conv")
        if conv is not None and not conv.closed and loop_ref.get("loop") is not None:
            asyncio.run_coroutine_threadsafe(conv.close("kill switch"), loop_ref["loop"])
        brain.machine.state = State.ERROR
        fire({"type": "killed", "reason": "kill switch triggered"})
        fire({"type": "state", "state": "ERROR", "caption": "KILL SWITCH ACTIVE. Network severed, memory cleared."})

    def push_task(rec: dict[str, Any]) -> None:
        fire({"type": "task", "task": copy.deepcopy(rec)})  # a snapshot: the record keeps changing, and the broadcast is sent a moment later

    def ui_event(msg: dict[str, Any]) -> None:
        fire(msg)
        changed = hud.on_event(msg)  # the agent's own step events build the local task's step list
        if changed is not None:
            push_task(changed)

    brain.ui_event = ui_event
    brain.machine.on_change(on_state)
    brain.gate.on_change(on_gate)
    brain.kill.on_trigger(on_kill)

    def authed(token: str | None) -> bool:
        return bool(token) and hmac.compare_digest(token or "", brain.token)


    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "state": brain.machine.state.value, "kill_active": brain.kill.active, "kill_configured": brain.kill.configured}

    @app.post("/kill")
    async def kill(x_token: str | None = Header(default=None), host: str | None = Header(default=None)) -> dict[str, bool]:
        if host not in hosts or not authed(x_token):
            raise HTTPException(status_code=403)
        brain.kill.trigger("kill endpoint")
        return {"killed": True}

    @app.post("/remote/{action}")
    async def remote_admin(action: str, body: dict[str, Any] | None = None, x_token: str | None = Header(default=None), host: str | None = Header(default=None)) -> dict[str, Any]:
        """Laptop-only remote-control management (CLI: npm run brain:remote). Loopback + per-run token, like /kill."""
        if host not in hosts or not authed(x_token):
            raise HTTPException(status_code=403)
        body = body or {}
        if action == "devices":
            return {"devices": [d.public() for d in brain.devices.list()], "suspended": brain.devices.suspended, "telegram": brain.telegram.status()}
        if action == "revoke":
            return {"revoked": brain.devices.revoke(str(body.get("device_id", "")))}
        if action == "resume":
            brain.devices.resume()
            return {"suspended": False}
        if action == "telegram-link":
            # A one-time code the owner sends to the bot as "/link CODE" (single use, valid 5 minutes, 5 tries).
            if brain.devices.suspended:
                raise HTTPException(status_code=423, detail="remote control is suspended; resume it first")
            try:
                me = await brain.telegram.me()
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Telegram: {str(e)[:160]}") from None
            code, exp = brain.devices.new_code()
            return {"code": code, "expires": exp, "bot": me.get("username")}
        if action == "telegram-test":
            return await brain.telegram.send("FRIDAY test message: Telegram alerts are working.")
        raise HTTPException(status_code=404)

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket, token: str | None = None) -> None:
        # Reject before accepting: wrong Host (DNS rebinding) or wrong token (other local pages/processes).
        if ws.headers.get("host") not in hosts or not authed(token):
            await ws.close(code=4401)
            return
        await ws.accept()
        clients.add(ws)
        await ws.send_text(
            json.dumps(
                {
                    "type": "hello",
                    "state": brain.machine.state.value,
                    "kill": {"active": brain.kill.active, "configured": brain.kill.configured},
                    "egress": {"severed": brain.egress.severed, "hosts": brain.egress.host_count},
                    "provider": brain.agent.provider.name if brain.agent.provider else None,
                    "globe": brain.globe_points(),
                    "lock": {"required": brain.lock_required, "locked": not brain.unlocked},
                    "started": brain.started,
                    "pending": [{"id": p.id, "summary": p.summary, "tier": p.tier.name} for p in brain.gate.pending()],
                }
            )
        )
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                await handle(ws, msg)
        except WebSocketDisconnect:
            pass
        finally:
            clients.discard(ws)
            if live.get("ws") is ws and live.get("conv") is not None:
                await live["conv"].close("screen app disconnected")

    async def live_start(ws: WebSocket, msg: dict[str, Any]) -> None:
        async def send(m: dict[str, Any]) -> None:
            try:
                await ws.send_text(json.dumps(m))
            except Exception:
                pass

        old = live.get("conv")
        if old is not None and not old.closed:
            await old.close("replaced by a new conversation")
        if brain.kill.active or (brain.lock_required and not brain.unlocked):
            return await send({"type": "live_ended", "reason": "kill switch" if brain.kill.active else "locked", "error": True})
        try:
            import keyring

            key = keyring.get_password("JARVIS", "gemini-api-key")
            if not key:
                raise LiveError("no Gemini key stored (npm run brain:gemini-key)")
            if not live.get("model"):
                brain.egress.allow(GEMINI_HOST)

                async def get_json(url: str) -> dict[str, Any]:
                    async with brain.egress.client(timeout=15) as c:
                        r = await c.get(url, params={"key": key, "pageSize": 1000})
                        r.raise_for_status()
                        return dict(r.json())

                live["model"] = await pick_model(get_json)
            conv = LiveConversation(brain, send, key=key, model=live["model"], voice=str(brain.vault.get("live_voice") or DEFAULT_VOICE))
            live.update(conv=conv, ws=ws)
            command = str(msg.get("command") or "").strip()[:4000]
            if msg.get("greet"):
                opener = await opener_for(brain, str(msg.get("reason") or ""))
            elif command:
                opener = command  # "Friday, what's my battery": the question itself starts the conversation
            else:
                opener = WAKE_NOTE.format(address=brain.agent.address)
            await conv.start(opener)
        except Exception as e:  # any failure: the screen app falls back to the one-command-at-a-time path
            brain.log.record("live.error", error=str(e)[:200])
            live.update(conv=None, ws=None)
            await send({"type": "live_ended", "reason": f"live voice unavailable: {str(e)[:160]}", "error": True})

    async def handle(ws: WebSocket, msg: dict[str, Any]) -> None:
        t = msg.get("type")
        if t == "live_start":
            task = asyncio.create_task(live_start(ws, msg))  # never block audio frames behind the connection setup
            voice_tasks.add(task)
            task.add_done_callback(voice_tasks.discard)
            return
        if t in ("live_audio", "live_text", "live_stop"):
            conv = live.get("conv")
            if conv is None or conv.closed or conv._ws is None:
                return
            if t == "live_audio" and isinstance(msg.get("data"), str) and len(msg["data"]) < 200_000:
                await conv.audio(msg["data"])
            elif t == "live_text" and isinstance(msg.get("text"), str):
                await conv.say_text(msg["text"][:4000])
            elif t == "live_stop":
                await conv.close(str(msg.get("reason") or "stopped"))
            return
        if t == "wake":
            brain.log.record("wake", source=msg.get("source"))
            greeting = str(msg.get("text") or "").strip()[:160]
            fixed = len(greeting) <= 90  # the screen app's greetings come from a short list of templates: replay them from disk
            if greeting and brain.autopilot.unread_brief:
                greeting += " Your brief is ready; just ask me to brief you."
                fixed = False
            if greeting and brain.voice.enabled and not brain.voice.speaking:
                # Not awaited: waking must never wait on the voice. The screen app keeps its mic off until "speaking" ends.
                task = asyncio.create_task(brain.voice.speak_here(greeting, fixed=fixed))
                voice_tasks.add(task)
                task.add_done_callback(voice_tasks.discard)
        elif t == "presence_state":
            try:
                brain.nudger.update_presence(float(msg.get("idle_s")), bool(msg.get("locked")))
            except (TypeError, ValueError):
                pass
        elif t == "ping":
            await ws.send_text(json.dumps({"type": "pong", "t": msg.get("t")}))
        elif t == "system":
            await ws.send_text(json.dumps({"type": "system", **await brain.system.snapshot()}))
        elif t == "health":
            await ws.send_text(json.dumps({"type": "health", **await brain.health()}, default=str))
        elif t in ("settings_get", "settings_set", "memory_list", "memory_forget", "device_revoke", "kill_phrase_set", "key_set", "voice_sample", "telegram_link", "telegram_test", "contacts_import"):
            await settings_message(ws, t, msg)
        elif t == "voice_set":
            if brain.voice.available:
                brain.voice.set_enabled(bool(msg.get("enabled")))
                brain.log.record("voice.set", enabled=bool(msg.get("enabled")))
            await ws.send_text(json.dumps({"type": "health", **await brain.health()}, default=str))
        elif t in ("autopilot", "autopilot_master", "autopilot_order", "autopilot_run", "brief_now", "brief_speak"):
            await autopilot_message(ws, t, msg)
        elif t == "tasks":
            items = [x.public() for x in brain.tasks.list(30)] + hud.list()
            items.sort(key=lambda x: x["created"], reverse=True)
            await ws.send_text(json.dumps({"type": "tasks", "tasks": items[:40]}, default=str))
        elif t == "task_cancel":
            tid = str(msg.get("id", ""))
            if tid.startswith("hud_"):
                ok, why = False, "Commands typed at the Mac cannot be cancelled once started; the Mac's kill switch stops everything."
            else:
                ok, why = await brain.tasks.cancel(tid), ""
            await ws.send_text(json.dumps({"type": "task_cancel_result", "id": tid, "ok": ok, "reason": why}))
        elif t == "sleep":
            brain.log.record("sleep", why=str(msg.get("why") or "")[:80])
            if live.get("conv") is not None:
                await live["conv"].close(f"sleep ({str(msg.get('why') or '')[:60]})")
            brain.log.record("sleep")
            if brain.lock_required and brain.unlocked:
                brain.unlocked = False
                await broadcast({"type": "lock", "required": True, "locked": True})
        elif t == "unlock":
            ok = await brain.verifier("Unlock FRIDAY")
            brain.log.record("unlock", ok=ok)
            if ok:
                brain.unlocked = True
            await broadcast({"type": "lock", "required": brain.lock_required, "locked": not brain.unlocked})
        elif t == "set_lock":
            # Changing a security setting needs the owner to authenticate first.
            on = bool(msg.get("on"))
            ok = await brain.verifier("Change the FRIDAY lock setting")
            brain.log.record("set_lock", on=on, ok=ok)
            if ok:
                brain.vault.set("lock_required", on)
                brain.lock_required = on
                brain.unlocked = True
            await broadcast({"type": "lock", "required": brain.lock_required, "locked": not brain.unlocked})
        elif t == "confirm" and isinstance(msg.get("id"), str):
            ok = await brain.gate.resolve(msg["id"], bool(msg.get("approve")))
            # Every approval answer is audited with where it came from (Telegram logs its own too).
            brain.log.record("hud.approval", approval=msg["id"], approve=bool(msg.get("approve")), result=ok)
        elif t == "heard" and isinstance(msg.get("text"), str):
            # Live transcript from the voice pipeline: the kill phrase is checked locally, before any model sees it.
            if brain.kill.matches(msg["text"]):
                brain.kill.trigger("kill phrase heard")
        elif t == "command" and isinstance(msg.get("text"), str):
            asyncio.ensure_future(_run_command(ws, msg))
        elif t == "workspace" and msg.get("kind") in ("files", "coding"):
            try:
                data = await brain.workspace(msg["kind"], str(msg.get("path") or ("~/Developer/JARVIS" if msg["kind"] == "coding" else "~/Documents")))
            except Exception as e:
                data = {"type": "workspace", "kind": msg["kind"], "title": "unavailable", "error": f"{type(e).__name__}: {e}", "items": []}
            await ws.send_text(json.dumps(data))
        elif t == "open_path" and isinstance(msg.get("path"), str):
            asyncio.ensure_future(_run_tool(ws, {"id": msg.get("id"), "name": "files_open", "args": {"path": msg["path"]}}))
        elif t == "kill":
            brain.kill.trigger(f"hud: {msg.get('reason', 'requested')}")
        elif t == "kill_reset":
            ok = await brain.kill.reset()
            await ws.send_text(json.dumps({"type": "kill_reset", "ok": ok}))
            if ok:
                brain.machine.state = State.STANDBY
                await broadcast({"type": "state", "state": "STANDBY", "caption": ""})
        elif t == "tool" and isinstance(msg.get("name"), str):
            # Run in the background so a pending confirmation doesn't block the socket.
            asyncio.ensure_future(_run_tool(ws, msg))

    async def _run_command(ws: WebSocket, msg: dict[str, Any]) -> None:
        text = msg["text"].strip()[:4000]
        cid = msg.get("id")

        async def reply(ok: bool, out: str, **extra: Any) -> None:
            try:
                await ws.send_text(json.dumps({"type": "response", "id": cid, "ok": ok, "text": out, **extra}))
            except Exception:
                pass

        if brain.kill.active:
            return await reply(False, "The kill switch is active.")
        if brain.lock_required and not brain.unlocked:
            await broadcast({"type": "lock", "required": True, "locked": True})
            return await reply(False, "I'm locked. Authenticate with Touch ID to continue.")
        if brain.kill.matches(text):
            brain.kill.trigger("kill phrase typed")
            return
        if brain.voice.is_echo(text):
            # The microphone heard FRIDAY's own voice. Answering it would start a loop.
            brain.log.record("echo.ignored", text=text[:120])
            return await reply(True, "", ignored=True)
        brain.log.record("command", text=text)
        rec = hud.start(cid, text, queued=brain.agent.busy)
        push_task(rec)

        held = False

        def release_hold() -> None:
            nonlocal held
            if held:
                held = False
                brain.voice.release()

        async def ack() -> None:
            """A short "right away, sir": shown on screen, and spoken when voice is on. Played from disk, so it starts at once."""
            nonlocal held
            phrase = brain.voice.pick_ack()
            await ws.send_text(json.dumps({"type": "ack", "id": cid, "text": phrase}))
            if brain.voice.enabled:
                if not held:
                    held = True
                    brain.voice.hold()  # "speaking" stays on until the answer has been said, so the mic stays off in between
                t = asyncio.create_task(brain.voice.speak_here(phrase, fixed=True))
                voice_tasks.add(t)
                t.add_done_callback(voice_tasks.discard)

        async def late_ack() -> None:
            await asyncio.sleep(1.5)  # a request that looked quick but is not: still say something
            await ack()

        late: asyncio.Task[None] | None = None
        try:
            if likely_slow(text):
                await ack()
            else:
                late = asyncio.create_task(late_ack())
        except Exception:
            late = None  # an acknowledgement must never stop the command itself
        try:
            import datetime as _dt

            now = _dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M %Z")
            request_text.set(text)  # this command runs in its own asyncio task, so the value ends with it
            out = await brain.agent.run(text, now)
            if late is not None:
                late.cancel()
            brain.log.record("response", text=out)
            push_task(hud.finish(rec, True, out))
            speak = brain.voice.enabled
            await reply(True, out, speaking=speak)  # tells the screen app a voice is coming: keep the mic off until it ends
            if speak:
                task = asyncio.create_task(brain.voice.speak_here(out))
                voice_tasks.add(task)
                task.add_done_callback(voice_tasks.discard)
                task.add_done_callback(lambda _t: release_hold())
            else:
                release_hold()
        except Exception as e:
            release_hold()
            if late is not None:
                late.cancel()
            brain.log.record("command.error", error=repr(e))
            push_task(hud.finish(rec, False, f"{type(e).__name__}: {str(e)[:160]}"))
            await reply(False, f"That failed: {type(e).__name__}. {str(e)[:160]}")

    async def autopilot_message(ws: WebSocket, t: str, msg: dict[str, Any]) -> None:
        """The Autopilot page's requests. Each change is validated, logged, and answered with the new real state."""
        result: dict[str, Any] | None = None
        ap = brain.autopilot
        try:
            if t == "autopilot_master":
                ap.set_master(bool(msg.get("enabled")))
                result = {"ok": True, "reason": "Autopilot is " + ("ON: enabled orders now run on their schedule" if ap.master else "OFF: nothing runs on its own")}
            elif t == "autopilot_order":
                o = ap.set_order(str(msg.get("id", "")), msg.get("patch") if isinstance(msg.get("patch"), dict) else {})
                result = {"ok": True, "reason": f"{o['title']} saved"}
            elif t == "autopilot_run":
                entry = await ap.run_order(str(msg.get("id", "")), manual=True)
                fire({"type": "autopilot_event", "entry": entry})
                result = {"ok": entry["ok"], "reason": entry["summary"] or "ran"}
            elif t == "brief_now":
                b = await make_brief(brain, mark_read=True)
                result = {"ok": True, "reason": f"Brief ready ({len(b['attention'])} need you)"}
            elif t == "brief_speak":
                b = ap.latest_brief()
                if b is None:
                    result = {"ok": False, "reason": "There is no brief yet: press BRIEF ME NOW"}
                elif brain.voice.enabled and not brain.voice.speaking:
                    task = asyncio.create_task(brain.voice.speak_here(b["text"]))
                    voice_tasks.add(task)
                    task.add_done_callback(voice_tasks.discard)
                    ap.mark_read()
                    result = {"ok": True, "reason": "Reading it aloud"}
                else:
                    result = {"ok": False, "reason": "Voice is off, muted or already speaking"}
        except ValueError as e:
            result = {"ok": False, "reason": str(e)}
        payload: dict[str, Any] = {"type": "autopilot", **ap.snapshot()}
        if result is not None:
            payload["result"] = result
        await ws.send_text(json.dumps(payload, default=str))

    async def settings_message(ws: WebSocket, t: str, msg: dict[str, Any]) -> None:
        """The Settings page's requests. Each change is logged, validated by the component that owns it, and answered with the new real state."""
        result: dict[str, Any] | None = None
        if t == "settings_set":
            key = str(msg.get("key", ""))
            result = {"key": key, **await brain.set_setting(key, msg.get("value"))}
            brain.log.record("settings.set", key=key, ok=result["ok"])
        elif t == "memory_forget":
            try:
                gone = brain.memory.forget(int(msg.get("id")))
            except (TypeError, ValueError):
                gone = False
            result = {"key": "memory", "ok": gone, "reason": "Memory deleted" if gone else "No such memory"}
            brain.log.record("settings.memory_forget", ok=gone)
        elif t == "device_revoke":
            gone = brain.devices.revoke(str(msg.get("device_id", "")))
            result = {"key": "device", "ok": gone, "reason": "Device removed: it must pair again" if gone else "No such device"}
            brain.log.record("settings.device_revoke", ok=gone)
        elif t == "key_set":
            result = {"key": f"key_{msg.get('kind')}", **await brain.store_key(str(msg.get("kind", "")), str(msg.get("value", "")))}  # the key itself is never logged
        elif t == "contacts_import":
            result = {"key": "contacts", **brain.import_contacts(str(msg.get("path", "")))}
        elif t == "telegram_link":
            result = {"key": "telegram_link", **await brain.telegram_link_code()}
        elif t == "telegram_test":
            r = await brain.telegram.send("FRIDAY test message: Telegram is working.")
            result = {"key": "telegram_test", "ok": bool(r.get("ok")), "reason": "Test message sent" if r.get("ok") else f"Failed: {r.get('error')}"}
        elif t == "kill_phrase_set":
            result = {"key": "kill", **brain.set_kill_phrase(str(msg.get("phrase", "")), str(msg.get("again", "")))}  # never logged: the phrase is not written anywhere
            brain.log.record("settings.kill_phrase", ok=result["ok"])
        elif t == "voice_sample":
            if brain.voice.enabled and not brain.voice.speaking:
                task = asyncio.create_task(brain.voice.speak_here("Good evening. This is how I sound.", fixed=True))
                voice_tasks.add(task)
                task.add_done_callback(voice_tasks.discard)
                result = {"key": "voice", "ok": True, "reason": "Playing a short sample"}
            else:
                result = {"key": "voice", "ok": False, "reason": "Voice is off, muted or already speaking"}
        payload: dict[str, Any] = {"type": "settings", **await brain.get_settings()}
        if result is not None:
            payload["result"] = result
        await ws.send_text(json.dumps(payload, default=str))
        if t in ("memory_forget", "memory_list"):
            await ws.send_text(json.dumps({"type": "memories", "items": brain.memory.items()}))

    async def _run_tool(ws: WebSocket, msg: dict[str, Any]) -> None:
        args = msg.get("args") if isinstance(msg.get("args"), dict) else {}
        res = await brain.run_tool(msg["name"], args, source="hud")
        try:
            await ws.send_text(json.dumps({"type": "tool_result", "id": msg.get("id"), "name": msg["name"], **res}))
        except Exception:
            pass

    return app
