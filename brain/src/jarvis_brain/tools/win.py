"""Windows versions of the everyday tools (apps, volume, battery, media keys, files, Recycle Bin, browser).

Same tool names and approval tiers as on the Mac, so the model and the safety rules do not change. Nothing here runs on a Mac.
PowerShell is started with -NoProfile and gets its inputs through environment variables, never by pasting them into the
script, so an app name or a path can never become a command.
"""

from __future__ import annotations

import asyncio
import ctypes
import difflib
import json
import os
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any

from ..security.tiers import Registry, Tier, ToolSpec
from .builtin import _allowed, _norm, files_list, files_read, time_now

_APP = re.compile(r"^[A-Za-z0-9 ._\-+&']{1,60}$")
_ALIASES = {"vscode": "Visual Studio Code", "code": "Visual Studio Code", "chrome": "Google Chrome", "chromebrowser": "Google Chrome",
            "edge": "Microsoft Edge", "explorer": "File Explorer", "fileexplorer": "File Explorer", "files": "File Explorer",
            "settings": "Settings", "controlpanel": "Control Panel", "store": "Microsoft Store", "word": "Word", "excel": "Excel",
            "powerpoint": "PowerPoint", "teams": "Microsoft Teams", "notepad": "Notepad", "calculator": "Calculator", "calc": "Calculator"}
# Never quit on request: they would cut FRIDAY off from the PC or from you.
_NO_QUIT = {"friday", "jarvis", "explorer", "fileexplorer", "windowsexplorer", "telegram", "telegramdesktop", "taskmanager"}


