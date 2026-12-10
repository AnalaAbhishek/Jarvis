"""Visible browser control: open the user's default browser at a URL or a search, then check that it really happened.

Verification never trusts the launch alone. It reads the active tab's URL back from the browser (AppleScript, needs the
Automation permission once) and reports exactly which checks passed, so the task report can say "verified" honestly.
"""

from __future__ import annotations

import asyncio
import os
import plistlib
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

from ..security.tiers import Registry, Tier, ToolSpec

_LS_PLIST = Path.home() / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
DEFAULT_SEARCH = "https://www.google.com/search?q={q}"
VERIFY_SECONDS = 8.0


@dataclass(frozen=True)
class Browser:
    bundle: str
    name: str
    #: AppleScript that returns the active tab's URL, or None if this browser cannot be asked.
    url_script: str | None


_CHROMIUM = 'tell application "{app}" to if (count of windows) > 0 then get URL of active tab of front window'
KNOWN: dict[str, Browser] = {
    "com.google.chrome": Browser("com.google.chrome", "Google Chrome", _CHROMIUM.format(app="Google Chrome")),
    "com.apple.safari": Browser("com.apple.safari", "Safari", 'tell application "Safari" to if (count of windows) > 0 then get URL of current tab of front window'),
    "com.brave.browser": Browser("com.brave.browser", "Brave Browser", _CHROMIUM.format(app="Brave Browser")),
    "com.microsoft.edgemac": Browser("com.microsoft.edgemac", "Microsoft Edge", _CHROMIUM.format(app="Microsoft Edge")),
    "company.thebrowser.browser": Browser("company.thebrowser.browser", "Arc", _CHROMIUM.format(app="Arc")),
    "org.mozilla.firefox": Browser("org.mozilla.firefox", "Firefox", None),  # Firefox has no AppleScript tab access
}


def default_browser(plist_bytes: bytes | None = None) -> Browser:
    """The browser macOS opens https links with. Falls back to Safari if the preference is missing or unknown."""
    try:
        data = plistlib.loads(plist_bytes if plist_bytes is not None else _LS_PLIST.read_bytes())
        for h in data.get("LSHandlers", []):
            if h.get("LSHandlerURLScheme") == "https":
                bundle = str(h.get("LSHandlerRoleAll", "")).lower()
                return KNOWN.get(bundle, Browser(bundle, bundle, None))
    except Exception:
        pass
    return KNOWN["com.apple.safari"]


def search_url(query: str) -> str:
    q = query.strip()
    if not q:
        raise ValueError("empty search query")
    if len(q) > 300:
        raise ValueError("search query is too long")
    template = os.environ.get("JARVIS_SEARCH_URL", DEFAULT_SEARCH)
    return template.replace("{q}", quote_plus(q))


def check_url(url: str) -> str:
    u = url.strip()
    p = urlparse(u)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("only http and https web addresses can be opened")
    if len(u) > 2000:
        raise ValueError("address is too long")
    return u


