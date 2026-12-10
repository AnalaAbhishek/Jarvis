"""Escalates shell commands by risk. Used by the shell tool (Phase 5); lives here so policy owns it."""

from __future__ import annotations

import re

from .tiers import Tier

# Refused outright, whoever asks.
_NEVER = [
    r"\brm\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*[rf][a-zA-Z]*\s+(--no-preserve-root\s+)?(/|~|\$HOME)/?(\s|$|\*)",
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",  # fork bomb
    r"\bmkfs(\.\w+)?\b",
    r"\bdd\b.*\bof=/dev/(r?disk|sd)",
    r">\s*/dev/(r?disk|sd)",
    r"\bdiskutil\s+(erase|secureErase|zeroDisk|partitionDisk)",
    r"\bcsrutil\s+disable",
]
# Needs Touch ID.
_STRONG = [
    r"\bsudo\b",
    r"\brm\b",
    r"\b(curl|wget)\b.*\|\s*(sudo\s+)?(ba|z|fi)?sh\b",
    r"\bchmod\s+-R\b",
    r"\bchown\s+-R\b",
    r"\blaunchctl\b",
    r"\bkillall\b",
    r"\bpkill\b",
    r"\bdefaults\s+write\b",
    r"\bnetworksetup\b",
    r"\bsecurity\s+(delete|add|import|export)",
    r"\bgit\s+(push\s+.*--force|reset\s+--hard|clean\s+-[a-z]*f)",
    r"\b(mv|cp)\b.*\s/(etc|System|Library|usr|bin|sbin)\b",
]
# Needs a normal confirmation (anything that writes or reaches out) unless clearly read-only.
_READONLY = re.compile(
    r"^\s*(ls|pwd|cat|head|tail|wc|echo|date|whoami|uname|df|du|ps|which|file|stat|find|grep|rg|git\s+(status|log|diff|branch|show)|sw_vers|uptime)\b[^;&|`$<>]*$"
)


def classify_shell(cmd: str) -> Tier:
    for p in _NEVER:
        if re.search(p, cmd):
            return Tier.NEVER
    for p in _STRONG:
        if re.search(p, cmd):
            return Tier.STRONG
    if _READONLY.match(cmd):
        return Tier.FREE
    return Tier.CONFIRM