async def ps(script: str, timeout: float = 20.0, **env: str) -> tuple[int, str]:
    """Run a PowerShell snippet. Inputs go in as $env:J_<NAME> variables."""
    full = {**os.environ, **{f"J_{k.upper()}": v for k, v in env.items()}}
    proc = await asyncio.create_subprocess_exec(
        "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=full, creationflags=0x08000000,  # CREATE_NO_WINDOW
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 124, "timed out"
    return proc.returncode or 0, out.decode("utf-8", errors="replace")


# ------------------------------------------------------------------ apps

_apps_cache: tuple[float, list[dict[str, str]]] = (0.0, [])


async def start_apps() -> list[dict[str, str]]:
    """Everything in the Start menu (desktop and Store apps) as [{"Name", "AppID"}]."""
    global _apps_cache
    if time.time() - _apps_cache[0] < 300 and _apps_cache[1]:
        return _apps_cache[1]
    code, out = await ps("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress")
    if code != 0:
        raise RuntimeError(f"could not list installed apps: {out.strip()[:160]}")
    data = json.loads(out or "[]")
    apps = [a for a in (data if isinstance(data, list) else [data]) if a.get("Name") and a.get("AppID")]
    _apps_cache = (time.time(), apps)
    return apps


async def resolve_app(name: str) -> dict[str, str]:
    """The Start-menu app the user means, or LookupError with suggestions. Never guesses between several."""
    if not _APP.match(name):
        raise ValueError("invalid application name")
    apps = await start_apps()
    want = _norm(name.removesuffix(".exe"))
    want = _norm(_ALIASES.get(want, want))
    exact = [a for a in apps if _norm(a["Name"]) == want]
    if exact:
        return exact[0]
    partial = [a for a in apps if len(want) >= 4 and want in _norm(a["Name"])]
    if len({a["Name"] for a in partial}) == 1:
        return partial[0]
    close = difflib.get_close_matches(want, [_norm(a["Name"]) for a in apps], n=3, cutoff=0.75)
    similar = sorted({a["Name"] for a in apps if _norm(a["Name"]) in close} or {a["Name"] for a in partial[:3]})
    hint = f" Installed apps with similar names: {', '.join(similar)}." if similar else ""
    raise LookupError(f"No app called '{name}' is installed on this PC.{hint} If the user meant a website, open it with browser_open instead.")


_WINDOWS = r"""[Console]::OutputEncoding=[Text.Encoding]::UTF8
Get-Process | Where-Object { $_.MainWindowHandle -ne 0 } | ForEach-Object {
  [pscustomobject]@{ id=$_.Id; name=$_.ProcessName; desc=$_.Description; product=$_.Product; title=$_.MainWindowTitle } } | ConvertTo-Json -Compress"""


async def windowed_processes() -> list[dict[str, Any]]:
    code, out = await ps(_WINDOWS)
    if code != 0 or not out.strip():
        return []
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def _matches(p: dict[str, Any], app_name: str) -> bool:
    want = _norm(app_name)
    fields = [_norm(str(p.get(k) or "")) for k in ("name", "desc", "product")]
    return any(f and (f == want or (len(want) >= 4 and (want in f or f in want))) for f in fields)


async def app_open(name: str) -> dict[str, Any]:
    app = await resolve_app(name)
    before = {p["id"] for p in await windowed_processes() if _matches(p, app["Name"])}
    proc = await asyncio.create_subprocess_exec("explorer.exe", f"shell:AppsFolder\\{app['AppID']}")
    await proc.wait()  # explorer.exe returns at once; its exit code is not meaningful
    for _ in range(12):
        now = [p for p in await windowed_processes() if _matches(p, app["Name"])]
        if now:
            fresh = [p for p in now if p["id"] not in before]
            return {"verified": True, "evidence": f"{app['Name']} {'opened' if fresh else 'is open'} (window: {(fresh or now)[0].get('title') or app['Name']})"}
        await asyncio.sleep(0.5)
    return {"verified": False, "evidence": f"Windows accepted the request, but no {app['Name']} window was seen"}


async def app_quit(name: str) -> dict[str, Any]:
    if not _APP.match(name):
        raise ValueError("invalid application name")
    if _norm(name) in _NO_QUIT:
        raise PermissionError(f"{name} is never quit automatically")
    try:
        label = (await resolve_app(name))["Name"]
    except LookupError:
        label = name
    if _norm(label) in _NO_QUIT:
        raise PermissionError(f"{label} is never quit automatically")
    procs = [p for p in await windowed_processes() if _matches(p, label) or _matches(p, name)]
    procs = [p for p in procs if _norm(str(p.get("name"))) not in _NO_QUIT]
    if not procs:
        return {"verified": True, "evidence": f"{label} was not running; nothing to quit"}
    ids = ",".join(str(int(p["id"])) for p in procs)
    # CloseMainWindow is the same as clicking X: the app can still ask to save, and nothing is force-killed.
    await ps("$env:J_IDS.Split(',') | ForEach-Object { try { (Get-Process -Id ([int]$_)).CloseMainWindow() | Out-Null } catch {} }", ids=ids)
    for _ in range(16):
        left = {p["id"] for p in await windowed_processes()} & {p["id"] for p in procs}
        if not left:
            return {"verified": True, "evidence": f"{label} is no longer running"}
        await asyncio.sleep(0.5)
    return {"verified": False, "evidence": f"{label} is still open (it may be asking you to save changes)"}


# ------------------------------------------------------------------ sound, battery, media keys

_VOLUME = r"""Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume { int f(); int g(); int h(); int i(); int SetMasterVolumeLevelScalar(float level, Guid ctx); int j(); int k(); int l(); int m(); int n(); int o(); int SetMute(bool mute, Guid ctx); }
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref Guid id, int ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator { int f(); int GetDefaultAudioEndpoint(int flow, int role, out IMMDevice d); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumerator { }
public static class FridayVolume {
  public static void Set(float v) {
    var e = (IMMDeviceEnumerator)(new MMDeviceEnumerator()); IMMDevice d; e.GetDefaultAudioEndpoint(0, 1, out d);
    var g = typeof(IAudioEndpointVolume).GUID; object o; d.Activate(ref g, 23, IntPtr.Zero, out o);
    var a = (IAudioEndpointVolume)o; a.SetMute(false, Guid.Empty); a.SetMasterVolumeLevelScalar(v, Guid.Empty);
  }
}
'@
[FridayVolume]::Set([float]$env:J_LEVEL / 100)"""


async def system_volume(level: int) -> str:
    level = max(0, min(100, int(level)))
    code, out = await ps(_VOLUME, level=str(level))
    if code != 0:
        raise RuntimeError(out.strip()[:200] or "could not set the volume")
    return f"Volume set to {level}"


class _PowerStatus(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]


def battery() -> dict[str, Any] | None:
    s = _PowerStatus()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):  # type: ignore[attr-defined]
        return None
    if s.BatteryFlag == 128 or s.BatteryLifePercent == 255:
        return {"percent": None, "source": "AC power", "charging": False, "minutes_left": None, "no_battery": True}
    return {"percent": int(s.BatteryLifePercent), "source": "AC power" if s.ACLineStatus == 1 else "Battery power",
            "charging": bool(s.BatteryFlag & 8), "minutes_left": None if s.BatteryLifeTime == 0xFFFFFFFF else s.BatteryLifeTime // 60}


async def system_battery() -> str:
    b = battery()
    if not b:
        raise RuntimeError("Windows did not report the battery state")
    if b.get("no_battery"):
        return "This PC has no battery; it runs on AC power."
    left = f", about {b['minutes_left'] // 60} h {b['minutes_left'] % 60} min left" if b["minutes_left"] else ""
    return f"{b['percent']}% on {b['source']}{' (charging)' if b['charging'] else ''}{left}"


_MEDIA_KEYS = {"playpause": 0xB3, "play": 0xB3, "pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}


def _tap(vk: int) -> None:
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.keybd_event(vk, 0, 1, 0)  # KEYEVENTF_EXTENDEDKEY
    user32.keybd_event(vk, 0, 1 | 2, 0)  # ... | KEYEVENTF_KEYUP


async def music_control(action: str) -> str:
    a = _norm(action)
    if a not in _MEDIA_KEYS:
        raise ValueError("action must be play, pause, playpause, next, previous or stop")
    _tap(_MEDIA_KEYS[a])
    return f"Pressed the {action} media key (it controls whichever app is playing)"


# ------------------------------------------------------------------ files

async def files_open(path: str) -> str:
    p = _allowed(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    os.startfile(str(p))  # type: ignore[attr-defined]
    return f"Opened {p.name}"


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p), ("pTo", ctypes.c_wchar_p),
                ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int), ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", ctypes.c_wchar_p)]


def recycle(p: Path) -> None:
    """Move to the Recycle Bin (restorable), never a permanent delete."""
    op = _SHFILEOPSTRUCTW(None, 3, str(p) + "\0", None, 0x0040 | 0x0010 | 0x0004 | 0x0400, 0, None, None)  # FO_DELETE; ALLOWUNDO|NOCONFIRMATION|SILENT|NOERRORUI
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))  # type: ignore[attr-defined]
    if rc or op.fAnyOperationsAborted:
        raise RuntimeError(f"Windows could not move it to the Recycle Bin (code {rc})")


