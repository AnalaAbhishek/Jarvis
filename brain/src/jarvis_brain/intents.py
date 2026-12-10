"""Requests recognised by fixed rules instead of the language model.

Sending a message is too important to depend on whether a small local model remembers to call the right tools in the right order.
"send hi to +91 98765 43210 on WhatsApp", "open whatsapp and send msg to Ezra saying hi", "whatsapp Nova: see you at 5"
are parsed here; the actions still go through the normal tools, permission checks and approval.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_LEAD = r"^\s*(?:(?:hey|hi|ok|okay|yo|jarvis|friday|please|can you|could you|would you|pls)[\s,!.]+)*"
_OPEN = r"(?:open\s+(?:the\s+)?whatsapp(?:\s+app)?\s+(?:and\s+)?)?"
_KIND = r"(?:(?:a|an)\s+)?(?:whatsapp\s+)?(?:message|msg|text|whatsapp)?"
_CHANNEL = r"(?:\s+(?:on|from|via|in|using|through|with)\s+(?:the\s+)?whatsapp(?:\s+app)?)"
_SAYING = r"(?:saying|that says|which says|with the message|with message|and say|and tell (?:him|her|them)|telling (?:him|her|them)|to say|that|:)"

_PATTERNS = [
    # send (a) message saying Y to X (on whatsapp)
    re.compile(_LEAD + _OPEN + r"(?:send|text|message|msg|whatsapp)\s+" + _KIND + r"\s+" + _SAYING + r"\s*(?P<text>.+?)\s+to\s+(?P<to>.+?)"
               + _CHANNEL + r"?\s*[.!]?$", re.I | re.S),
    # send (a) message to X saying Y (on whatsapp)   /   open whatsapp and send msg to X saying Y   /   whatsapp X: Y
    re.compile(_LEAD + _OPEN + r"(?:send|text|message|msg|whatsapp)\s+" + _KIND + r"\s*(?:to\s+)?(?P<to>.+?)" + _CHANNEL + r"?\s*"
               + _SAYING + r"\s*(?P<text>.+?)" + _CHANNEL + r"?\s*[.!]?$", re.I | re.S),
    # send Y to X on whatsapp
    re.compile(_LEAD + _OPEN + r"send\s+(?P<text>.+?)\s+to\s+(?P<to>.+?)" + _CHANNEL + r"\s*[.!]?$", re.I | re.S),
]
_QUOTES = "\"'“”‘’`"
_NUMBER = re.compile(r"^\+?[\d\s\-()]{7,}$")
# "…and tell him who you are", "introduce yourself", "tell her about yourself": add FRIDAY's 3-line introduction to the message.
_INTRO = re.compile(r"\s*(?:,|\.|;|\band\b|&)?\s*(?:also\s+|then\s+)?(?:(?:tell|say|explain)(?:\s+(?:him|her|them|the person|it))?\s+"
                    r"(?:who|what)\s+you\s+are|introduce\s+yourself|(?:tell|say)(?:\s+(?:him|her|them))?\s+about\s+yourself)\b(?:\s+to\s+(?:him|her|them))?", re.I)
# "send a message to X on whatsapp" with no text: only meaningful together with an introduction.
_TO_ONLY = re.compile(_LEAD + _OPEN + r"(?:send|text|message|msg|whatsapp)\s+" + _KIND + r"\s*(?:to\s+)?(?P<to>.+?)" + _CHANNEL + r"?\s*[.!]?$", re.I | re.S)
_BAD_TO = {"message", "msg", "text", "a message", "a msg", "him", "her", "them", "it", "me", "us", "you", "myself", "back"}
# Another channel named: that request is not for WhatsApp.
_OTHER_CHANNEL = re.compile(r"\b(e-?mail|gmail|sms|imessage|telegram|instagram|insta|slack|discord|linkedin|twitter|signal)\b", re.I)
_PLAIN_VERB = re.compile(_LEAD + r"(?:message|msg|text)\b", re.I)
_TELL = re.compile(_LEAD + r"tell\s+(?P<to>[^,.:]+?)\s+(?:that|to)\s+(?P<text>.+?)\s*[.!]?$", re.I | re.S)
_BARE = re.compile(_LEAD + r"(?:message|msg|text)\s+(?P<rest>.+?)\s*[.!]?$", re.I | re.S)


@dataclass(frozen=True)
class SendMessage:
    to: str
    text: str
    #: Add FRIDAY's short self-introduction ("tell her who you are").
    intro: bool = False
    #: Other ways to read the same words as (name, message), tried when `to` matches nobody: "message Jay Varma I'm busy" has no marker
    #: between the name and the message.
    alts: tuple[tuple[str, str], ...] = ()
    #: The words did not say WhatsApp: if no contact matches, hand the request to the language model instead of refusing.
    soft: bool = False

    @property
    def to_is_number(self) -> bool:
        return bool(_NUMBER.match(self.to))


def _clean_to(raw: str) -> str:
    to = raw.strip(" ,.").strip(_QUOTES).strip()
    return re.sub(r"^(?:the\s+)?(?:number|contact|phone)\s+", "", to, flags=re.I)


def _ok_to(to: str) -> bool:
    return bool(to) and len(to) <= 60 and "whatsapp" not in to.lower() and to.lower() not in _BAD_TO and not re.search(r"\b(saying|says)\b", to, re.I)


def message_intent(request: str) -> SendMessage | None:
    """A WhatsApp send request, or None. Requests that name another channel go to the model; "message Rahul that I'm busy" means WhatsApp."""
    if "whatsapp" not in request.lower():
        return _plain_message(request)
    intro = bool(_INTRO.search(request))
    req = _INTRO.sub("", request).strip() if intro else request.strip()
    for pat in _PATTERNS:
        m = pat.match(req)
        if not m:
            continue
        to = _clean_to(m.group("to"))
        text = m.group("text").strip().strip(_QUOTES).strip(" ,.").strip()
        if re.fullmatch(r"(?:an?\s+)?(?:whatsapp\s+)?(?:message|msg|text)", text, re.I):
            text = ""  # "send a message to X…": the words "a message" are not the message
        if _ok_to(to) and (text or intro):
            return SendMessage(to=to, text=text, intro=intro)
    if intro:
        m = _TO_ONLY.match(req)
        if m and _ok_to(_clean_to(m.group("to"))):
            return SendMessage(to=_clean_to(m.group("to")), text="", intro=True)
    return None


def _plain_message(request: str) -> SendMessage | None:
    """"message X that Y", "text X saying Y", "tell X that Y" and "message X Y" with no channel named. These default to WhatsApp, the only
    messaging FRIDAY has; the contact must exist or the request goes on to the model."""
    if _OTHER_CHANNEL.search(request):
        return None
    req = request.strip()
    if _PLAIN_VERB.match(req):
        for pat in _PATTERNS[:2]:
            m = pat.match(req)
            if m:
                to = _clean_to(m.group("to"))
                text = m.group("text").strip().strip(_QUOTES).strip(" ,.").strip()
                if _ok_to(to) and text and not re.fullmatch(r"(?:an?\s+)?(?:message|msg|text)", text, re.I):
                    return SendMessage(to=to, text=text)  # "message X saying Y" is clear enough to answer itself when X is unknown
    m = _TELL.match(req)
    if m:
        to, text = _clean_to(m.group("to")), m.group("text").strip().strip(_QUOTES).strip(" ,.").strip()
        if _ok_to(to) and len(to.split()) <= 3 and text:
            return SendMessage(to=to, text=text, soft=True)
    m = _BARE.match(req)
    if m:
        words = m.group("rest").split()
        if len(words) >= 3 and words[0].lower() not in {"to", "a", "an", "the", "me", "my"}:
            alts = tuple((" ".join(words[:k]), " ".join(words[k:]).strip(_QUOTES + " ,.")) for k in (1, 2, 3) if len(words) - k >= 2)
            if alts and _ok_to(alts[0][0]):
                return SendMessage(to=alts[0][0], text=alts[0][1], alts=alts[1:], soft=True)
    return None


_CALL_LEAD = _LEAD + r"(?:(?:please\s+)?(?:make|start|place|give|do)\s+(?:a\s+)?(?:whatsapp\s+|voice\s+)?(?:call|ring)\s+(?:to|with)?\s*|(?:whatsapp\s+|voice\s+)?(?:call|ring|phone|dial)\s+(?:up\s+)?)"
_CALL_TAIL = r"(?:\s+(?:on|in|via|using|through|with)\s+(?:the\s+)?whatsapp(?:\s+app)?)?"
_CALL_TALK = re.compile(r"\s+(?:and|then|&)\s+(?:tell|say|ask|talk|speak|inform|let)\b.*$", re.I | re.S)
_CALL = re.compile(_CALL_LEAD + r"(?P<to>[^,.!?]+?)" + _CALL_TAIL + r"\s*[.!]?$", re.I | re.S)
_CALL_GIVE = re.compile(_LEAD + r"give\s+(?P<to>[^,.!?]+?)\s+a\s+(?:whatsapp\s+|voice\s+)?call" + _CALL_TAIL + r"\s*[.!]?$", re.I)
_CALL_BAD = {"me", "us", "back", "it", "him", "her", "them", "someone", "somebody", "a cab", "an uber", "the police", "police"}
_CALL_BAD_FIRST = {"me", "it", "us", "this", "that", "a", "an", "the", "my", "our"}


@dataclass(frozen=True)
class CallPerson:
    to: str
    #: "call X and tell him I'm busy": FRIDAY cannot talk on a call, so it says so instead of ringing someone it can't speak to.
    wants_talk: bool = False

    @property
    def to_is_number(self) -> bool:
        return bool(_NUMBER.match(self.to))


def call_intent(request: str) -> CallPerson | None:
    """"call Rahul", "whatsapp call mom", "give Tanu a call", "call Rahul and tell him I'm busy": a WhatsApp voice call, or None."""
    req = request.strip()
    if _OTHER_CHANNEL.search(req) and "whatsapp" not in req.lower():
        return None
    talk = bool(_CALL_TALK.search(req))
    body = _CALL_TALK.sub("", req).strip() if talk else req
    for pat in (_CALL, _CALL_GIVE):
        m = pat.match(body)
        if m:
            to = _clean_to(m.group("to"))
            if _ok_to(to) and to.lower() not in _CALL_BAD and to.split()[0].lower() not in _CALL_BAD_FIRST and len(to.split()) <= 4 and not re.search(r"\b(when|if|later|tomorrow|at|after|before)\b", to, re.I):
                return CallPerson(to=to, wants_talk=talk)
    return None


_ALIAS = re.compile(r"^\s*(?:(?:hey|ok|okay|friday)[\s,]+)*(?:remember|save|note|set)(?:\s+that)?\s+(?:my\s+)?(?P<alias>[A-Za-z][\w' ]{1,20}?)\s+(?:is|means|=)\s+(?:my\s+)?(?P<name>[^,.!?]{2,40}?)(?:\s+in\s+(?:my\s+)?contacts)?\s*[.!]?$", re.I)


def alias_intent(request: str) -> tuple[str, str] | None:
    """"remember mummy is Neha Mom": teach FRIDAY a nickname. Only acted on when the second part is exactly one saved contact."""
    m = _ALIAS.match(request)
    return (m.group("alias").strip(), m.group("name").strip()) if m else None


_NUM = r"\+?\d[\d\s\-()]{8,16}\d"
_JUST_NUMBER = re.compile(r"^\s*(?:(?:ok|okay|yes|yeah|so)[\s,]+)?(?:(?:it'?s|its|it is|the number is|number is|his number is|her number is|their number is|use|try)\s+)?(?P<num>" + _NUM + r")\s*(?:please|pls)?\s*[.!]?\s*$", re.I)
_SAVE_CONTACT = re.compile(r"^\s*(?:(?:hey|ok|okay|friday)[\s,]+)*(?:save|remember|store|add)\s+(?P<name>[A-Za-z][\w' ]{1,30}?)(?:'s|s')?\s+(?:phone\s+|mobile\s+|whatsapp\s+)?(?:number|no\.?|contact)\s*(?:is|as|:)?\s*(?P<num>" + _NUM + r")\s*[.!]?\s*$", re.I)


def just_a_number(request: str) -> str | None:
    """The reply to "what's their number?": nothing but a phone number."""
    m = _JUST_NUMBER.match(request)
    return m.group("num").strip() if m else None


def save_contact_intent(request: str) -> tuple[str, str] | None:
    """"save Ravi's number 98765 43210": (name, number)."""
    m = _SAVE_CONTACT.match(request)
    return (m.group("name").strip(), m.group("num").strip()) if m else None


def owner_name() -> str:
    """How FRIDAY names its owner to other people: JARVIS_OWNER_NAME, else the first name of this Mac's account."""
    import os
    import subprocess

    if os.environ.get("JARVIS_OWNER_NAME"):
        return os.environ["JARVIS_OWNER_NAME"].strip()
    if os.name == "nt":  # the Windows sign-in name; set JARVIS_OWNER_NAME for anything nicer
        login = os.environ.get("USERNAME", "")
        return login.split(".")[0].capitalize() if login.isascii() and login.replace(".", "").isalpha() else "my owner"
    try:
        full = subprocess.run(["/usr/bin/id", "-F"], capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        full = ""
    return full.split()[0] if full else "my owner"


def introduction(owner: str | None = None) -> str:
    """FRIDAY introducing itself to someone it messages, in three lines. No pronouns for the owner: none are assumed."""
    o = owner or owner_name()
    return (f"I'm FRIDAY, {o}'s personal AI assistant.\n"
            f"I run on {o}'s computer and help with messages, research and everyday tasks.\n"
            f"{o} asked me to send this, and any reply here goes straight to {o}.")


def compose(intent: SendMessage, owner: str | None = None) -> str:
    """The exact message text: what the owner said, plus the introduction if they asked for it."""
    parts = [intent.text] if intent.text else []
    if intent.intro:
        parts.append(introduction(owner))
    return "\n".join(parts)
