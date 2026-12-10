"""Phase 3: typing into apps and WhatsApp messages. The Accessibility helper, Contacts and WhatsApp are stand-ins here:
nothing is typed or sent by these tests."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tests.conftest import mac_only

from jarvis_brain.remote.tasks import S, judge
from jarvis_brain.security.tiers import Tier
from jarvis_brain.tools.messaging import WhatsApp, wa_number
from jarvis_brain.tools.ui import UI


class FakeApp:
    """Stands in for jarvis-ax driving one app with a message box. `sends` = Enter empties the box (a chat app)."""

    def __init__(self, front: bool = True, box: bool = True, readable: bool = True, sends: bool = True) -> None:
        self.front, self.box, self.readable, self.sends = front, box, readable, sends
        self.value = ""
        self.typed: list[str] = []
        self.keys: list[str] = []

    def _focus(self) -> dict[str, Any]:
        if not self.box:
            return {"focusedRole": "Window", "focusedValue": None}
        return {"focusedRole": "TextArea", "focusedLabel": "Message", "focusedValue": self.value if self.readable else None}

    async def __call__(self, *args: str) -> dict[str, Any]:
        cmd = args[0]
        if cmd == "activate":
            return {"ok": self.front, "error": "" if self.front else "did not come to the front"}
        if cmd == "focused":
            return {"ok": True, **self._focus()}
        if cmd == "typetext":
            if not self.front:
                return {"ok": False, "error": "not the frontmost app; nothing was typed"}
            self.typed.append(args[2])
            self.value += args[2]
            return {"ok": True, "typed": len(args[2]), **self._focus()}
        if cmd == "key":
            self.keys.append(args[2])
            if args[2] == "return" and self.sends:
                self.value = ""
            return {"ok": True, **self._focus()}
        return {"ok": True}


# ---------------------------------------------------------------- typing into any app


def test_type_and_send_is_verified_by_the_box_emptying():
    app = FakeApp()
    r = asyncio.run(UI(app).type_text("Claude", "summarise my day", press_enter=True))
    assert r["verified"] is True and "sent" in r["evidence"] and app.keys == ["return"]


def test_type_without_enter_never_sends():
    app = FakeApp()
    r = asyncio.run(UI(app).type_text("Notes", "groceries: milk", press_enter=False))
    assert r["verified"] is True and "not sent" in r["evidence"] and app.keys == []


def test_enter_is_never_pressed_when_the_text_cannot_be_confirmed():
    app = FakeApp(readable=False)
    r = asyncio.run(UI(app).type_text("Claude", "hello", press_enter=True))
    assert r["verified"] is False and "Enter was NOT pressed" in r["evidence"] and app.keys == []


def test_nothing_is_typed_without_a_text_box():
    app = FakeApp(box=False)
    with pytest.raises(RuntimeError) as e:
        asyncio.run(UI(app).wait_field("Claude", seconds=0.6))
    assert "no text box" in str(e.value) and app.typed == []


def test_new_lines_are_flattened_so_they_cannot_send_early():
    app = FakeApp()
    asyncio.run(UI(app).type_text("Claude", "line one\nline two", press_enter=False))
    assert app.typed == ["line one line two"]


# ---------------------------------------------------------------- WhatsApp


def contacts(*people: tuple[str, str]):
    async def find(name: str) -> dict[str, Any]:
        rows = [{"name": n, "label": "mobile", "phone": p, "whatsapp_number": wa_number(p, "91")} for n, p in people if name.lower() in n.lower()]
        names = sorted({r["name"] for r in rows})
        return {"query": name, "people": names, "numbers": rows, "note": f"{len(names)} different people match" if len(names) > 1 else ""}

    return find


class FakeWhatsApp(FakeApp):
    """WhatsApp: opening a whatsapp://send link puts the text in the chat's box (unless the number isn't on WhatsApp)."""

    def __init__(self, on_whatsapp: bool = True, **kw: Any) -> None:
        super().__init__(**kw)
        self.on_whatsapp = on_whatsapp
        self.links: list[str] = []

    async def open(self, url: str) -> None:
        from urllib.parse import parse_qs, urlparse

        self.links.append(url)
        if self.on_whatsapp:
            self.value = parse_qs(urlparse(url).query)["text"][0]