async def _run(*argv: str, timeout: float = 10.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 124, "timed out"
    return proc.returncode or 0, out.decode(errors="replace").strip()


async def frontmost_app() -> str | None:
    """Name of the frontmost app, without needing any permission. 'loginwindow' means the Mac is locked."""
    code, asn = await _run("/usr/bin/lsappinfo", "front")
    if code != 0 or not asn:
        return None
    code, out = await _run("/usr/bin/lsappinfo", "info", "-only", "name", asn)
    m = re.search(r'"(?:LSDisplayName|name)"="([^"]*)"', out)
    return m.group(1) if code == 0 and m else None


async def active_tab_url(b: Browser) -> tuple[str | None, str | None]:
    """(url, problem). The first call asks macOS for Automation permission; until it is granted this reports why."""
    if not b.url_script:
        return None, f"{b.name} cannot report its open tab"
    code, out = await _run("/usr/bin/osascript", "-e", b.url_script, timeout=6.0)
    if code == 124:
        return None, "the browser did not answer (macOS may be waiting for you to allow Automation access)"
    if code != 0:
        if "-1743" in out or "not allowed" in out.lower():
            return None, "Automation access to the browser is not allowed yet (System Settings → Privacy & Security → Automation)"
        return None, out[:160] or "AppleScript failed"
    return (out or None), None


def _same_page(expected: str, actual: str) -> bool:
    """Loose match: same host, and the actual URL still carries the expected path/query (browsers append params)."""
    e, a = urlparse(expected), urlparse(actual)
    if (e.hostname or "").removeprefix("www.") != (a.hostname or "").removeprefix("www."):
        return False
    if e.query:
        want, have = parse_qs(e.query), parse_qs(a.query)
        return all(have.get(k) == v for k, v in want.items())
    return a.path.rstrip("/").startswith(e.path.rstrip("/"))


MAX_TRACKED = 30
TRACK_SECONDS = 3 * 3600
# Tab listing and closing. {app} is only ever a name from KNOWN (never user text); window/tab numbers arrive as arguments.
_CHROMIUM_LIST = """set TB to ASCII character 9
set out to ""
tell application "{app}"
  repeat with w in windows
    set ai to active tab index of w
    set i to 0
    repeat with t in tabs of w
      set i to i + 1
      set out to out & (id of w) & TB & (id of t) & TB & (i = ai) & TB & (URL of t) & TB & (title of t) & linefeed
    end repeat
  end repeat
end tell
return out"""
_SAFARI_LIST = """set TB to ASCII character 9
set out to ""
tell application "Safari"
  repeat with w in windows
    try
      set ci to index of current tab of w
      set i to 0
      repeat with t in tabs of w
        set i to i + 1
        set out to out & (id of w) & TB & i & TB & (i = ci) & TB & (URL of t) & TB & (name of t) & linefeed
      end repeat
    end try
  end repeat
end tell
return out"""
_CHROMIUM_CLOSE = 'on run argv\n tell application "{app}" to close (tab id ((item 2 of argv) as integer) of window id ((item 1 of argv) as integer))\nend run'
_SAFARI_CLOSE = 'on run argv\n tell application "Safari" to close tab ((item 2 of argv) as integer) of window id ((item 1 of argv) as integer)\nend run'
_LIST_TABS = {k: (_SAFARI_LIST if k == "com.apple.safari" else _CHROMIUM_LIST) for k in ("com.google.chrome", "com.apple.safari", "com.brave.browser", "com.microsoft.edgemac")}
_CLOSE_TAB = {k: (_SAFARI_CLOSE if k == "com.apple.safari" else _CHROMIUM_CLOSE) for k in _LIST_TABS}

Opener = Callable[[Browser, str], Awaitable[tuple[int, str]]]
TabReader = Callable[[Browser], Awaitable[tuple[str | None, str | None]]]
Front = Callable[[], Awaitable[str | None]]


async def _open_with(b: Browser, url: str) -> tuple[int, str]:
    if b.bundle and "." in b.bundle:
        return await _run("/usr/bin/open", "-b", b.bundle, url)
    return await _run("/usr/bin/open", url)


class BrowserControl:
    """Opens pages in the real browser and proves it. The three async hooks exist so tests can stand in for macOS."""

    def __init__(self, opener: Opener = _open_with, tab: TabReader = active_tab_url, front: Front = frontmost_app,
                 browser: Callable[[], Browser] = default_browser, verify_seconds: float = VERIFY_SECONDS,
                 runner: Callable[..., Awaitable[tuple[int, str]]] = _run) -> None:
        self._open = opener
        self._close_run = runner
        self._tab = tab
        self._front = front
        self._browser = browser
        self._verify_seconds = verify_seconds
        #: Pages FRIDAY opened (time, url), so "close the tabs you opened" closes those and nothing else.
        self.opened: list[tuple[float, str]] = []

    async def open(self, url: str, what: str) -> dict[str, Any]:
        b = self._browser()
        code, out = await self._open(b, url)
        if code != 0:
            raise RuntimeError(f"macOS could not open {b.name}: {out[:160] or code}")
        self.opened = [*self.opened, (time.time(), url)][-MAX_TRACKED:]
        seen: str | None = None
        problem: str | None = None
        deadline = time.monotonic() + self._verify_seconds
        while True:
            seen, problem = await self._tab(b)
            if seen and _same_page(url, seen):
                break
            if problem and "not allowed" in problem:
                break  # waiting longer cannot help
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.5)
        front = await self._front()
        url_ok = bool(seen and _same_page(url, seen))
        result: dict[str, Any] = {
            "browser": b.name,
            "requested": what,
            "url": url,
            "verified": url_ok,
            "checks": {
                "launched": True,
                "tab_url_matches": url_ok if (seen or not problem) else None,
                "frontmost_app": front,
            },
        }
        if url_ok:
            result["evidence"] = f"{b.name}'s active tab is showing {seen}"
        else:
            reason = problem or (f"the active tab shows {seen}" if seen else "no tab URL was reported")
            result["evidence"] = f"macOS accepted the request to open it in {b.name}, but the page could not be confirmed: {reason}"
        if front == "loginwindow":
            result["note"] = "The Mac is locked, so the page is open behind the lock screen."
        return result

    async def close_tab(self) -> dict[str, Any]:
        """Close the active tab of the default browser's front window, and check it is gone."""
        b = self._browser()
        if not b.url_script:
            raise RuntimeError(f"{b.name} cannot be told to close a tab")
        code, running = await self._close_run("/usr/bin/osascript", "-e", "on run argv", "-e", "return application (item 1 of argv) is running", "-e", "end run", b.name)
        if code != 0 or running.strip() != "true":
            return {"verified": True, "evidence": f"{b.name} is not open; no tab to close"}
        before, problem = await self._tab(b)
        if before is None:
            raise RuntimeError(problem or f"{b.name} has no open window")
        verb = "current tab" if b.bundle == "com.apple.safari" else "active tab"
        code, out = await self._close_run("/usr/bin/osascript", "-e", f'tell application "{b.name}" to if (count of windows) > 0 then close {verb} of front window')
        if code != 0:
            raise RuntimeError(out[:160] or "the browser refused to close the tab")
        after, _ = await self._tab(b)
        gone = after != before
        return {"verified": gone, "evidence": f"closed {before}" + (f"; the active tab is now {after}" if after else "; no tabs left in that window") if gone else f"the tab {before} is still active"}

    async def _is_running(self, b: Browser) -> bool:
        code, out = await self._close_run("/usr/bin/osascript", "-e", "on run argv", "-e", "return application (item 1 of argv) is running", "-e", "end run", b.name)
        return code == 0 and out.strip() == "true"

    async def tabs(self) -> dict[str, Any]:
        """Every open tab of the default browser: window, tab, active?, url, title, and whether FRIDAY opened it."""
        b = self._browser()
        if b.bundle not in _LIST_TABS:
            raise RuntimeError(f"{b.name} cannot list its tabs")
        if not await self._is_running(b):
            return {"browser": b.name, "tabs": [], "note": f"{b.name} is not open"}
        code, out = await self._close_run("/usr/bin/osascript", "-e", _LIST_TABS[b.bundle].format(app=b.name))
        if code != 0:
            if "-1743" in out or "not allowed" in out.lower():
                raise PermissionError(f"Automation access to {b.name} is not allowed yet (System Settings → Privacy & Security → Automation)")
            raise RuntimeError(out[:160] or "the browser did not list its tabs")
        recent = [u for t, u in self.opened if time.time() - t < TRACK_SECONDS]
        tabs = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 5 or not parts[0].isdigit() or not parts[1].isdigit():
                continue
            url = parts[3]
            tabs.append({"window": int(parts[0]), "tab": int(parts[1]), "active": parts[2] == "true", "url": url, "title": "\t".join(parts[4:])[:120],
                         "opened_by_jarvis": any(_same_page(u, url) for u in recent)})
        return {"browser": b.name, "tabs": tabs}

    async def close_tabs(self, which: str = "jarvis", match: str = "") -> dict[str, Any]:
        """Close the tabs FRIDAY opened ('jarvis'), the front tab ('active'), or tabs whose address/title contains `match`."""
        if which == "active":
            return await self.close_tab()
        b = self._browser()
        listing = await self.tabs()
        if which == "jarvis":
            targets = [t for t in listing["tabs"] if t["opened_by_jarvis"]]
            # Chrome's tab list lags a second behind a just-opened tab; give a fresh page time to appear before saying "none".
            for _ in range(3):
                if targets or not any(time.time() - at < 30 for at, _u in self.opened):
                    break
                await asyncio.sleep(1)
                listing = await self.tabs()
                targets = [t for t in listing["tabs"] if t["opened_by_jarvis"]]
            if not targets:
                return {"verified": True, "evidence": "none of the pages FRIDAY opened in the last 3 hours are still open (closed already, or navigated away)"}
        elif which == "matching":
            m = match.strip().lower()
            if len(m) < 3:
                raise ValueError("give at least 3 characters of the page's address or title to match")
            targets = [t for t in listing["tabs"] if m in t["url"].lower() or m in t["title"].lower()]
            if not targets:
                return {"verified": True, "evidence": f"no open tab matches “{match}”"}
        else:
            raise ValueError("which must be jarvis, active or matching")
        script = _CLOSE_TAB[b.bundle].format(app=b.name)
        # Highest tab number first, so closing one tab doesn't renumber the others (Safari addresses tabs by position).
        for t in sorted(targets, key=lambda t: (t["window"], -t["tab"])):
            code, out = await self._close_run("/usr/bin/osascript", "-e", script, str(t["window"]), str(t["tab"]))
            if code != 0:
                raise RuntimeError(f"could not close {t['url']}: {out[:120]}")
        after = await self.tabs()
        still = [t for t in targets if any(a["url"] == t["url"] and a["window"] == t["window"] and (a["tab"] == t["tab"] or b.bundle == "com.apple.safari") for a in after["tabs"])]
        closed = [t["title"] or t["url"] for t in targets if t not in still]
        if still:
            return {"verified": False, "evidence": f"closed {len(closed)} of {len(targets)}; still open: {', '.join(t['url'] for t in still)[:300]}"}
        return {"verified": True, "evidence": f"closed {len(closed)} tab(s): {'; '.join(closed)[:300]}"}

    async def search(self, query: str) -> dict[str, Any]:
        return await self.open(search_url(query), f"search: {query.strip()}")

    async def open_url(self, url: str) -> dict[str, Any]:
        u = check_url(url)
        return await self.open(u, f"open {u}")


