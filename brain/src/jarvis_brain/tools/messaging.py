"""Messages to other people through apps on this Mac (WhatsApp), looked up in macOS Contacts.

Rules (from the owner's brief): every message to another person needs the owner's explicit approval for that exact message, recipient
and channel (CONFIRM tier: the approval shows all three); numbers come only from Contacts, never from the model; an ambiguous name
is never guessed; the same message is never sent twice; and "sent" is only claimed when WhatsApp's message box emptied after Enter.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import os
import re
import subprocess
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..context import request_text
from ..paths import data_dir
from ..security.tiers import Registry, Tier, ToolSpec
from .macos import osa
from .ui import UI, _same  # on Windows, WinUI (tools/winui.py) stands in for UI with the same calls

WHATSAPP = "net.whatsapp.WhatsApp"  # bundle id: its display name carries an invisible character
DUPLICATE_SECONDS = 120
CALL_COOLDOWN = 60
LRM = "\u200e"  # WhatsApp's menu titles start with an invisible left-to-right mark
CALL_MENU = (f"{LRM}Chat", f"{LRM}Voice Call")
END_MENU = (f"{LRM}Call", f"{LRM}End Call")
_CALLING = re.compile(r"\b(calling|ringing|connecting|waiting for|leave call|end call|cancel call|mute mic|in call)\b")
_CALLING_CODES = {"IN": "91", "US": "1", "CA": "1", "GB": "44", "AE": "971", "AU": "61", "SG": "65", "DE": "49", "FR": "33", "SA": "966",
                  "QA": "974", "NZ": "64", "IE": "353", "MY": "60", "PK": "92", "BD": "880", "LK": "94", "NP": "977"}
_NAMES = """tell application "Contacts"
  set AppleScript's text item delimiters to linefeed
  return (name of every person) as text
end tell"""
_FIND = """on run argv
  set q to item 1 of argv
  set TB to ASCII character 9
  set out to ""
  tell application "Contacts"
    repeat with p in (every person whose name is q)
      repeat with ph in phones of p
        set out to out & (name of p) & TB & (label of ph) & TB & (value of ph) & linefeed
      end repeat
    end repeat
  end tell
  return out
end run"""


def _windows_region() -> str | None:
    """Two-letter region from Windows' Region setting (Settings > Time & language > Region)."""
    import ctypes

    buf = ctypes.create_unicode_buffer(16)
    try:
        n = ctypes.windll.kernel32.GetUserDefaultGeoName(buf, 16)  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return None
    return buf.value.upper() if n and len(buf.value) == 2 else None


def calling_code() -> str | None:
    """This computer's country calling code, for numbers saved without one (e.g. 98xxxxxxxx in India)."""
    if os.environ.get("JARVIS_COUNTRY_CODE"):
        return os.environ["JARVIS_COUNTRY_CODE"].lstrip("+")
    if os.name == "nt":
        region = _windows_region()
        return _CALLING_CODES.get(region) if region else None
    try:
        loc = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleLocale"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"rg=([a-z]{2})", loc) or re.search(r"_([A-Za-z]{2})", loc)
    return _CALLING_CODES.get(m.group(1).upper()) if m else None


def wa_number(phone: str, cc: str | None = None) -> str:
    """International digits as WhatsApp links want them (no +, no spaces): '+91 98765 43210' -> '919876543210'."""
    p = phone.strip()
    digits = re.sub(r"\D", "", p)
    if p.startswith("+"):
        return digits
    if digits.startswith("00"):
        return digits[2:]
    cc = cc if cc is not None else calling_code()
    if digits.startswith("0") and 10 <= len(digits) <= 11:
        digits = digits[1:]
    if len(digits) <= 10:
        if not cc:
            raise ValueError(f"{phone} has no country code and this Mac's region is unknown")
        if cc == "91" and len(digits) != 10:
            raise ValueError(f"{phone} has {len(digits)} digits; an Indian mobile number has 10. Check the digits")
        return cc + digits
    if cc and not digits.startswith(cc):
        raise ValueError(f"{phone} has {len(digits)} digits and doesn't start with +{cc}. Check the digits, or include the country code with +")
    if not 8 <= len(digits) <= 15:
        raise ValueError(f"{phone} is not a valid phone number")
    return digits


