"""Wires the security spine together. One instance per process."""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .agent import Agent
from .llm.anthropic import AnthropicProvider
from .llm.gemini import DEFAULT_FALLBACKS, DEFAULT_MODEL as GEMINI_MODEL, HOST as GEMINI_HOST, GeminiProvider
from .llm.ollama import OllamaProvider
from .paths import data_dir
from .security.actionlog import ActionLog
from .security.confirm import ConfirmationGate
from .security.egress import EgressGuard
from .security.killswitch import KillSwitch
from .security.policy import Policy
from .security.tiers import Registry, ToolSpec, Tier
from .security.touchid import verify_owner
from .security.vault import KeyProvider, Vault, keychain_key
from .state import StateMachine
from .system import SystemProbe, WinProbe
from .voice import Voice
from .memory import Memory, MemoryRefused, ollama_embedder
from .nudges import Nudger
from .addons import Addons
from .platform import IS_WIN
from .remote.devices import Devices
from .remote.notify import Hub, Notifier, Telegram
from .remote.tasks import Tasks
from .remote.telegram_control import TelegramControl
from .tools.browser import register_browser
from .tools.builtin import register_builtin
from .tools.dev import register_dev
from .tools.files import register_files
from .tools.messaging import register_messaging
from .autopilot import Autopilot, make_runners
from .tools.autopilot import register_autopilot
from .tools.ui import register_ui
from .tools.macos import calendar_today, register_macos, reminders_list
from .tools.web import Web, register_web
from .tools import workspace as workspace_tools

Verifier = Callable[[str], Awaitable[bool]]


def _fallbacks() -> tuple[str, ...]:
    """Extra Gemini models asked when the main one is slow. JARVIS_GEMINI_FALLBACKS="a,b" overrides; an empty value turns it off."""
    raw = os.environ.get("JARVIS_GEMINI_FALLBACKS")
    return DEFAULT_FALLBACKS if raw is None else tuple(x.strip() for x in raw.split(",") if x.strip())


