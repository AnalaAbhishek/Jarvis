"""Built-in tools. Each one declares its tier; the policy engine enforces it before `fn` can run."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import re
from pathlib import Path
from typing import Any

from ..security.shell_risk import classify_shell
from ..security.tiers import Registry, Tier, ToolSpec

HOME = Path.home()
ROOTS = [HOME / "Documents", HOME / "Desktop", HOME / "Downloads", HOME / "Developer"]
if os.name == "nt":  # Windows often moves Documents and Desktop into OneDrive
    ROOTS += [p for p in (HOME / "OneDrive" / "Documents", HOME / "OneDrive" / "Desktop") if p.is_dir()]
MAX_READ = 50_000
MAX_LIST = 100
_APP = re.compile(r"^[A-Za-z0-9 ._\-]{1,60}$")


def _allowed(p: str) -> Path:
    path = Path(p).expanduser().resolve()
    if not any(path == r or path.is_relative_to(r) for r in ROOTS):
        raise PermissionError("path is outside Documents, Desktop, Downloads and Developer")
    if any(part.startswith(".") for part in path.relative_to(HOME).parts):
        raise PermissionError("hidden files and folders are off limits")
    return path


async def _run(*argv: str, timeout: float = 15.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=HOME)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 124, "timed out"
    return proc.returncode or 0, out.decode(errors="replace")


async def time_now() -> dict[str, str]:
    n = dt.datetime.now().astimezone()
    return {"iso": n.isoformat(timespec="seconds"), "weekday": n.strftime("%A"), "timezone": n.tzname() or ""}


async def app_running(name: str) -> bool:
    """Whether a Mac app is running, asked in a way that never launches it."""
    code, out = await _run("/usr/bin/osascript", "-e", "on run argv", "-e", "return application (item 1 of argv) is running", "-e", "end run", name)
    return code == 0 and out.strip() == "true"


APP_DIRS = [Path("/Applications"), Path("/Applications/Utilities"), Path("/System/Applications"), Path("/System/Applications/Utilities"), HOME / "Applications"]


# Everyday names for apps whose real names differ (keys are normalised: lowercase letters and digits only).
_ALIASES = {"vscode": "Visual Studio Code", "code": "Visual Studio Code", "settings": "System Settings", "systempreferences": "System Settings",
            "preferences": "System Settings", "appstore": "App Store", "chromebrowser": "Google Chrome"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def installed_apps() -> list[str]:
    names = {p.stem for d in APP_DIRS if d.is_dir() for p in d.glob("*.app")}
    return sorted(names, key=str.lower)


def resolve_app(name: str) -> str:
    """The installed app the user means ("chat gpt" -> "ChatGPT", "chrome" -> "Google Chrome"), or LookupError with suggestions.
    Never guesses between several apps, and never substitutes a different app."""
    if not _APP.match(name):
        raise ValueError("invalid application name")
    apps = installed_apps()
    want = _norm(name.removesuffix(".app"))
    want = _norm(_ALIASES.get(want, want))
    exact = [a for a in apps if _norm(a) == want]
    if exact:
        return exact[0]
    partial = [a for a in apps if len(want) >= 4 and want in _norm(a)]
    if len(partial) == 1:
        return partial[0]
    import difflib

    close = difflib.get_close_matches(want, [_norm(a) for a in apps], n=3, cutoff=0.75)
    similar = [a for a in apps if _norm(a) in close] or partial[:3]
    hint = f" Installed apps with similar names: {', '.join(similar)}." if similar else ""
    raise LookupError(f"No app called '{name}' is installed on this Mac.{hint} If the user meant a website (for example ChatGPT is chatgpt.com), open it with browser_open instead.")


async def app_open(name: str) -> dict[str, Any]:
    name = resolve_app(name)
    code, out = await _run("/usr/bin/open", "-a", name)
    if code != 0:
        raise RuntimeError(out.strip() or f"could not open {name}")
    for _ in range(10):
        if await app_running(name):
            return {"verified": True, "evidence": f"{name} is running"}
        await asyncio.sleep(0.5)
    return {"verified": False, "evidence": f"macOS accepted the request, but {name} was not seen running"}


# Quitting these would cut FRIDAY off from the Mac (or from you), so they are never quit on request.
_NO_QUIT = {"jarvis", "finder", "loginwindow", "dock", "systemuiserver", "tailscale", "telegram"}


async def app_quit(name: str) -> dict[str, Any]:
    if not _APP.match(name):
        raise ValueError("invalid application name")
    if name.strip().lower() in _NO_QUIT:
        raise PermissionError(f"{name} is never quit automatically")
    name = resolve_app(name)
    if name.lower() in _NO_QUIT:
        raise PermissionError(f"{name} is never quit automatically")
    if not await app_running(name):
        return {"verified": True, "evidence": f"{name} was not running; nothing to quit"}
    code, out = await _run("/usr/bin/osascript", "-e", "on run argv", "-e", "tell application (item 1 of argv) to quit", "-e", "end run", name, timeout=20)
    if code != 0:
        raise RuntimeError(out.strip()[:160] or f"{name} refused to quit")
    for _ in range(16):
        if not await app_running(name):
            return {"verified": True, "evidence": f"{name} is no longer running"}
        await asyncio.sleep(0.5)
    return {"verified": False, "evidence": f"{name} is still running (it may be asking you to save changes)"}


async def system_volume(level: int) -> str:
    level = max(0, min(100, int(level)))
    code, out = await _run("/usr/bin/osascript", "-e", f"set volume output volume {level}")
    if code != 0:
        raise RuntimeError(out.strip())
    return f"Volume set to {level}"


async def system_battery() -> str:
    _, out = await _run("/usr/bin/pmset", "-g", "batt")
    return out.strip()


async def files_list(path: str = "~/Documents") -> dict[str, Any]:
    p = _allowed(path)
    if not p.is_dir():
        raise NotADirectoryError(str(p))
    items = sorted(p.iterdir(), key=lambda x: x.name.lower())
    shown = [{"name": i.name + ("/" if i.is_dir() else ""), "bytes": i.stat().st_size if i.is_file() else None} for i in items if not i.name.startswith(".")]
    return {"path": str(p), "count": len(shown), "items": shown[:MAX_LIST], "truncated": len(shown) > MAX_LIST}


async def files_read(path: str) -> dict[str, Any]:
    p = _allowed(path)
    if not p.is_file():
        raise FileNotFoundError(str(p))
    data = p.read_bytes()[:MAX_READ]
    if b"\0" in data:
        raise ValueError("binary file")
    return {"path": str(p), "text": data.decode(errors="replace"), "truncated": p.stat().st_size > MAX_READ}


async def files_open(path: str) -> str:
    p = _allowed(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    code, out = await _run("/usr/bin/open", str(p))
    if code != 0:
        raise RuntimeError(out.strip())
    return f"Opened {p.name}"


async def shell_run(command: str) -> dict[str, Any]:
    code, out = await _run("/bin/zsh", "-c", command, timeout=30)
    return {"exit": code, "output": out[-3000:]}


def register_builtin(reg: Registry) -> None:
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    reg.register(ToolSpec("time_now", Tier.FREE, "Get the current local date, time and weekday.", None, None, obj({}), time_now))
    reg.register(
        ToolSpec("app_open", Tier.FREE, "Open or switch to an application installed on this Mac, e.g. Safari, Notes, Spotify. Not for websites: use browser_open for those.", lambda a: f"Open {a.get('name')}", None,
                 obj({"name": {"type": "string", "description": "Application name"}}, ["name"]), app_open)
    )
    reg.register(
        ToolSpec("app_quit", Tier.FREE, "Quit a Mac application by name (e.g. Safari, Google Chrome).",
                 lambda a: f"Quit {a.get('name')}", None, obj({"name": {"type": "string", "description": "Application name"}}, ["name"]), app_quit)
    )
    reg.register(
        ToolSpec("system_volume", Tier.FREE, "Set the Mac's output volume, 0 to 100.", lambda a: f"Set volume to {a.get('level')}", None,
                 obj({"level": {"type": "integer", "minimum": 0, "maximum": 100}}, ["level"]), system_volume)
    )
    reg.register(ToolSpec("system_battery", Tier.FREE, "Report battery charge and power source.", None, None, obj({}), system_battery))
    reg.register(
        ToolSpec("files_list", Tier.FREE, "List files in a folder under Documents, Desktop, Downloads or Developer.", lambda a: f"List {a.get('path')}", None,
                 obj({"path": {"type": "string", "description": "Folder path, e.g. ~/Documents"}}), files_list)
    )
    reg.register(
        ToolSpec("files_read", Tier.FREE, "Read a text file under Documents, Desktop, Downloads or Developer (first 50 KB).", lambda a: f"Read the file {a.get('path')}", None,
                 obj({"path": {"type": "string"}}, ["path"]), files_read)
    )
    reg.register(
        ToolSpec("files_open", Tier.FREE, "Open a file or folder under Documents, Desktop, Downloads or Developer in its default app.", lambda a: f"Open {a.get('path')}", None,
                 obj({"path": {"type": "string"}}, ["path"]), files_open)
    )
    reg.register(
        ToolSpec(
            "shell_run",
            Tier.CONFIRM,
            "Run a shell command in the user's home folder (zsh). Read-only commands run freely; anything that changes things asks the user first; destructive ones are refused.",
            lambda a: f"Run in Terminal: {a.get('command')}",
            lambda a: classify_shell(str(a.get("command", ""))),
            obj({"command": {"type": "string"}}, ["command"]),
            shell_run,
        )
    )
    _ = os  # keep import for future env-based tool config