def wa(app: FakeWhatsApp, *people: tuple[str, str]) -> WhatsApp:
    return WhatsApp(UI(app), opener=app.open, find=contacts(*people))


def test_whatsapp_send_to_a_saved_number():
    app = FakeWhatsApp()
    r = asyncio.run(wa(app, ("Ezra Rao", "+91 98765 43210")).send("Ezra Rao", "+91 98765 43210", "hi"))
    assert r["verified"] is True and "sent to Ezra Rao (+919876543210)" in r["evidence"]
    assert app.links == ["whatsapp://send?phone=919876543210&text=hi"] and app.keys == ["return"]


def test_numbers_not_in_contacts_are_refused():
    app = FakeWhatsApp()
    with pytest.raises(PermissionError):
        asyncio.run(wa(app, ("Ezra Rao", "+91 98765 43210")).send("Ezra Rao", "+91 90000 00000", "hi"))
    assert app.links == [] and app.keys == []  # nothing opened, nothing sent


def test_ambiguous_names_are_never_guessed():
    app = FakeWhatsApp()
    w = wa(app, ("Ezra Rao", "+91 98765 43210"), ("Ezra Sharma", "+91 91234 56789"))
    with pytest.raises(LookupError):
        asyncio.run(w.send("Ezra", "+91 98765 43210", "hi"))
    assert app.links == []
    # Naming one person exactly is fine, but only with that person's own number.
    with pytest.raises(PermissionError):
        asyncio.run(w.send("Ezra Sharma", "+91 98765 43210", "hi"))
    assert asyncio.run(w.send("Ezra Sharma", "+91 91234 56789", "hi"))["verified"] is True


def test_no_enter_when_whatsapp_did_not_open_the_chat():
    app = FakeWhatsApp(on_whatsapp=False)
    r = asyncio.run(wa(app, ("Ezra Rao", "+91 98765 43210")).send("Ezra Rao", "+91 98765 43210", "hi"))
    assert r["verified"] is False and "NOT pressed" in r["evidence"] and app.keys == []


def test_the_same_message_is_not_sent_twice():
    app = FakeWhatsApp()
    w = wa(app, ("Ezra Rao", "+91 98765 43210"))
    asyncio.run(w.send("Ezra Rao", "+91 98765 43210", "hi"))
    with pytest.raises(RuntimeError):
        asyncio.run(w.send("Ezra Rao", "+91 98765 43210", "hi"))
    assert app.keys == ["return"]


def test_draft_only_never_presses_enter():
    app = FakeWhatsApp()
    r = asyncio.run(wa(app, ("Ezra Rao", "+91 98765 43210")).send("Ezra Rao", "+91 98765 43210", "see you at 5", send=False))
    assert r["verified"] is True and "NOT sent" in r["evidence"] and app.keys == []


def test_local_numbers_get_the_country_code():
    assert wa_number("98765 43210", "91") == "919876543210"
    assert wa_number("098765 43210", "91") == "919876543210"
    assert wa_number("+1 (415) 555-0100") == "14155550100"
    assert wa_number("0044 20 7946 0958") == "442079460958"


# ---------------------------------------------------------------- approval and reporting


@mac_only
def test_every_message_and_send_asks_first_and_says_exactly_what(make_brain, approve_all):
    reg = make_brain(approve_all).registry
    assert reg.get("contacts_find").tier is Tier.FREE
    for n in ["whatsapp_send", "message_send"]:
        assert reg.get(n).tier is Tier.CONFIRM, n  # a message goes to another person: that asks
    for n in ["ui_type_text", "ui_key"]:
        assert reg.get(n).tier is Tier.FREE, n  # typing into an app on this Mac does not
    s = reg.get("whatsapp_send").describe({"name": "Ezra Rao", "phone": "+91 98765 43210", "text": "hi"})
    assert s == "Send a WhatsApp message to Ezra Rao (+91 98765 43210): “hi”"
    s = reg.get("ui_type_text").describe({"app": "Claude", "text": "summarise my day", "press_enter": True})
    assert s == "Type “summarise my day” into Claude and press Enter (this sends it)"