class Brain:
    def __init__(
        self,
        base: Path | None = None,
        *,
        key_provider: KeyProvider = keychain_key,
        verifier: Verifier = verify_owner,
        confirm_timeout: float = 30.0,
    ) -> None:
        base = base or data_dir()
        self.token = secrets.token_urlsafe(32)
        self.started = time.time()
        self.verifier = verifier
        self.vault = Vault(base / "vault.bin", key_provider)
        self.log = ActionLog(base / "actions.log")
        # Only hosts we have explicitly decided to talk to. api.anthropic.com is added in Phase 3.
        self.egress = EgressGuard(allowed_hosts=set())
        self.registry = Registry()
        self.gate = ConfirmationGate(verifier, timeout=confirm_timeout)
        self.kill = KillSwitch(self.vault, self.egress, self.log, verifier)
        self.policy = Policy(self.registry, self.gate, self.log, self.kill)
        self.machine = StateMachine()
        self.agent = Agent(self.registry, self.policy, self.log, str(self.vault.get("address") or "sir"))
        self.kill.on_trigger(self.gate.deny_all)
        self.kill.on_trigger(self.agent.clear)
        #: Set by the server: pushes a UI event (e.g. mode change) to the HUD.
        self.ui_event: Callable[[dict[str, Any]], None] = lambda _e: None
        if IS_WIN:
            from .tools.win import register_windows

            register_windows(self.registry)
        else:
            register_builtin(self.registry)
            register_macos(self.registry)
        self.memory = Memory(base / "memory.db", key_provider, ollama_embedder(self.egress.client()))
        self.agent.memory = self.memory
        self._register_memory_tools()
        self._register_agents()
        #: When True, commands are refused until the owner authenticates with Touch ID (session lock).
        self.lock_required: bool = bool(self.vault.get("lock_required", False))
        self.unlocked: bool = not self.lock_required
        self.web = Web(self.egress, lambda e: self.ui_event(e))
        register_web(self.registry, self.web)
        self.agent.emit = lambda e: self.ui_event(e)
        self._register_ui_tool()
        register_files(self.registry)
        if IS_WIN:
            # Not on Windows yet: browser tab control, clicking and typing in other apps, and project commands (they need
            # Mac-only helpers or shell safety rules written for zsh). WhatsApp uses Windows UI Automation instead.
            from .tools.winui import WinUI

            self.browser = None
            self.ui = WinUI()  # type: ignore[assignment]
        else:
            self.browser = register_browser(self.registry)
            register_dev(self.registry)
            self.ui = register_ui(self.registry)
        register_messaging(self.registry, self.ui)  # type: ignore[arg-type]
        self.autopilot = Autopilot(self.vault, base / "autopilot.jsonl", self.log, blocked=lambda: self.kill.active, notify=self._autopilot_notify)
        self.autopilot.runners = make_runners(self)
        register_autopilot(self.registry, self)
        self.system = WinProbe() if IS_WIN else SystemProbe()
        if os.environ.get("JARVIS_DEMO_TOOLS") == "1":
            self._register_demo_tools()
        # Linked remote owners (Telegram), the task engine and silent notifications (live feed + optional Telegram).
        self.devices = Devices(self.vault, self.log)
        self.hub = Hub()
        self.telegram = Telegram(self.egress, self.vault, self.log)
        self.voice = Voice(self.egress, self.vault, self.log, lambda: self.agent.provider, address=lambda: self.agent.address, blocked=lambda: self.kill.active)
        self.voice.emit = lambda e: self.ui_event(e)
        # Telegram is also a command channel (started by __main__): its tasks reply in their own thread.
        self.telegram_control = TelegramControl(self, self.telegram)
        self.notifier = Notifier(self.hub, self.telegram, handled=self.telegram_control.handles, alerts=lambda: bool(self.vault.get('telegram_alerts', True)))

        def task_event(t: dict[str, Any]) -> None:
            self.notifier.task_event(t)
            self.telegram_control.on_task(t)
            self.ui_event({"type": "task", "task": t})  # the command centre shows engine tasks live too

        self.tasks = Tasks(self, self.devices, task_event)
        # Private add-ons from <data folder>/addons/ (never part of the app). JARVIS_ADDONS=0 turns them off.
        self.addons = Addons()
        self.nudger = Nudger(self.vault, self.log)
        if os.environ.get("JARVIS_ADDONS", "1") != "0":
            self.addons.load(self, base / "addons")
        for orders in self.addons.hooks("orders"):
            self.autopilot.extra_orders += list(orders)
        for runners in self.addons.hooks("runners"):
            self.autopilot.runners.update(runners)

    async def _autopilot_notify(self, order: str, text: str) -> bool:
        """Autopilot's alerts: always in the journal on screen, and on Telegram when the owner has alerts on. True only if a message was sent."""
        if not (bool(self.vault.get("telegram_alerts", True)) and self.telegram.chat_id is not None):
            return False
        res = await self.telegram.send(f"FRIDAY autopilot: {text}"[:3800])
        if not res.get("ok"):
            raise RuntimeError(res.get("error", "Telegram send failed"))
        return True

    async def health(self) -> dict[str, Any]:
        """One real status report for the command centre: every line comes from the component itself, nothing is assumed."""
        prov = self.agent.provider
        voice = {"available": self.voice.available, "enabled": self.voice.enabled, "speaking": self.voice.speaking, "status": self.voice.status()}
        tg = self.telegram.status()
        warnings: list[dict[str, str]] = []
        if not self.kill.configured:
            warnings.append({"level": "warn", "text": "Kill phrase not set: the emergency phrase is not armed (npm run brain:kill-phrase)"})
        if self.kill.active:
            warnings.append({"level": "warn", "text": "Kill switch is ACTIVE: network severed, commands refused"})
        if prov is None:
            warnings.append({"level": "warn", "text": "No language model connected"})
        for f in self.addons.failed:
            warnings.append({"level": "warn", "text": f"Add-on {f['name']} did not load: {f['error']}"[:220]})
        if not voice["available"]:
            warnings.append({"level": "info", "text": "Voice is off: no Fish Audio key stored"})
        if not tg.get("linked"):
            warnings.append({"level": "info", "text": "Telegram is not linked"})
        return {
            "brain": {"ok": True, "state": self.machine.state.value, "started": self.started},
            "model": {"name": prov.name if prov else None, "cloud": bool(prov and prov.cloud)},
            "voice": voice, "telegram": tg, "addons": self.addons.status(),
            "kill": {"active": self.kill.active, "configured": self.kill.configured},
            "lock": {"required": self.lock_required, "locked": not self.unlocked},
            "egress": {"severed": self.egress.severed, "hosts": self.egress.host_count},
            "pending_approvals": len(self.gate.pending()),
            "autopilot": {"on": self.autopilot.master, "unread_brief": self.autopilot.unread_brief},
            "warnings": warnings,
        }

    # ------------------------------------------------------------------ settings (what the Settings page reads and changes)

    PROVIDERS = ("auto", "gemini", "anthropic", "ollama")
    GEMINI_CHOICES = ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3-flash-preview", "gemini-flash-lite-latest")

    @staticmethod
    def _stored_key(name: str) -> bool:
        try:
            import keyring

            return bool(keyring.get_password("JARVIS", name))
        except Exception:
            return False

    async def get_settings(self) -> dict[str, Any]:
        """Every value comes from the component that owns it. Nothing here is a default shown as if it were set."""
        ollama = await OllamaProvider.discover(self.egress.client()) is not None
        prov = self.agent.provider
        return {
            "model": {
                "current": prov.name if prov else None,
                "provider": str(self.vault.get("provider_pref", "auto")),
                "gemini_model": str(self.vault.get("gemini_model") or GEMINI_MODEL),
                "providers": list(self.PROVIDERS),
                "gemini_models": list(self.GEMINI_CHOICES),
                "available": {"gemini": self._stored_key("gemini-api-key"), "anthropic": self._stored_key("anthropic-api-key"), "ollama": ollama},
                "env_override": bool(os.environ.get("JARVIS_PROVIDER") or os.environ.get("JARVIS_GEMINI_MODEL")),
            },
            "voice": {"available": self.voice.available, "enabled": self.voice.enabled, "voice_id": self.voice.voice_id, "status": self.voice.status()},
            "telegram": {**self.telegram.status(), "alerts": bool(self.vault.get("telegram_alerts", True))},
            "devices": [d.public() for d in self.devices.list()],
            "memory": {"count": self.memory.count()},
            "nudges": self.nudger.status(),
            "kill": {"configured": self.kill.configured, "active": self.kill.active},
            "tiers": [{"name": s.name, "tier": s.tier.name, "description": s.description[:110]} for s in self.registry.specs()],
            "egress_hosts": sorted(self.egress._allowed),
        }

    async def set_setting(self, key: str, value: Any) -> dict[str, Any]:
        """Change one setting. Returns {ok, reason}; a value that cannot work is refused and nothing is saved."""
        if key == "provider":
            if value not in self.PROVIDERS:
                return {"ok": False, "reason": "unknown model provider"}
            need = {"gemini": ("gemini-api-key", "Gemini", "npm run brain:gemini-key"), "anthropic": ("anthropic-api-key", "Anthropic", "npm run brain:api-key")}.get(value)
            if need and not self._stored_key(need[0]):
                return {"ok": False, "reason": f"No {need[1]} key is stored ({need[2]})"}
            if value == "ollama" and await OllamaProvider.discover(self.egress.client()) is None:
                return {"ok": False, "reason": "Ollama is not running with a chat model installed"}
            self.vault.set("provider_pref", value)
            await self.choose_provider()
            return {"ok": True, "reason": f"Now using {self.agent.provider.name if self.agent.provider else 'no model'}"}
        if key == "gemini_model":
            if value not in self.GEMINI_CHOICES:
                return {"ok": False, "reason": "unknown Gemini model"}
            self.vault.set("gemini_model", value)
            await self.choose_provider()
            return {"ok": True, "reason": f"Now using {self.agent.provider.name if self.agent.provider else 'no model'}"}
        if key == "voice_id":
            v = str(value or "").strip()
            if v and not re.fullmatch(r"[0-9a-f]{32}", v):
                return {"ok": False, "reason": "A Fish Audio voice id is 32 letters and digits (0-9, a-f)"}
            self.voice.set_voice(v or None)
            return {"ok": True, "reason": "Voice reset to the default" if not v else "Voice saved"}
        if key == "telegram_alerts":
            self.vault.set("telegram_alerts", bool(value))
            return {"ok": True, "reason": "Telegram task alerts " + ("on" if value else "off")}
        if key == "nudges_on":
            self.nudger.set_enabled(bool(value))
            return {"ok": True, "reason": "FRIDAY will speak up when something needs you" if value else "FRIDAY will only talk when you talk to it"}
        if key == "nudges_quiet":
            try:
                start, end = (str(x) for x in value)
                self.nudger.set_quiet(start, end)
            except (TypeError, ValueError):
                return {"ok": False, "reason": "Quiet hours need two times like 23:00 and 07:00"}
            return {"ok": True, "reason": f"Quiet from {start} to {end}"}
        if key == "address":
            name = " ".join(str(value or "").split())
            if not (1 <= len(name) <= 30) or not all(c.isalpha() or c in " .'-" for c in name):
                return {"ok": False, "reason": "Use 1 to 30 letters (spaces, dots, apostrophes and hyphens are fine)."}
            self.vault.set("address", name)
            self.agent.address = name
            return {"ok": True, "reason": f"FRIDAY will call you {name}"}
        return {"ok": False, "reason": "unknown setting"}

    KEY_NAMES = {"gemini": ("gemini-api-key", "Gemini"), "fish": ("fish-api-key", "Fish Audio"), "telegram": ("telegram-bot-token", "Telegram bot")}

    async def store_key(self, kind: str, value: str) -> dict[str, Any]:
        """Save an API key to the Keychain after checking it with its service. The key is never logged or sent anywhere else."""
        if kind not in self.KEY_NAMES:
            return {"ok": False, "reason": "unknown key"}
        account, label = self.KEY_NAMES[kind]
        key = str(value or "").strip().strip("\"'`").strip()
        if key.lower().startswith("export "):
            key = key.split("=", 1)[-1].strip().strip("\"'`")
        if len(key) < 20 or len(key) > 400 or any(c.isspace() for c in key):
            return {"ok": False, "reason": f"That doesn't look like a {label} key: paste only the key itself."}
        if kind == "telegram" and not re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{30,}", key):
            return {"ok": False, "reason": "That doesn't look like a bot token from @BotFather (it looks like 123456:ABC…)."}
        host, url, headers, params = {
            "gemini": (GEMINI_HOST, f"https://{GEMINI_HOST}/v1beta/models", {"x-goog-api-key": key}, {"pageSize": 1}),
            "fish": ("api.fish.audio", "https://api.fish.audio/model", {"Authorization": f"Bearer {key}"}, {"page_size": 1}),
            "telegram": ("api.telegram.org", f"https://api.telegram.org/bot{key}/getMe", {}, {}),
        }[kind]
        if self.egress.severed:
            return {"ok": False, "reason": "The kill switch is active: FRIDAY is offline. Nothing saved."}
        self.egress.allow(host)
        try:
            async with self.egress.client(timeout=15) as c:
                r = await c.get(url, params=params, headers=headers)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "reason": f"Could not reach {label} to check the key ({type(e).__name__}). Nothing saved."}  # never the URL: it holds the token
        if r.status_code != 200:
            return {"ok": False, "reason": f"{label} rejected this key (HTTP {r.status_code}). Nothing saved."}
        try:
            import keyring

            keyring.set_password("JARVIS", account, key)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "reason": f"Could not save to the Keychain ({type(e).__name__})."}
        self.log.record("settings.key_saved", kind=kind)
        if kind == "gemini":
            await self.choose_provider()
        if kind == "telegram":
            return {"ok": True, "reason": "Bot token checked and saved. Now press “Get a link code”."}
        return {"ok": True, "reason": f"{label} key checked and saved in your Keychain."}

    def import_contacts(self, path: str) -> dict[str, Any]:
        """Windows: copy a contacts file (vCard, e.g. Google Contacts > Export > vCard) into the data folder for name lookups."""
        from .tools import messaging

        p = Path(path)
        if p.suffix.lower() not in (".vcf", ".vcard") or not p.is_file():
            return {"ok": False, "reason": "Choose a .vcf contacts file (Google Contacts: Export → vCard)."}
        if p.stat().st_size > 20_000_000:
            return {"ok": False, "reason": "That file is too large to be a contacts file."}
        text = p.read_text(encoding="utf-8", errors="replace")
        rows = messaging.parse_vcards(text)
        if not rows:
            return {"ok": False, "reason": "No names with phone numbers were found in that file. Nothing changed."}
        messaging.vcard_path().write_text(text, encoding="utf-8")
        messaging._names_cache = None
        people = len({r[0] for r in rows})
        self.log.record("contacts.imported", people=people)  # the count only, never the names
        return {"ok": True, "reason": f"Imported {people} contacts. FRIDAY can now message them by name."}

    async def telegram_link_code(self) -> dict[str, Any]:
        """A one-time code the owner sends to their bot as /link CODE (single use, valid 5 minutes)."""
        if self.devices.suspended:
            return {"ok": False, "reason": "Remote control is suspended after an emergency stop. Resume it first."}
        try:
            me = await self.telegram.me()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "reason": f"Telegram: {str(e)[:160]}"}
        code, _ = self.devices.new_code()
        return {"ok": True, "reason": f"In Telegram, open @{me.get('username')} and send: /link {code}  (single use, valid 5 minutes)"}

    def set_kill_phrase(self, phrase: str, again: str) -> dict[str, Any]:
        if phrase != again:
            return {"ok": False, "reason": "The two phrases did not match. Nothing changed."}
        try:
            self.kill.set_phrase(phrase)
        except ValueError as e:
            return {"ok": False, "reason": str(e)}
        return {"ok": True, "reason": "Kill phrase saved (stored only as a salted hash; it cannot be read back)"}

    def _register_memory_tools(self) -> None:
        async def remember(text: str) -> str:
            try:
                mid = await self.memory.remember(text)
            except MemoryRefused as e:
                raise ValueError(str(e)) from None
            return f"Remembered (#{mid})"

        async def recall(query: str) -> Any:
            return {"memories": await self.memory.recall(query, 6)}

        async def forget(id: int) -> str:
            return "Forgotten" if self.memory.forget(int(id)) else "No such memory"

        obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
        reg = self.registry
        reg.register(ToolSpec("memory_remember", Tier.FREE, "Save a fact or preference about the user for the future. Never store passwords, keys or ID numbers.", lambda a: f"Remember: {a.get('text')}", None, obj({"text": {"type": "string"}}, ["text"]), remember))
        reg.register(ToolSpec("memory_recall", Tier.FREE, "Search what you remember about the user.", lambda a: f"Recall: {a.get('query')}", None, obj({"query": {"type": "string"}}, ["query"]), recall))
        reg.register(ToolSpec("memory_forget", Tier.FREE, "Delete one memory by its id.", lambda a: f"Forget memory #{a.get('id')}", None, obj({"id": {"type": "integer"}}, ["id"]), forget))

    def _register_agents(self) -> None:
        async def briefing() -> Any:
            out: dict[str, Any] = {}
            for name, fn in (("calendar", calendar_today), ("reminders", reminders_list)):
                try:
                    out[name] = {"unavailable": "not on Windows yet"} if IS_WIN else await fn()
                except Exception as e:
                    out[name] = {"unavailable": str(e)}
            from .tools.builtin import time_now

            if IS_WIN:
                from .tools.win import system_battery
            else:
                from .tools.builtin import system_battery

            out["time"] = await time_now()
            out["battery"] = await system_battery()
            return out

        async def research(question: str) -> str:
            sub = Agent(self.registry, self.policy, self.log, self.agent.address)
            sub.provider = self.agent.provider
            sub.allowed = {"web_search", "web_fetch"}
            sub.emit = self.agent.emit
            sub.system_extra = "You are a research sub-agent. Search, read two or three sources, and answer the question in at most four sentences, naming the sources by site."
            return await sub.run(question, "now")

        obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
        self.registry.register(ToolSpec("daily_briefing", Tier.FREE, "Gather today's date/time, battery, calendar events and open reminders for a spoken briefing.", None, None, obj({}), briefing))
        self.registry.register(
            ToolSpec("research_agent", Tier.FREE, "Delegate a web research question to a specialist sub-agent that can only search and read the web, and return its summary.", lambda a: f"Research: {a.get('question')}", None, obj({"question": {"type": "string"}}, ["question"]), research)
        )

    async def workspace(self, kind: str, path: str) -> dict[str, Any]:
        """Direct (UI-initiated) read-only workspace data. Uses the same path rules as the tools."""
        if self.kill.active:
            raise PermissionError("kill switch active")
        self.log.record("workspace", kind=kind, path=path)
        if kind == "files":
            return workspace_tools.browse(path)
        if kind == "coding":
            return await workspace_tools.project(path)
        raise ValueError("unknown workspace")

    def _register_ui_tool(self) -> None:
        modes = ["assistant", "focus", "voice", "research", "coding", "automation", "globe", "files"]

        async def ui_mode(mode: str) -> str:
            if mode not in modes:
                raise ValueError(f"unknown mode; choose one of {modes}")
            self.ui_event({"type": "ui", "mode": mode})
            return f"Switched the interface to {mode} mode"

        self._globe: list[dict[str, Any]] = []
        self.globe_points = lambda: self._globe  # noqa: E731 (read by the server for the hello message)

        async def globe_mark(label: str, lat: float, lon: float) -> str:
            lat, lon = float(lat), float(lon)
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("latitude must be -90..90 and longitude -180..180")
            self._globe = [*self._globe, {"label": str(label)[:40], "lat": lat, "lon": lon}][-24:]
            self.ui_event({"type": "globe", "points": self._globe})
            return f"Marked {label} on the globe"

        async def globe_clear() -> str:
            self._globe = []
            self.ui_event({"type": "globe", "points": []})
            return "Cleared the globe"

        self.registry.register(
            ToolSpec(
                "globe_mark",
                Tier.FREE,
                "Mark a place on the holographic globe. Only mark places the user named; give the best-known latitude and longitude.",
                lambda a: f"Mark {a.get('label')} on the globe",
                None,
                {"type": "object", "properties": {"label": {"type": "string"}, "lat": {"type": "number"}, "lon": {"type": "number"}}, "required": ["label", "lat", "lon"]},
                globe_mark,
            )
        )
        self.registry.register(ToolSpec("globe_clear", Tier.FREE, "Remove all marked places from the globe.", None, None, {"type": "object", "properties": {}}, globe_clear))
        self.registry.register(
            ToolSpec(
                "ui_mode",
                Tier.FREE,
                "Change the FRIDAY screen mode: assistant (default), focus (hide everything but the reactor), voice, research, coding, automation, globe.",
                lambda a: f"Switch to {a.get('mode')} mode",
                None,
                {"type": "object", "properties": {"mode": {"type": "string", "enum": modes}}, "required": ["mode"]},
                ui_mode,
            )
        )

    async def choose_provider(self) -> str:
        """Pick the model: a stored Gemini key first, then an Anthropic key (both cloud), else a local Ollama model, else none.
        JARVIS_PROVIDER=gemini|anthropic|ollama forces one; JARVIS_GEMINI_MODEL overrides the Gemini model."""
        gemini_key = anthropic_key = None
        try:
            import keyring

            gemini_key = keyring.get_password("JARVIS", "gemini-api-key")
            anthropic_key = keyring.get_password("JARVIS", "anthropic-api-key")
        except Exception:
            pass
        want = os.environ.get("JARVIS_PROVIDER") or str(self.vault.get("provider_pref", "auto"))
        if gemini_key and want in ("auto", "gemini"):
            self.egress.allow(GEMINI_HOST)
            self.agent.provider = GeminiProvider(self.egress.client(), gemini_key, os.environ.get("JARVIS_GEMINI_MODEL") or str(self.vault.get("gemini_model") or GEMINI_MODEL), fallbacks=_fallbacks())
        elif anthropic_key and want in ("auto", "anthropic"):
            self.egress.allow("api.anthropic.com")
            self.agent.provider = AnthropicProvider(self.egress.client(), anthropic_key)
        else:
            client = self.egress.client()
            model = await OllamaProvider.discover(client)
            self.agent.provider = OllamaProvider(client, model) if model else None
        name = self.agent.provider.name if self.agent.provider else "none"
        self.log.record("brain.provider", provider=name)
        return name

    def _register_demo_tools(self) -> None:
        """Harmless tools, one per tier, so the confirmation UI can be tried end to end."""
        self.registry.register(ToolSpec("demo_free", Tier.FREE, "Does nothing; always allowed."))
        self.registry.register(ToolSpec("demo_confirm", Tier.CONFIRM, "Needs a click to confirm.", lambda a: f"Demo action needing confirmation: {a.get('note', '')}"))
        self.registry.register(ToolSpec("demo_strong", Tier.STRONG, "Needs Touch ID.", lambda a: f"Demo action needing Touch ID: {a.get('note', '')}"))
        self.registry.register(ToolSpec("demo_never", Tier.NEVER, "Always refused."))

    async def run_tool(self, name: str, args: dict[str, Any], source: str = "ui") -> dict[str, Any]:
        d = await self.policy.authorize(name, args, source)
        if not d.allowed:
            return {"ok": False, "reason": d.reason, "tier": d.tier.name}
        # Tool implementations arrive in Phase 5; demo tools do nothing.
        return {"ok": True, "reason": d.reason, "tier": d.tier.name, "result": None}

    def write_token(self, base: Path | None = None) -> Path:
        """Publish the per-run WebSocket token where only this user (and the HUD) can read it."""
        path = (base or data_dir()) / "brain.token"
        path.write_text(self.token, encoding="utf-8")
        os.chmod(path, 0o600)
        return path