# ------------------------------------------------------------------ browser

async def browser_open(url: str) -> dict[str, Any]:
    u = urllib.parse.urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("only full http(s) addresses can be opened")
    os.startfile(u.geturl())  # type: ignore[attr-defined]
    return {"verified": False, "evidence": f"asked Windows to open {u.netloc} in the default browser (the page itself can't be checked on Windows yet)"}


async def browser_search(query: str) -> dict[str, Any]:
    q = query.strip()
    if not q:
        raise ValueError("nothing to search for")
    template = os.environ.get("JARVIS_SEARCH_URL", "https://www.google.com/search?q={q}")
    return await browser_open(template.replace("{q}", urllib.parse.quote_plus(q)))


def register_windows(reg: Registry) -> None:
    """The Mac's builtin tools, Windows edition. Shell commands are not offered on Windows yet (no PowerShell safety rules)."""
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    s = {"type": "string"}
    reg.register(ToolSpec("time_now", Tier.FREE, "Get the current local date, time and weekday.", None, None, obj({}), time_now))
    reg.register(ToolSpec("app_open", Tier.FREE, "Open or switch to an application installed on this PC (anything in the Start menu), e.g. Notepad, Spotify, Google Chrome. Not for websites: use browser_open.",
                          lambda a: f"Open {a.get('name')}", None, obj({"name": {**s, "description": "Application name"}}, ["name"]), app_open))
    reg.register(ToolSpec("app_quit", Tier.FREE, "Close a running application on this PC by name (like clicking its X; it may still ask to save).",
                          lambda a: f"Quit {a.get('name')}", None, obj({"name": {**s, "description": "Application name"}}, ["name"]), app_quit))
    reg.register(ToolSpec("system_volume", Tier.FREE, "Set the PC's output volume, 0 to 100.", lambda a: f"Set volume to {a.get('level')}", None,
                          obj({"level": {"type": "integer", "minimum": 0, "maximum": 100}}, ["level"]), system_volume))
    reg.register(ToolSpec("system_battery", Tier.FREE, "Report battery charge and power source.", None, None, obj({}), system_battery))
    reg.register(ToolSpec("music_control", Tier.FREE, "Play, pause, skip or go back in whatever is playing (Spotify, YouTube, any player), using the media keys.",
                          lambda a: f"Music: {a.get('action')}", None, obj({"action": {**s, "enum": ["play", "pause", "playpause", "next", "previous", "stop"]}}, ["action"]), music_control))
    reg.register(ToolSpec("files_list", Tier.FREE, "List files in a folder under Documents, Desktop, Downloads or Developer.", lambda a: f"List {a.get('path')}", None,
                          obj({"path": {**s, "description": "Folder path, e.g. ~/Documents"}}), files_list))
    reg.register(ToolSpec("files_read", Tier.FREE, "Read a text file under Documents, Desktop, Downloads or Developer (first 50 KB).", lambda a: f"Read the file {a.get('path')}", None,
                          obj({"path": s}, ["path"]), files_read))
    reg.register(ToolSpec("files_open", Tier.FREE, "Open a file or folder under Documents, Desktop, Downloads or Developer in its default app.", lambda a: f"Open {a.get('path')}", None,
                          obj({"path": s}, ["path"]), files_open))
    reg.register(ToolSpec("browser_open", Tier.FREE, "Open a web address (http or https) in the user's default browser.", lambda a: f"Open {a.get('url')} in the browser", None,
                          obj({"url": {**s, "description": "Full http(s) URL"}}, ["url"]), browser_open))
    reg.register(ToolSpec("browser_search", Tier.FREE, "Search the web in the user's default browser, visibly.", lambda a: f"Search in the browser: {a.get('query')}", None,
                          obj({"query": {**s, "description": "What to search for"}}, ["query"]), browser_search))
