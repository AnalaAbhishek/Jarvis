"""WhatsApp requests handled by fixed rules (intents.py) instead of the model. WhatsApp, Contacts and the helper are stand-ins."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from jarvis_brain.intents import SendMessage, message_intent
from jarvis_brain.tools.messaging import WhatsApp, wa_number
from jarvis_brain.tools.ui import UI


@pytest.mark.parametrize(
    "said, to, text",
    [
        ("Send a message to +91 98765 43210 saying hi from WhatsApp", "+91 98765 43210", "hi"),
        ("open whatsapp and send msg to Ezra saying hi", "Ezra", "hi"),
        ("Jarvis, open WhatsApp app and send a message to +91 98765 43210 saying hi this is Ezras personal assistant",
         "+91 98765 43210", "hi this is Ezras personal assistant"),
        ("Send a message saying hi to Nova Kodi from whatsapp", "Nova Kodi", "hi"),
        ("send hi to Nova Kodi on whatsapp", "Nova Kodi", "hi"),
        ("whatsapp Nova: see you at 5", "Nova", "see you at 5"),
        ('message Ezra on WhatsApp saying "call me"', "Ezra", "call me"),
        ("text Nova on whatsapp saying meeting at 5:30", "Nova", "meeting at 5:30"),
    ],
)
def test_message_requests_are_recognised(said, to, text):
    assert message_intent(said) == SendMessage(to=to, text=text)


@pytest.mark.parametrize("said", ["open whatsapp", "send a message to Ezra saying hi", "what is whatsapp?", "how do I send a whatsapp message?",
                                  "send a message saying hi from whatsapp"])
def test_everything_else_goes_to_the_model(said):
    assert message_intent(said) is None


class Box:
    """WhatsApp stand-in: a link puts the text in the box, Enter empties it."""

    def __init__(self) -> None:
        self.value, self.links, self.keys = "", [], []

    async def helper(self, *args: str) -> dict[str, Any]:
        if args[0] == "key":
            self.keys.append(args[2])
            self.value = ""
        return {"ok": True, "frontmost": True, "focusedRole": "TextArea", "focusedValue": self.value}

    async def open(self, url: str) -> None:
        from urllib.parse import parse_qs, urlparse

        self.links.append(url)
        self.value = parse_qs(urlparse(url).query)["text"][0]


def brain_with(make_brain, approve_all, *people: tuple[str, str, str]):
    from jarvis_brain.tools import messaging

    b = make_brain(approve_all)
    box = Box()

    async def find(name: str) -> dict[str, Any]:
        rows = [{"name": n, "label": label, "phone": p, "whatsapp_number": wa_number(p, "91")} for n, label, p in people if name.lower() in n.lower()]
        names = sorted({r["name"] for r in rows})
        return {"query": name, "people": names, "numbers": rows, "note": "" if rows else "this Mac's Contacts app is empty"}

    wa = WhatsApp(UI(box.helper), opener=box.open, find=find)
    b.registry._tools["whatsapp_send"] = b.registry.get("whatsapp_send").__class__(**{**b.registry.get("whatsapp_send").__dict__, "fn": wa.send, "precheck": wa.precheck})
    b.registry._tools["contacts_find"] = b.registry.get("contacts_find").__class__(**{**b.registry.get("contacts_find").__dict__, "fn": find})
    asked: list[str] = []

    def approve(kind: str, p: Any) -> None:  # stands in for the owner tapping Approve
        if kind == "request" and p:
            asked.append(p.summary)
            asyncio.ensure_future(b.gate.resolve(p.id, True))

    b.gate.on_change(approve)
    return b, box, asked


def run(b, said: str) -> str:
    from jarvis_brain.context import request_text

    async def go() -> str:
        request_text.set(said)
        return await b.agent.run(said, "now")

    return asyncio.run(go())


def test_typed_number_is_sent_without_the_model_and_with_approval(make_brain, approve_all):
    b, box, asked = brain_with(make_brain, approve_all)
    b.agent.provider = None  # no model at all: the rules alone handle it
    reply = run(b, "Send a message to +91 98765 43210 saying hi from WhatsApp")
    assert asked == ["Send a WhatsApp message to +91 98765 43210: “hi”"]
    assert reply.startswith("Sent to") and box.keys == ["return"]


def test_name_is_looked_up_and_ambiguity_is_asked_not_guessed(make_brain, approve_all):
    b, box, asked = brain_with(make_brain, approve_all, ("Ezra Rao", "mobile", "+91 98765 43210"), ("Ezra Sharma", "mobile", "+91 91234 56789"))
    reply = run(b, "open whatsapp and send msg to Ezra saying hi")
    assert "More than one contact" in reply and "Nothing was sent" in reply and asked == [] and box.links == []
    reply = run(b, "open whatsapp and send msg to Ezra Rao saying hi")
    assert asked == ["Send a WhatsApp message to Ezra Rao (+91 98765 43210): “hi”"] and reply.startswith("Sent to")


def test_unknown_name_sends_nothing(make_brain, approve_all):
    b, box, asked = brain_with(make_brain, approve_all)
    reply = run(b, "Send a message saying hi to Nova Kodi from whatsapp")
    assert "don't have Nova Kodi saved" in reply and "Nothing was sent" in reply and asked == [] and box.links == []


def test_several_numbers_for_one_person_are_asked_unless_one_is_mobile(make_brain, approve_all):
    b, box, asked = brain_with(make_brain, approve_all, ("Nova Kodi", "home", "+91 40 1234 5678"), ("Nova Kodi", "work", "+91 40 8765 4321"))
    assert "more than one number" in run(b, "send hi to Nova Kodi on whatsapp") and asked == []
    b, box, asked = brain_with(make_brain, approve_all, ("Nova Kodi", "home", "+91 40 1234 5678"), ("Nova Kodi", "mobile", "+91 98765 00000"))
    assert run(b, "send hi to Nova Kodi on whatsapp").startswith("Sent to") and "+91 98765 00000" in asked[0]


def test_rejected_approval_sends_nothing(make_brain, deny_all):
    from jarvis_brain.tools import messaging  # noqa: F401

    b = make_brain(deny_all)
    b.agent.provider = None
    box = Box()
    wa = WhatsApp(UI(box.helper), opener=box.open, find=None)
    spec = b.registry.get("whatsapp_send")
    b.registry._tools["whatsapp_send"] = spec.__class__(**{**spec.__dict__, "fn": wa.send, "precheck": wa.precheck})

    async def answer_no() -> str:
        from jarvis_brain.context import request_text

        request_text.set("send hi to +91 98765 43210 on whatsapp")
        task = asyncio.ensure_future(b.agent.run("send hi to +91 98765 43210 on whatsapp", "now"))
        while not b.gate.pending():
            await asyncio.sleep(0.01)
        await b.gate.resolve(b.gate.pending()[0].id, False)
        return await task

    reply = asyncio.run(answer_no())
    assert reply.startswith("Okay, I won't send") and box.links == [] and box.keys == []


@pytest.mark.parametrize(
    "said, to, text",
    [
        ("send a message to +91 98765 43210 saying hi and tell him who you are on whatsapp", "+91 98765 43210", "hi"),
        ("Send a message to Nova on WhatsApp saying hello, also tell her who you are", "Nova", "hello"),
        ("send a message to Nova Kodi on whatsapp and tell her who you are", "Nova Kodi", ""),
        ("send hi to Nova on whatsapp and tell her about yourself", "Nova", "hi"),
        ("whatsapp Nova: hey! introduce yourself", "Nova", "hey"),
    ],
)
def test_tell_them_who_you_are_adds_the_introduction(said, to, text):
    assert message_intent(said) == SendMessage(to=to, text=text, intro=True)


def test_the_introduction_is_three_lines_and_follows_the_message():
    from jarvis_brain.intents import compose

    msg = compose(SendMessage(to="Nova", text="hi", intro=True), owner="Ezra")
    lines = msg.split("\n")
    assert lines[0] == "hi" and len(lines) == 4
    assert lines[1] == "I'm FRIDAY, Ezra's personal AI assistant."
    assert compose(SendMessage(to="Nova", text="hi"), owner="Ezra") == "hi"  # no intro unless asked


def test_an_empty_box_that_reads_as_nothing_counts_as_sent():
    """WhatsApp reports an empty message box as having no value at all; that was wrongly read as 'not sent'."""

    class EmptyIsNothing(Box):
        async def helper(self, *args: str) -> dict[str, Any]:
            if args[0] == "key":
                self.keys.append(args[2])
                self.value = ""
            return {"ok": True, "frontmost": True, "focusedRole": "TextArea", "focusedValue": self.value or None}

    box = EmptyIsNothing()
    wa = WhatsApp(UI(box.helper), opener=box.open, find=None)

    async def go() -> dict[str, Any]:
        from jarvis_brain.context import request_text

        request_text.set("send hi to +91 98765 43210 on whatsapp")
        return await wa.send(phone="+91 98765 43210", text="hi")

    r = asyncio.run(go())
    assert r["verified"] is True and "emptied" in r["evidence"]
    with pytest.raises(RuntimeError):  # and once Enter was pressed, the same message can't go out again right away
        asyncio.run(go())


def test_same_thing_repeats_the_last_message(make_brain, approve_all):
    b, box, asked = brain_with(make_brain, approve_all, ("Tanu Oakwood", "mobile", "+91 98765 43210"), ("Kavya Riverdale", "mobile", "+91 91234 56789"))
    assert run(b, "message Tanu that I'm busy right now").startswith("Sent to Tanu Oakwood")
    assert run(b, "message Kavya the same thing").startswith("Sent to Kavya Riverdale")
    assert asked == ["Send a WhatsApp message to Tanu Oakwood (+91 98765 43210): “I'm busy right now”",
                     "Send a WhatsApp message to Kavya Riverdale (+91 91234 56789): “I'm busy right now”"]