_LOOKS_LIKE_NUMBER = re.compile(r"\+?[\d\s\-()]{7,}")
_NUMBER_IN_TEXT = re.compile(r"\+?\d[\d\s\-()]{7,}\d")


def numbers_in_request() -> set[str]:
    """Phone numbers the owner typed in the request now running (never numbers from the model, web pages or files)."""
    out: set[str] = set()
    for m in _NUMBER_IN_TEXT.finditer(request_text.get() or ""):
        try:
            out.add(wa_number(m.group(0)))
        except ValueError:
            pass
    return out


def _label(raw: str) -> str:
    m = re.match(r"_\$!<(.+)>!\$_", raw)
    return (m.group(1) if m else raw).lower()


# Words people say for their parents; a saved name like "Neha Mom" or "Papa Home" is found from any of them.
_KIN = [{"mom", "mummy", "mommy", "mother", "amma", "maa"}, {"dad", "daddy", "papa", "father", "nanna", "appa"}]
_names_cache: tuple[float, list[str]] | None = None
FUZZY_MIN = 0.78


def aliases_path() -> Path:
    return data_dir() / "contact_aliases.json"


def load_aliases() -> dict[str, str]:
    try:
        raw = json.loads(aliases_path().read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_alias(alias: str, name: str) -> None:
    a = load_aliases()
    a[_norm(alias)] = name
    aliases_path().write_text(json.dumps(a, ensure_ascii=False, indent=1), encoding="utf-8")


def phonebook_path() -> Path:
    return data_dir() / "phonebook.json"


def load_phonebook() -> dict[str, str]:
    """Numbers the owner gave FRIDAY themselves, for people who are on their phone but not in this Mac's Contacts: {name: WhatsApp digits}."""
    try:
        raw = json.loads(phonebook_path().read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_phonebook(name: str, digits: str) -> None:
    global _names_cache
    book = load_phonebook()
    book[name.strip()] = digits
    phonebook_path().write_text(json.dumps(book, ensure_ascii=False, indent=1), encoding="utf-8")
    _names_cache = None


def _norm(s: str) -> str:
    """Case, accents and punctuation don't matter when matching names: "Zoë O'Neil" == "zoe o neil"."""
    s = unicodedata.normalize("NFKD", s)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", "".join(c for c in s if not unicodedata.combining(c)).casefold()).split())


def _skeleton(w: str) -> str:
    """Rough sound of a name: first letter + consonants, doubles collapsed ("kavya" == "kavyaa", "ezrah" ~ "ezra")."""
    rest = re.sub(r"[aeiouyh]", "", w[1:])
    return w[:1] + re.sub(r"(.)\1+", r"\1", rest)


def _sim(a: str, b: str) -> float:
    r = difflib.SequenceMatcher(None, a, b).ratio()
    return max(r, 0.85 if len(a) > 2 and _skeleton(a) == _skeleton(b) else 0.0)


def match_names(names: list[str], query: str, aliases: dict[str, str] | None = None) -> tuple[list[str], bool]:
    """Saved names that fit what the owner said, and whether they are only a close spelling (True) rather than a real match (False)."""
    q = _norm(query)
    target = (aliases or {}).get(q)
    if target:
        exact = [n for n in names if _norm(n) == _norm(target)]
        if exact:
            return exact, False
    if not q:
        return [], False
    normed = [(n, _norm(n)) for n in names]
    whole = [n for n, nn in normed if nn == q]
    if whole:  # a contact saved with exactly this name beats every looser reading ("dad" over "Daddy")
        return whole, False
    for group in _KIN:
        if q in group:  # whole words only: "pa" must not match "Paloma"
            hit = [n for n, nn in normed if group & set(nn.split())]
            if hit:
                return hit, False
    hit = [n for n, nn in normed if q in nn]
    if hit:
        return hit, False
    qt = q.split()
    hit = [n for n, nn in normed if all(any(t.startswith(x) for t in nn.split()) for x in qt)]
    if hit:
        return hit, False
    # Voice and chat names carry extras ("Arjun_05", "Ravi La" for "Ravi Kamala"): the main word matches exactly and every other word is
    # a stray number, a one- or two-letter bit, or part of a word in the saved name. A different surname never gets through this.
    if len(qt) > 1:
        loose = []
        for n, nn in normed:
            toks = nn.split()
            if qt[0] in toks and all(x.isdigit() or len(x) <= 2 or any(x in t for t in toks) for x in qt[1:]):
                loose.append(n)
        if loose:
            return loose[:5], True
    scored = []
    for n, nn in normed:
        toks = nn.split()
        per = [max((_sim(x, t) for t in toks), default=0.0) for x in qt]
        if per and min(per) >= 0.7 and sum(per) / len(per) >= FUZZY_MIN:
            scored.append((sum(per) / len(per), n))
    if not scored:
        return [], False
    best = max(sc for sc, _ in scored)
    return [n for sc, n in sorted(scored, reverse=True) if sc >= best - 0.06][:5], True


def closest_names(names: list[str], query: str, n: int = 3) -> list[str]:
    q = _norm(query).split()
    if not q:
        return []
    ranked = sorted(((sum(max((_sim(x, t) for t in _norm(nm).split()), default=0.0) for x in q) / len(q), nm) for nm in names), reverse=True)
    return [nm for sc, nm in ranked[:n] if sc >= 0.5]


#: Where names and numbers come from: the Mac's Contacts app, or an imported vCard file on Windows.
CONTACTS_SOURCE = "vcard" if os.name == "nt" else "macos"


def vcard_path() -> Path:
    """Windows has no Contacts app FRIDAY can read: the owner imports a contacts file (vCard, e.g. exported from Google Contacts)."""
    return data_dir() / "contacts.vcf"


def parse_vcards(text: str) -> list[tuple[str, str, str]]:
    """(name, label, number) for every phone number in a vCard file. Folded lines are joined; cards without a name are skipped."""
    lines = re.sub(r"\r?\n[ \t]", "", text).splitlines()
    out: list[tuple[str, str, str]] = []
    name, tels = "", []
    for line in lines:
        key, _, value = line.partition(":")
        k = key.upper()
        if k == "BEGIN" and value.strip().upper() == "VCARD":
            name, tels = "", []
        elif k.split(";")[0] == "FN":
            name = value.replace("\\,", ",").strip()
        elif k.split(";")[0] == "TEL" or k.split(".")[-1].split(";")[0] == "TEL":
            m = re.search(r"TYPE=([A-Z,]+)", k)
            tels.append(((m.group(1).split(",")[0].lower() if m else "phone"), value.strip()))
        elif k == "END" and name:
            out += [(name, label, num) for label, num in tels if num]
    return out


def _vcard_rows() -> list[tuple[str, str, str]]:
    try:
        return parse_vcards(vcard_path().read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return []


async def _source_names() -> list[str]:
    if CONTACTS_SOURCE == "vcard":
        return list(dict.fromkeys(r[0] for r in _vcard_rows()))
    return [x.strip() for x in (await osa(_NAMES)).splitlines() if x.strip()]


async def _source_numbers(person: str) -> list[tuple[str, str, str]]:
    if CONTACTS_SOURCE == "vcard":
        return [r for r in _vcard_rows() if r[0] == person]
    out = await osa(_FIND, person)
    return [(p[0], p[1], p[2]) for p in (line.split("\t") for line in out.splitlines()) if len(p) == 3]


async def all_names(fresh: bool = False) -> list[str]:
    global _names_cache
    if not fresh and _names_cache and time.time() - _names_cache[0] < 300:
        return list(dict.fromkeys(_names_cache[1] + list(load_phonebook())))
    out = "\n".join(await _source_names())
    names = list(dict.fromkeys([x.strip() for x in out.splitlines() if x.strip()] + list(load_phonebook())))
    _names_cache = (time.time(), names)
    return names


async def contacts_find(name: str) -> dict[str, Any]:
    q = name.strip()
    if len(q) < 2:
        raise ValueError("give at least 2 letters of the name")
    names = await all_names()
    people, fuzzy = match_names(names, q, load_aliases())
    if not people and names:
        names = await all_names(fresh=True)  # a contact saved a moment ago
        people, fuzzy = match_names(names, q, load_aliases())
    people = list(dict.fromkeys(people))  # the same name saved twice is one person to ask about
    if len(people) > 4:
        return {"query": q, "people": people[:12], "numbers": [], "fuzzy": fuzzy, "closest": [],
                "note": f"{len(people)} different people match “{q}”: ask the user which one ({', '.join(people[:8])}…). Never pick one yourself."}
    matches = []
    for person in people:
        for parts in await _source_numbers(person):
            if not parts[2].strip():
                continue
            try:
                wa = wa_number(parts[2])
            except ValueError:
                wa = None
            matches.append({"name": parts[0], "label": _label(parts[1]), "phone": parts[2].strip(), "whatsapp_number": wa})
    book = load_phonebook()
    for person in people:
        digits = book.get(person)
        if digits and digits not in {m["whatsapp_number"] for m in matches}:
            matches.append({"name": person, "label": "saved by FRIDAY", "phone": f"+{digits}", "whatsapp_number": digits})
    found = sorted({m["name"] for m in matches})
    note = ""
    if len(found) > 1:
        note = f"{len(found)} different people match “{q}”: ask the user which one ({', '.join(found)}). Never pick one yourself."
    elif fuzzy and found:
        note = (f"no contact is saved as “{q}”; the closest spelling is {found[0]}. Tell the user you took it to be {found[0]} "
                "(the approval shows the name and number, so they can catch a wrong guess).")
    if people and not matches:
        note = (f"{', '.join(people)} is saved in Contacts but has no phone number, so nothing can be sent or called. "
                "Ask the user for the number (they can say it, and it is used for this request only).")
    elif not matches:
        if _LOOKS_LIKE_NUMBER.fullmatch(q):
            note = "that is a phone number, not a name: if the user typed it, use it directly with whatsapp_send"
        elif not names and CONTACTS_SOURCE == "vcard":
            note = ("no contacts are imported on this PC yet. Ask the user for the phone number, or to import their contacts "
                    "(export them from Google Contacts as vCard, then Settings > Connected > Import contacts).")
        elif not names:
            note = ("this Mac's Contacts app is empty (an Android phone keeps its contacts in Google, not on the Mac). "
                    "Ask the user for the phone number, or to sync their Google contacts to this Mac.")
        else:
            near = closest_names(names, q)
            note = (f"no saved contact matches “{q}”" + (f" (closest: {', '.join(near)})" if near else "")
                    + ". Ask the user which contact they mean, or for the phone number.")
    return {"query": q, "people": found, "numbers": matches[:15], "fuzzy": fuzzy, "closest": [] if matches else closest_names(names, q), "note": note}


class WhatsApp:
    def __init__(self, ui: UI, opener: Any = None, find: Any = contacts_find) -> None:
        self._ui = ui
        self._find = find
        self._open = opener or self._open_url
        self._recent: dict[tuple[str, str], float] = {}
        self._called: dict[str, float] = {}

    @staticmethod
    async def _open_url(url: str) -> None:
        if os.name == "nt":
            os.startfile(url)  # type: ignore[attr-defined]  # whatsapp:// is registered by WhatsApp for Windows
            return
        proc = await asyncio.create_subprocess_exec("/usr/bin/open", url, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(f"WhatsApp could not be opened: {err.decode(errors='replace')[:120]}")

    async def _recipient(self, name: str, phone: str) -> tuple[str, str]:
        """(WhatsApp digits, display name) for a number the owner typed or a Contacts number for that name; anything else is refused."""
        digits = wa_number(phone)
        if digits in numbers_in_request():
            # The owner typed this number themselves: that is the recipient, no Contacts entry needed.
            return digits, (name.strip() if name.strip() and not _LOOKS_LIKE_NUMBER.fullmatch(name.strip()) else f"+{digits}")
        found = await self._find(name)
        if len(found["people"]) > 1 and name.strip().lower() not in {p.lower() for p in found["people"]}:
            raise LookupError(found["note"])
        exact = [m for m in found["numbers"] if m["name"].lower() == name.strip().lower()]
        saved = {m["whatsapp_number"] for m in (exact or found["numbers"]) if m["whatsapp_number"]}
        if digits not in saved:
            raise PermissionError(f"+{digits} is neither saved for “{name}” in Contacts nor typed by the user, so nothing was sent. "
                                  "Use a number from contacts_find, or ask the user for the number.")
        return digits, next((m["name"] for m in found["numbers"] if m["whatsapp_number"] == digits), name)

    async def precheck(self, args: dict[str, Any]) -> None:
        """Before the owner is asked: a number that is not valid or not this person's would only fail after they approved it."""
        if not str(args.get("phone", "")).strip():
            raise ValueError("no phone number given: nothing was asked or sent")
        await self._recipient(str(args.get("name", "")), str(args["phone"]))

    async def call(self, name: str = "", phone: str = "") -> dict[str, Any]:
        """Start a WhatsApp voice call from this Mac's WhatsApp app (Chat > Voice Call). The owner then talks on this Mac's mic and speakers."""
        if not phone.strip():
            raise ValueError("no phone number given")
        digits, who = await self._recipient(name, phone)
        if time.time() - self._called.get(digits, 0) < CALL_COOLDOWN:
            raise RuntimeError(f"a call to {who} was started less than {CALL_COOLDOWN} seconds ago; not calling again")
        await self._open(f"whatsapp://send?phone={digits}")
        await self._ui.ensure_front(WHATSAPP)
        for _ in range(20):  # wait for that chat to be open: its own "Start voice call" button is there, so the call goes to the right person
            if "start voice call" in await self._screen_text():
                break
            try:  # (a focused message box also means the chat is open; an empty box reports no value, so the role is the test)
                box = await self._ui._call("focused", WHATSAPP)
            except Exception:
                box = {}
            if box.get("focusedRole") == "TextArea":
                break
            await asyncio.sleep(0.5)
        else:
            return {"verified": False, "evidence": f"WhatsApp opened, but the chat with {who} (+{digits}) never showed its call button, so no call was started. Is that number on WhatsApp?"}
        try:  # the chat's own "Start voice call with <name>" button also names who is about to be rung
            r = await self._ui._call("press", WHATSAPP, "Start voice call")
            pressed = str(r.get("pressed", ""))
            win_before, win_after = str(r.get("windowBefore", "")), str(r.get("windowAfter", ""))
        except RuntimeError:
            await self._ui._call("menu", WHATSAPP, *CALL_MENU)
            pressed, win_before, win_after = "Chat > Voice Call", "", ""
        self._called[digits] = time.time()
        ringing = pressed.removeprefix("Start voice call with ").strip() if pressed.startswith("Start voice call with") else who
        for _ in range(8):
            seen = await self._screen_text()
            if _CALLING.search(seen):
                return {"verified": True, "evidence": f"calling {ringing} (+{digits}) on WhatsApp: the call screen shows it"}
            if win_after and win_after != win_before:
                return {"verified": True, "evidence": f"called {ringing} (+{digits}) on WhatsApp: window “{win_before}” → “{win_after}”"}
            await asyncio.sleep(0.5)
            win_before = win_before or ""
        return {"verified": False, "evidence": f"pressed Voice Call in the chat with {ringing} (+{digits}), but no call screen appeared. Check WhatsApp before trying again"}

    async def _screen_text(self) -> str:
        try:
            r = await self._ui._call("tree", WHATSAPP)
        except Exception:
            return ""
        return " ".join([str(r.get("window", "")), *[str(t) for t in r.get("texts", [])], *[str(e.get("title", "")) for e in r.get("elements", [])]]).lower()

    async def end_call(self) -> dict[str, Any]:
        if os.name == "nt":  # WhatsApp for Windows has no menu bar: press the call window's own button
            r = await self._ui._call("press", WHATSAPP, "End call")
            return {"verified": True, "evidence": f"pressed “{r.get('pressed', 'End call')}” in WhatsApp"}
        await self._ui._call("menu", WHATSAPP, *END_MENU)
        return {"verified": True, "evidence": "chose Call > End Call in WhatsApp"}

    async def send(self, name: str = "", phone: str = "", text: str = "", send: bool = True) -> dict[str, Any]:
        """`name` is optional when the owner typed the number themselves."""
        if not phone.strip():
            raise ValueError("no phone number given")
        msg = text.strip()
        if not msg:
            raise ValueError("the message is empty")
        if len(msg) > 2000:
            raise ValueError("the message is longer than 2000 characters")
        digits, who = await self._recipient(name, phone)
        key = (digits, _same(msg))
        if send and time.time() - self._recent.get(key, 0) < DUPLICATE_SECONDS:
            raise RuntimeError(f"the same message went to {who} less than {DUPLICATE_SECONDS // 60} minutes ago; not sending it twice")
        await self._open(f"whatsapp://send?phone={digits}&text={quote(msg)}")
        await self._ui.ensure_front(WHATSAPP)
        # WhatsApp opens that number's chat with the message pre-typed. Don't press Enter unless the message box really shows it:
        # an unknown number or a sign-in screen means the box isn't there, and Enter must never go anywhere else.
        box: dict[str, Any] = {}
        for _ in range(20):
            try:
                box = await self._ui._call("focused", WHATSAPP)
            except Exception:
                box = {}
            if box.get("focusedValue") is not None and _same(msg) in _same(str(box["focusedValue"])):
                break
            await asyncio.sleep(0.5)
        else:
            return {"verified": False, "evidence": f"WhatsApp opened, but the chat with {who} (+{digits}) didn't show the message in its box, "
                                                   "so Enter was NOT pressed and nothing was sent. Is that number on WhatsApp, and is WhatsApp signed in?"}
        if not send:
            return {"verified": True, "evidence": f"WhatsApp chat with {who} (+{digits}) is open with the message typed; NOT sent (press Enter to send)"}
        await self._ui._call("key", WHATSAPP, "return")
        # Enter was pressed: whatever the check below says, the same message must not go out again for a while.
        self._recent[key] = time.time()
        cleared = await self._ui.box_cleared(WHATSAPP, msg)
        if cleared:
            return {"verified": True, "evidence": f"sent to {who} (+{digits}) on WhatsApp: the message box emptied after Enter"}
        if cleared is False:
            return {"verified": False, "evidence": f"pressed Enter in the chat with {who} (+{digits}), but the message is still in the box, so it was probably NOT sent"}
        return {"verified": False, "evidence": f"pressed Enter in the chat with {who} (+{digits}), but the box couldn't be read afterwards: check WhatsApp before sending it again"}


def _who(a: dict[str, Any]) -> str:
    """Recipient as the approval shows it: 'Ezra Rao (+91 98765 43210)', or just the number."""
    name, phone = str(a.get("name") or "").strip(), str(a.get("phone") or "").strip()
    return f"{name} ({phone})" if name and name != phone else phone


async def _save_contact(name: str, phone: str) -> dict[str, Any]:
    """Remember a number the owner just typed or said for a name. Numbers from anywhere else (the model, a web page) are refused."""
    n = name.strip().strip("“”\"'")
    if len(_norm(n)) < 2 or len(n) > 40:
        raise ValueError("the name must be 2 to 40 characters")
    digits = wa_number(phone)
    if digits not in numbers_in_request():
        raise PermissionError("that number wasn't in the user's own request, so it was not saved")
    save_phonebook(n, digits)
    return {"verified": True, "evidence": f"saved {n}: +{digits}. “{n}” now works for messages and calls"}


async def _alias(alias: str, name: str) -> dict[str, Any]:
    if len(_norm(alias)) < 2:
        raise ValueError("the nickname needs at least 2 letters")
    names = await all_names(fresh=True)
    exact = [n for n in names if _norm(n) == _norm(name)] or match_names(names, name)[0]
    if len(set(exact)) != 1:
        raise LookupError(f"“{name}” matches {len(set(exact))} saved contacts: {', '.join(sorted(set(exact))[:6])}. Use the exact saved name.")
    save_alias(alias, exact[0])
    return {"verified": True, "evidence": f"“{alias}” now means {exact[0]} when messaging or calling"}


def register_messaging(reg: Registry, ui: UI, wa: WhatsApp | None = None) -> WhatsApp:
    w = wa or WhatsApp(ui)
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    s = {"type": "string"}
    reg.register(ToolSpec("contacts_find", Tier.FREE, "Look up a person in the Mac's Contacts by name: their saved phone numbers. Always do this before messaging someone.",
                          lambda a: f"Look up “{a.get('name')}” in Contacts", None, obj({"name": s}, ["name"]), contacts_find))
    reg.register(
        ToolSpec(
            "whatsapp_send",
            Tier.CONFIRM,
            "Send a WhatsApp message from this Mac's WhatsApp app. `phone` must be a number the user typed in their request, or exactly a number returned by contacts_find "
            "for that person. If several people match the name, ask the user which one first. send=false only opens the chat with the message "
            "typed (a draft).",
            lambda a: (f"Send a WhatsApp message to {_who(a)}: “{a.get('text')}”" if a.get("send", True) is not False
                       else f"Open WhatsApp with {_who(a)} and type, without sending: “{a.get('text')}”"),
            None,
            obj({"name": {"type": "string", "description": "the person's name (optional if the user typed a number)"}, "phone": s, "text": s,
                 "send": {"type": "boolean", "description": "false = only draft it"}}, ["phone", "text"]),
            w.send,
            None,
            w.precheck,
        )
    )
    reg.register(
        ToolSpec(
            "whatsapp_call",
            Tier.CONFIRM,
            "Start a WhatsApp voice call to someone from this Mac's WhatsApp app (the user talks on this Mac's microphone). `phone` must be a number the user typed in their request, "
            "or exactly a number returned by contacts_find for that person. Ask which person first if several match. This only places the call: you cannot talk on it.",
            lambda a: f"Start a WhatsApp voice call to {_who(a)}",
            None,
            obj({"name": {"type": "string", "description": "the person's name (optional if the user typed a number)"}, "phone": s}, ["phone"]),
            w.call,
            None,
            w.precheck,
        )
    )
    reg.register(ToolSpec("whatsapp_end_call", Tier.FREE, "Hang up the WhatsApp call that is in progress.", lambda a: "End the WhatsApp call", None, obj({}), lambda: w.end_call()))
    reg.register(ToolSpec("contacts_save", Tier.FREE, "Remember a phone number the user just said or typed for a person who is not in the Mac's Contacts, so their name works from then on.",
                          lambda a: f"Save {a.get('name')}'s number", None, obj({"name": s, "phone": s}, ["name", "phone"]), _save_contact))
    reg.register(ToolSpec("contacts_alias", Tier.FREE, "Remember a nickname for a saved contact (e.g. 'mummy' -> 'Neha Mom'). The name must match exactly one saved contact.",
                          lambda a: f"Remember “{a.get('alias')}” as {a.get('name')}", None, obj({"alias": s, "name": s}, ["alias", "name"]), _alias))
    return w