def test_open_whatsapp_and_send_is_one_job_done():
    step = {"tool": "whatsapp_send", "summary": "Send…", "ok": True, "verified": True, "evidence": "sent"}
    assert judge("open whatsapp and send msg to Ezra saying hi", [step])[0:2] == (S.COMPLETED, "verified")
    found = {"tool": "contacts_find", "summary": "Look up", "ok": True}
    state, outcome, report = judge("open whatsapp and send msg to Ezra saying hi", [found])
    assert outcome == "partial" and "Not done: “send msg to Ezra saying hi”" in report


@mac_only
def test_enter_is_only_pressed_when_the_request_asks_to_send(make_brain, approve_all):
    from jarvis_brain.context import request_text

    spec = make_brain(approve_all).registry.get("ui_type_text")
    args = {"app": "TextEdit", "text": "hello", "press_enter": True}  # the model wanted to send
    tok = request_text.set("Type hello from jarvis into TextEdit")
    try:
        fixed = spec.prepare(args)
        assert fixed["press_enter"] is False and spec.describe(fixed).endswith("(without sending)")
    finally:
        request_text.reset(tok)
    for asked in ["ask Claude what the weather is", "send hi in the chat", "message Claude saying thanks"]:
        tok = request_text.set(asked)
        try:
            assert spec.prepare(args)["press_enter"] is True, asked
        finally:
            request_text.reset(tok)


def test_a_number_the_owner_typed_can_be_messaged_without_contacts():
    from jarvis_brain.context import request_text

    app = FakeWhatsApp()
    w = wa(app)  # empty Contacts, like a Mac whose contacts live on an Android phone
    tok = request_text.set("Send a message to +91 98765 43210 saying hi from whatsapp")
    try:
        r = asyncio.run(w.send("+91 98765 43210", "9876543210", "hi"))
    finally:
        request_text.reset(tok)
    assert r["verified"] is True and "+919876543210" in r["evidence"] and app.keys == ["return"]


def test_a_number_the_model_made_up_is_still_refused():
    from jarvis_brain.context import request_text

    app = FakeWhatsApp()
    tok = request_text.set("Send hi to Nova on whatsapp")  # no number in the owner's words
    try:
        with pytest.raises(PermissionError):
            asyncio.run(wa(app).send("Nova", "+91 90000 00000", "hi"))
    finally:
        request_text.reset(tok)
    assert app.links == [] and app.keys == []


def test_whatsapp_to_a_typed_number_needs_no_name(make_brain, approve_all):
    spec = make_brain(approve_all).registry.get("whatsapp_send")
    assert spec.describe({"phone": "+91 98765 43210", "text": "hi"}) == "Send a WhatsApp message to +91 98765 43210: “hi”"
    assert "name" not in spec.params["required"]


def test_calls_that_cannot_run_are_rejected_before_any_approval(make_brain):
    asked: list[str] = []

    async def verifier(reason: str) -> bool:
        asked.append(reason)
        return True

    b = make_brain(verifier)
    from jarvis_brain.llm.base import ToolCall, Turn

    class Model:
        name, cloud = "scripted-test-double", False
        turns = [Turn(tool_calls=[ToolCall("c1", "whatsapp_send", {"phone": "+91 98765 43210", "message": "hi"})]), Turn(text="ok")]

        async def chat(self, system, messages, tools):  # noqa: ANN001
            return self.turns.pop(0)

    b.agent.provider = Model()
    pending: list[Any] = []
    b.gate.on_change(lambda kind, p: pending.append(p) if kind == "request" else None)
    asyncio.run(b.agent.run("use whatsapp to greet +91 98765 43210", "now"))  # wording the fixed rules leave to the model
    assert pending == [] and asked == []  # "message" instead of "text": refused up front, nobody was asked to approve
    assert any("no value for text" in str(m.get("content")) for m in b.agent._history if m["role"] == "tool")