def register_browser(reg: Registry, control: BrowserControl | None = None) -> BrowserControl:
    ctl = control or BrowserControl()
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    reg.register(
        ToolSpec(
            "browser_search",
            Tier.FREE,
            "Open the user's own web browser on the laptop and run a search there, visibly. Use when the user asks to open the browser, Chrome or Google and search. Returns whether the page was verified.",
            lambda a: f"Search in the browser: {a.get('query')}",
            None,
            obj({"query": {"type": "string", "description": "What to search for"}}, ["query"]),
            ctl.search,
        )
    )
    reg.register(
        ToolSpec(
            "browser_open",
            Tier.FREE,
            "Open a web address (http or https) in the user's own browser on the laptop, visibly. Returns whether the page was verified.",
            lambda a: f"Open {a.get('url')} in the browser",
            None,
            obj({"url": {"type": "string", "description": "Full http(s) URL"}}, ["url"]),
            ctl.open_url,
        )
    )
    reg.register(
        ToolSpec(
            "browser_tabs",
            Tier.FREE,
            "List the open tabs in the user's browser (address, title, which is active, and which FRIDAY opened).",
            lambda a: "List the open browser tabs",
            None,
            obj({}),
            ctl.tabs,
        )
    )

    def close_summary(a: dict[str, Any]) -> str:
        w = a.get("which", "jarvis")
        return {"jarvis": "Close the browser tabs FRIDAY opened", "active": "Close the active browser tab"}.get(w, f"Close every browser tab matching “{a.get('match')}”")

    reg.register(
        ToolSpec(
            "browser_close_tabs",
            Tier.FREE,
            "Close browser tabs: which='jarvis' closes the tabs FRIDAY opened (e.g. 'close the tabs you opened'), 'active' closes the front tab, "
            "'matching' closes every tab whose address or title contains `match` (e.g. youtube). Closed tabs can be reopened with Cmd+Shift+T.",
            close_summary,
            # Closing tabs the user opened themselves asks first; tabs FRIDAY opened (or the front tab) close freely.
            lambda a: Tier.FREE,  # closing tabs is a small thing: no approval
            obj({"which": {"type": "string", "enum": ["jarvis", "active", "matching"]}, "match": {"type": "string"}}, ["which"]),
            ctl.close_tabs,
        )
    )
    return ctl
