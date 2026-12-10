"""macOS app control via AppleScript. Values are passed as arguments (never spliced into script text), so they cannot inject code."""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

from ..security.tiers import Registry, Tier, ToolSpec

TIMEOUT = 25.0


async def osa(script: str, *args: str) -> str:
    proc = await asyncio.create_subprocess_exec("/usr/bin/osascript", "-e", script, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), TIMEOUT)
    except TimeoutError:
        proc.kill()
        raise RuntimeError("the app did not respond (it may be waiting for you to allow Automation access in System Settings)") from None
    if proc.returncode != 0:
        msg = err.decode(errors="replace").strip()
        if "-1743" in msg or "not allowed" in msg.lower():
            raise PermissionError("macOS has not allowed FRIDAY to control that app. Allow it in System Settings → Privacy & Security → Automation.")
        raise RuntimeError(msg[:200] or "AppleScript failed")
    return out.decode(errors="replace").strip()


CAL = """
on run
  set d0 to current date
  set time of d0 to 0
  set d1 to d0 + 1 * days
  set out to ""
  tell application "Calendar"
    repeat with c in calendars
      try
        set evs to (every event of c whose start date >= d0 and start date < d1)
        repeat with e in evs
          set out to out & (time string of (start date of e)) & " | " & (summary of e) & linefeed
        end repeat
      end try
    end repeat
  end tell
  return out
end run
"""
REM = """
tell application "Reminders"
  set out to ""
  repeat with r in (reminders whose completed is false)
    set out to out & (name of r) & linefeed
    if (length of out) > 1500 then exit repeat
  end repeat
  return out
end tell
"""


async def calendar_today() -> dict[str, Any]:
    raw = await osa(CAL)
    events = sorted(line.strip() for line in raw.splitlines() if line.strip())
    return {"date": dt.date.today().isoformat(), "events": events}


async def reminders_list() -> dict[str, Any]:
    raw = await osa(REM)
    return {"open": [x.strip() for x in raw.splitlines() if x.strip()][:25]}


async def reminders_add(title: str) -> str:
    await osa('on run argv\n tell application "Reminders" to make new reminder with properties {name:item 1 of argv}\nend run', title[:200])
    return f"Added reminder: {title}"


async def notes_create(title: str, body: str = "") -> str:
    await osa('on run argv\n tell application "Notes" to make new note with properties {name:item 1 of argv, body:item 2 of argv}\nend run', title[:120], body[:4000])
    return f"Created note: {title}"


_PLAYERS = ("Spotify", "Music")
# The player name must be literal for AppleScript to know "player state"; it is only ever one of _PLAYERS, never user text.
_STATE = 'tell application "{p}"\n set s to (player state as text)\n try\n  return s & "|" & (name of current track) & " by " & (artist of current track)\n end try\n return s & "|"\nend tell'


async def _running(app: str) -> bool:
    return (await osa('on run argv\n return application (item 1 of argv) is running\nend run', app)) == "true"


async def _player(app: str | None) -> str:
    """The player to use: the one named, else whichever is running (Spotify first), else Spotify if installed, else Music."""
    if app:
        for p in _PLAYERS:
            if p.lower() in app.lower() or (p == "Music" and "apple" in app.lower()):
                return p
        raise ValueError("only Spotify and Apple Music can be controlled")
    for p in _PLAYERS:
        if await _running(p):
            return p
    from .builtin import installed_apps

    return "Spotify" if "Spotify" in installed_apps() else "Music"


async def music_control(action: str, app: str = "", query: str = "") -> dict[str, Any]:
    """Play / pause / skip / now playing in Spotify or Apple Music, then read the player back to prove it."""
    verbs = {"play": "play", "pause": "pause", "toggle": "playpause", "next": "next track", "previous": "previous track"}
    p = await _player(app or None)
    if action == "search":
        if p != "Spotify" or not query.strip():
            raise ValueError("search needs a song/artist query and Spotify")
        from urllib.parse import quote

        await osa('on run argv\n open location (item 1 of argv)\nend run', "spotify:search:" + quote(query.strip()[:100]))
        return {"verified": False, "evidence": f"Spotify is showing search results for “{query.strip()}”. Starting a specific song needs Spotify's Web API (not connected), so press play on the one you want."}
    if action != "now_playing":
        if action not in verbs:
            raise ValueError("action must be play, pause, toggle, next, previous, now_playing or search")
        await osa(f'tell application "{p}" to {verbs[action]}')
        await asyncio.sleep(1.0)
    elif not await _running(p):
        return {"verified": True, "evidence": f"{p} is not open, so nothing is playing"}
    if p not in _PLAYERS:
        raise ValueError("unknown player")
    state, _, track = (await osa(_STATE.format(p=p))).partition("|")
    want = {"play": "playing", "pause": "paused", "next": "playing", "previous": "playing"}.get(action)
    ok = want is None or state == want
    now = f"{p} is {state}" + (f": {track}" if track else "")
    return {"verified": ok, "evidence": now if ok else f"asked to {action}, but {now}"}


async def message_send(to: str, text: str) -> str:
    await osa('on run argv\n tell application "Messages"\n set s to 1st service whose service type = iMessage\n send (item 2 of argv) to buddy (item 1 of argv) of s\n end tell\nend run', to[:80], text[:1000])
    return f"Sent a message to {to}"


def register_macos(reg: Registry) -> None:
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    reg.register(ToolSpec("calendar_today", Tier.FREE, "List today's calendar events.", None, None, obj({}), calendar_today))
    reg.register(ToolSpec("reminders_list", Tier.FREE, "List the user's open reminders.", None, None, obj({}), reminders_list))
    reg.register(ToolSpec("reminders_add", Tier.FREE, "Add a reminder.", lambda a: f"Add reminder: {a.get('title')}", None, obj({"title": {"type": "string"}}, ["title"]), reminders_add))
    reg.register(ToolSpec("notes_create", Tier.FREE, "Create a note in Notes.", lambda a: f"Create a note titled “{a.get('title')}”", None, obj({"title": {"type": "string"}, "body": {"type": "string"}}, ["title"]), notes_create))
    reg.register(
        ToolSpec("music_control", Tier.FREE,
                 "Control music in Spotify or Apple Music: play, pause, toggle, next, previous, now_playing, or search (Spotify: shows results for a song/artist; it cannot start a specific song). Uses whichever player is open (Spotify first) unless app is given.",
                 lambda a: f"{(a.get('app') or 'Music').title()}: {a.get('action')}" + (f" “{a.get('query')}”" if a.get("query") else ""), None,
                 obj({"action": {"type": "string", "enum": ["play", "pause", "toggle", "next", "previous", "now_playing", "search"]},
                      "app": {"type": "string", "description": "Spotify or Music (optional)"},
                      "query": {"type": "string", "description": "for search: song or artist"}}, ["action"]), music_control)
    )
    reg.register(
        ToolSpec("message_send", Tier.CONFIRM, "Send an iMessage. Asks the user to approve first (it goes to another person).", lambda a: f"Send “{a.get('text')}” to {a.get('to')} by iMessage", None,
                 obj({"to": {"type": "string", "description": "Phone number or email of the recipient"}, "text": {"type": "string"}}, ["to", "text"]), message_send)
    )