# ---------------------------------------------------------------- finding people by what the owner says


NAMES = ["Kavya Riverdale", "Anya Ma'am Riverdal", "Tanu Oakwood", "Jay Varma Sri Riverdal", "Sai Kumar", "Paloma Riverdal", "Neha Mom", "Daddy", "Nanna", "Lia Mehta", "Zoë O'Neil"]


def test_names_match_whatever_the_case_spelling_or_accent():
    from jarvis_brain.tools.messaging import match_names

    assert match_names(NAMES, "kavya") == (["Kavya Riverdale"], False)
    assert match_names(NAMES, "zoe o neil") == (["Zoë O'Neil"], False)
    assert match_names(NAMES, "kavyaa") == (["Kavya Riverdale"], True)  # a near spelling: flagged, never silent
    assert match_names(NAMES, "Liaa") == (["Lia Mehta"], True)
    assert match_names(NAMES, "zzzqq") == ([], False)


def test_mum_and_dad_words_find_the_saved_parent_and_not_look_alikes():
    from jarvis_brain.tools.messaging import match_names

    assert match_names(NAMES, "mummy") == (["Neha Mom"], False)
    assert match_names(NAMES, "mom")[0] == ["Neha Mom"]
    assert set(match_names(NAMES, "papa")[0]) == {"Daddy", "Nanna"}
    assert "Paloma Riverdal" not in match_names(NAMES, "papa")[0]


def test_a_taught_nickname_wins():
    from jarvis_brain.tools.messaging import match_names

    assert match_names(NAMES, "tj", {"tj": "Jay Varma Sri Riverdal"}) == (["Jay Varma Sri Riverdal"], False)


def test_contacts_find_uses_the_saved_names_and_says_when_a_contact_has_no_number(monkeypatch, tmp_path):
    from jarvis_brain.tools import messaging

    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(messaging, "_names_cache", None)

    async def osa(script: str, *args: str) -> str:
        if script == messaging._NAMES:
            return "\n".join(["Kavya Riverdale", "Ezra Kamala"])
        return {"Kavya Riverdale": "Kavya Riverdale\tmobile\t+91 98765 43210\n"}.get(args[0], "")

    monkeypatch.setattr(messaging, "osa", osa)
    r = asyncio.run(messaging.contacts_find("Kavyaa"))
    assert r["people"] == ["Kavya Riverdale"] and r["fuzzy"] is True and "closest spelling" in r["note"]
    r = asyncio.run(messaging.contacts_find("Ezra"))
    assert r["people"] == [] and r["closest"] == ["Ezra Kamala"] or "no phone number" in r["note"]


# ---------------------------------------------------------------- "message X …" without saying WhatsApp, and calls


def test_message_requests_without_the_word_whatsapp_are_still_messages():
    from jarvis_brain.intents import message_intent

    m = message_intent("message Tanu that I'm busy right now")
    assert (m.to, m.text, m.soft) == ("Tanu", "I'm busy right now", False)  # clear enough to answer itself if Tanu is unknown
    assert message_intent("tell Tanu that I'm busy").soft is True  # vaguer: unknown names go on to the model
    assert message_intent("tell mom that I'll be late").to == "mom"
    m = message_intent("text Jay Varma I'm in a meeting call you later")
    assert m.to == "Jay" and ("Jay Varma", "I'm in a meeting call you later") in m.alts
    for not_a_message in ["email Rahul that hi", "tell me a joke", "send the report to Rahul", "message me when it's done", "text"]:
        assert message_intent(not_a_message) is None, not_a_message


