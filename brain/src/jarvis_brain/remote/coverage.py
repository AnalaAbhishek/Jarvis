"""Did every part of a request get done? A deterministic check of the request's verbs against the tools that succeeded.

"Open Spotify and play some music" is two jobs. If only app_open ran, "play some music" is reported as not done, instead of
the whole task being called a success because the one step that did run was verified.
"""

from __future__ import annotations

import re
from typing import Any

# Which tools can fulfil a clause that starts with this verb. Clauses starting with other words are not judged.
VERB_TOOLS: dict[str, tuple[str, ...]] = {
    # Playing music in Spotify, looking at or clicking in an app all mean that app is open.
    "open": ("phone_task", "app_open", "browser_open", "browser_search", "files_open", "music_control", "ui_inspect", "ui_click", "ui_menu", "ui_type",
             "ui_type_text", "ui_key", "whatsapp_send"),
    "launch": ("app_open",),
    "unlock": ("phone_unlock",),
    "lock": ("phone_lock",),
    "search": ("geo_*", "phone_task", "browser_search", "web_search", "research_agent", "files_search"),
    "google": ("browser_search", "web_search"),
    "find": ("geo_*", "phone_task", "files_search", "web_search", "browser_search", "research_agent"),
    "play": ("music_control",),
    "pause": ("music_control",),
    "resume": ("music_control",),
    "skip": ("music_control",),
    "close": ("browser_close_tabs", "app_quit"),
    "quit": ("app_quit",),
    "exit": ("app_quit",),
    "create": ("files_write", "files_mkdir", "notes_create", "reminders_add"),
    "make": ("files_write", "files_mkdir", "notes_create"),
    "write": ("files_write", "notes_create"),
    "save": ("files_write", "notes_create"),
    "remind": ("reminders_add",),
    "run": ("dev_run", "shell_run"),
    "test": ("dev_run",),
    "click": ("phone_task", "ui_click", "ui_menu"),
    "press": ("phone_task", "ui_click", "ui_menu"),
    "type": ("phone_task", "ui_type", "ui_type_text"),
    "ask": ("ui_type_text",),
    "message": ("whatsapp_send", "message_send"),
    "msg": ("whatsapp_send", "message_send"),
    "whatsapp": ("whatsapp_send",),
    "text": ("whatsapp_send", "message_send"),
    "reply": ("whatsapp_send", "message_send", "ui_type_text"),
    "move": ("files_move",),
    "rename": ("files_move",),
    "trash": ("files_trash",),
    "delete": ("files_trash", "memory_forget"),
    "send": ("message_send", "whatsapp_send", "ui_type_text"),
    "list": ("geo_*", "phone_task", "files_list", "browser_tabs", "dev_projects", "reminders_list"),
}
# Questions about the Mac's current state must be answered by looking, not from the model's general knowledge
# ("tell me what buttons it has" after opening Calculator). A clause asking one of these needs one of the tools.
_ASKS = re.compile(r"^(tell me|show me|what|which|list|check|read|how many)\b", re.I)
LOOK_TOOLS: list[tuple[re.Pattern[str], tuple[str, ...]]] = [
    (re.compile(r"\b(buttons?|controls?|menus?|fields?|checkbox(es)?|on (the |my )?screen|in (the |its |that )?window)\b", re.I), ("ui_inspect",)),
    (re.compile(r"\btabs?\b", re.I), ("browser_tabs", "browser_close_tabs")),
    (re.compile(r"\b(playing|song|track)\b", re.I), ("music_control",)),
    (re.compile(r"\bprojects?\b", re.I), ("dev_projects", "dev_run")),
]
_SPLIT = re.compile(r"\s*(?:,|;|\band then\b|\bafter that\b|\bthen\b|\balso\b|\band\b)\s*", re.I)
_LEAD = re.compile(r"^((ok|okay|yo|hey|hi|so|now|please|jarvis|can you|could you|would you|also|just)[\s,!.]+)*", re.I)


def _needs(clause: str) -> tuple[str, ...] | None:
    """The tools that could fulfil this clause, or None if it's not something we can check."""
    verb = clause.split()[0].lower()
    if _ASKS.match(clause):
        for pat, tools in LOOK_TOOLS:
            if pat.search(clause):
                return tools
    return VERB_TOOLS.get(verb)


def action_clauses(text: str) -> list[tuple[tuple[str, ...], str]]:
    """[(tools that could do it, clause)] for each part of the request we know how to check."""
    out = []
    for part in _SPLIT.split(text.strip()):
        clause = _LEAD.sub("", part.strip()).strip(" .!?")
        if not clause:
            continue
        tools = _needs(clause)
        if tools:
            out.append((tools, clause))
    return out


def uncovered(text: str, steps: list[dict[str, Any]]) -> list[str]:
    """Clauses of the request that no successful tool call could have fulfilled."""
    done = {s["tool"] for s in steps if s.get("ok")}

    def covered(tools: tuple[str, ...]) -> bool:
        return any(d == t or (t.endswith("*") and d.startswith(t[:-1])) for d in done for t in tools)  # "geo_*" matches every geo_ tool

    return [clause for tools, clause in action_clauses(text) if not covered(tools)]