def test_call_requests():
    from jarvis_brain.intents import call_intent

    for said, who in [("call Tanu", "Tanu"), ("hey friday call mom on whatsapp", "mom"), ("give Kavya a call", "Kavya"), ("make a whatsapp call to Anya", "Anya"), ("ring Jay Varma", "Jay Varma")]:
        assert call_intent(said).to == who, said
    assert call_intent("call Rahul and tell him I'm busy").wants_talk is True
    for no in ["call me back", "call it a day", "call a cab", "what is a call stack", "call me when you're done", "email Rahul about the call"]:
        assert call_intent(no) is None, no


class FakeCallApp(FakeWhatsApp):
    """Adds the pieces a call needs: the Chat > Voice Call menu and a call screen that appears after it."""

    def __init__(self, shows_call: bool = True, focus_in_box: bool = True, **kw: Any) -> None:
        super().__init__(**kw)
        self.shows_call, self.menus, self.calling, self.focus_in_box = shows_call, [], False, focus_in_box

    async def open(self, url: str) -> None:
        self.links.append(url)

    def _focus(self) -> dict[str, Any]:
        if not self.focus_in_box:  # the real failure: the chat is open but the message box is not focused (WhatsApp was not frontmost)
            return {"focusedRole": "Group", "focusedLabel": "", "focusedValue": None}
        return {"focusedRole": "TextArea", "focusedLabel": "\u200eCompose message", "focusedValue": None}  # the real app: an empty box has no value

    async def __call__(self, *args: str) -> dict[str, Any]:
        if args[0] == "press":
            self.menus.append("press " + args[2])
            self.calling = self.shows_call
            return {"ok": True, "pressed": "Start voice call with Tanu", "windowBefore": "WhatsApp", "windowAfter": "WhatsApp"}
        if args[0] == "menu":
            self.menus.append(" > ".join(args[2:]))
            self.calling = self.shows_call
            return {"ok": True}
        if args[0] == "tree":
            return {"ok": True, "app": "WhatsApp", "window": "WhatsApp", "texts": ["Calling…", "Ringing"] if self.calling else ["Chats"],
                    "elements": [] if self.calling else [{"title": "\u200eStart voice call with Tanu"}]}
        return await super().__call__(*args)


def test_a_call_opens_that_chat_then_chooses_voice_call_and_reports_what_it_saw():
    app = FakeCallApp()
    r = asyncio.run(wa(app, ("Tanu Oakwood", "+91 98765 43210")).call("Tanu Oakwood", "+91 98765 43210"))
    assert r["verified"] is True and "calling Tanu (+919876543210)" in r["evidence"]
    assert app.links == ["whatsapp://send?phone=919876543210"] and app.menus == ["press Start voice call"]
    assert app.keys == [] and app.typed == []  # a call types nothing and presses no Enter


def test_the_chat_counts_as_open_when_its_call_button_is_there_even_if_the_box_is_not_focused():
    app = FakeCallApp(focus_in_box=False)
    r = asyncio.run(wa(app, ("Tanu Oakwood", "+91 98765 43210")).call("Tanu Oakwood", "+91 98765 43210"))
    assert r["verified"] is True and app.menus == ["press Start voice call"]


def test_no_call_screen_means_not_confirmed_and_a_number_not_in_contacts_is_refused():
    app = FakeCallApp(shows_call=False)
    r = asyncio.run(wa(app, ("Tanu Oakwood", "+91 98765 43210")).call("Tanu Oakwood", "+91 98765 43210"))
    assert r["verified"] is False and "no call screen appeared" in r["evidence"]
    other = FakeCallApp()
    with pytest.raises(PermissionError):
        asyncio.run(wa(other, ("Tanu Oakwood", "+91 98765 43210")).call("Tanu Oakwood", "+91 90000 00000"))
    assert other.menus == [] and other.links == []


def test_the_same_person_is_not_rung_twice_in_a_minute():
    app = FakeCallApp()
    w = wa(app, ("Tanu Oakwood", "+91 98765 43210"))
    asyncio.run(w.call("Tanu Oakwood", "+91 98765 43210"))
    with pytest.raises(RuntimeError):
        asyncio.run(w.call("Tanu Oakwood", "+91 98765 43210"))
    assert len(app.menus) == 1


def test_a_call_asks_first_and_hanging_up_does_not(make_brain, approve_all):
    reg = make_brain(approve_all).registry
    assert reg.get("whatsapp_call").tier is Tier.CONFIRM
    assert reg.get("whatsapp_end_call").tier is Tier.FREE and reg.get("contacts_alias").tier is Tier.FREE
    assert reg.get("whatsapp_call").describe({"name": "Tanu Oakwood", "phone": "+91 98765 43210"}) == "Start a WhatsApp voice call to Tanu Oakwood (+91 98765 43210)"


def test_teaching_a_nickname(monkeypatch, tmp_path):
    from jarvis_brain.intents import alias_intent
    from jarvis_brain.tools import messaging

    assert alias_intent("remember mummy is Neha Mom") == ("mummy", "Neha Mom")
    assert alias_intent("what is a dog") is None
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(messaging, "_names_cache", None)

    async def osa(script: str, *args: str) -> str:
        return "Neha Mom\nTina Mom\nAmma"

    monkeypatch.setattr(messaging, "osa", osa)
    r = asyncio.run(messaging._alias("mummy", "Amma"))
    assert r["verified"] is True and messaging.match_names(["Neha Mom", "Tina Mom", "Amma"], "mummy", messaging.load_aliases()) == (["Amma"], False)
    with pytest.raises(LookupError):
        asyncio.run(messaging._alias("mum2", "Mom"))  # matches two contacts: never guessed


# ---------------------------------------------------------------- real-use failures (a nickname, Arjun_05) turned into tests


def test_voice_and_chat_names_find_the_saved_contact():
    from jarvis_brain.tools.messaging import match_names

    names = ["Ravi Kamala", "Arjun", "Rahul Sharma", "Rahul Das", "Anya Ma'am Riverdal"]
    assert match_names(names, "Ravi La") == (["Ravi Kamala"], True)  # heard "La" for "Kamala"
    assert match_names(names, "Arjun_05") == (["Arjun"], True)  # WhatsApp's profile name, saved as just Arjun
    assert match_names(names, "Rahul Verma") == ([], False)  # a different surname is a different person


def test_a_mistyped_number_is_caught_before_anyone_is_asked_to_approve():
    with pytest.raises(ValueError, match="11 digits|has 11 digits"):
        wa_number("99876543210", "91")  # one digit too many, the real failure that cost a 12 second wait and a wasted approval
    assert wa_number("9876543210", "91") == "919876543210"
    assert wa_number("919876543210", "91") == "919876543210"
    with pytest.raises(ValueError):
        wa_number("12345678901234567", "91")


def test_a_number_that_isnt_the_contacts_is_refused_before_the_approval_not_after():
    app = FakeWhatsApp()
    w = wa(app, ("Arjun", "+91 90000 11111"))
    asyncio.run(w.precheck({"name": "Arjun", "phone": "+91 90000 11111"}))  # fine
    with pytest.raises(PermissionError):
        asyncio.run(w.precheck({"name": "Arjun", "phone": "+91 90000 00000"}))
    with pytest.raises(PermissionError):
        asyncio.run(w.precheck({"name": "Zed", "phone": "+91 90000 11111"}))  # a number that belongs to nobody the owner named
    assert app.links == [] and app.keys == []


def test_a_contact_saved_with_exactly_that_name_beats_look_alikes():
    from jarvis_brain.tools.messaging import match_names

    assert match_names(["dad", "Daddy", "Nanna"], "dad") == (["dad"], False)
    assert match_names(["dad", "Daddy", "Nanna"], "ravi", {"ravi": "dad"}) == (["dad"], False)  # "Ravi is saved as dad"
