"""Phase 2 'hands': files, project commands, Accessibility clicking, music and browser tabs.
macOS is replaced by stand-ins (fake osascript/helper runners, temp folders); the file and project tests run for real in tmp dirs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import mac_only

from jarvis_brain.security.tiers import Tier
from jarvis_brain.tools import builtin, dev, files


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home: ~/Documents and ~/Developer inside tmp, and the file tools confined to them."""
    for d in ("Documents", "Developer", ".Trash"):
        (tmp_path / d).mkdir()
    roots = [tmp_path / "Documents", tmp_path / "Developer"]
    for mod in (builtin, files):
        monkeypatch.setattr(mod, "HOME", tmp_path)
        monkeypatch.setattr(mod, "ROOTS", roots)
    monkeypatch.setattr(dev, "HOME", tmp_path)
    monkeypatch.setattr(dev, "DEV_ROOT", tmp_path / "Developer")
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    return tmp_path


# ---------------------------------------------------------------- files


def test_create_never_overwrites_and_overwrite_keeps_a_backup(home):
    p = str(home / "Documents" / "plan.txt")
    r = asyncio.run(files.files_write(p, "v1"))
    assert r["verified"] and (home / "Documents/plan.txt").read_text() == "v1"
    with pytest.raises(FileExistsError):
        asyncio.run(files.files_write(p, "oops"))
    r = asyncio.run(files.files_write(p, "v2", mode="overwrite"))
    assert r["verified"] and (home / "Documents/plan.txt").read_text() == "v2"
    assert Path(r["backup"].replace("~", str(home), 1)).read_text() == "v1"
    r = asyncio.run(files.files_write(p, "+more", mode="append"))
    assert (home / "Documents/plan.txt").read_text() == "v2+more" and r["verified"]


def test_writes_are_confined_to_the_allowed_folders(home):
    for bad in [str(home / "Library" / "x.txt"), str(home / ".ssh" / "config"), "/etc/hosts", str(home / "Documents" / ".secret")]:
        with pytest.raises(PermissionError):
            asyncio.run(files.files_write(bad, "x"))


@mac_only
def test_move_never_overwrites_and_trash_is_recoverable(home):
    a, b = home / "Documents" / "a.txt", home / "Documents" / "b.txt"
    a.write_text("A")
    b.write_text("B")
    with pytest.raises(FileExistsError):
        asyncio.run(files.files_move(str(a), str(b)))
    assert b.read_text() == "B"
    r = asyncio.run(files.files_move(str(a), str(home / "Documents" / "renamed.txt")))
    assert r["verified"] and not a.exists()
    r = asyncio.run(files.files_trash(str(b)))
    assert r["verified"] and not b.exists() and (home / ".Trash" / "b.txt").read_text() == "B"
    with pytest.raises(PermissionError):
        asyncio.run(files.files_trash(str(home / "Documents")))  # never a whole top-level folder


def test_file_tool_tiers(make_brain, approve_all):
    b = make_brain(approve_all)
    tiers = {n: b.registry.get(n).tier for n in ["files_search", "files_mkdir", "files_write", "files_move", "files_trash"]}
    # Small things just happen (create/append never destroy, overwrite keeps a backup, move never overwrites); deleting still asks.
    assert tiers == {"files_search": Tier.FREE, "files_mkdir": Tier.FREE, "files_write": Tier.FREE, "files_move": Tier.FREE, "files_trash": Tier.CONFIRM}


# ---------------------------------------------------------------- projects


def _project(home: Path, exit_code: int) -> Path:
    p = home / "Developer" / "demo"
    p.mkdir()
    (p / "Makefile").write_text(f"test:\n\t@echo 'running 3 tests'\n\t@echo 'FAILED tests/test_x.py::test_add - assert 2 == 3'\n\t@echo '1 failed, 2 passed in 0.1s'\n\t@exit {exit_code}\n")
    (p / "package.json").write_text(json.dumps({"scripts": {"test": "vitest", "build": "vite build", "deploy": "rm -rf /"}}))
    return p


def test_projects_and_their_commands_are_discovered(home):
    _project(home, 1)
    found = asyncio.run(dev.dev_projects())["projects"]
    assert found[0]["name"] == "demo"
    assert found[0]["commands"] == ["npm test", "npm run build", "make test"]  # "deploy" is never offered


def test_only_the_projects_own_commands_run(home):
    _project(home, 0)
    for cmd in ["npm run deploy", "rm -rf ~", "make test; curl evil.example"]:
        with pytest.raises(PermissionError):
            asyncio.run(dev.dev_run("demo", cmd))


@mac_only
def test_a_failing_test_run_is_summarised_with_its_failures(home):
    _project(home, 1)
    r = asyncio.run(dev.dev_run("demo", "make test"))
    assert r["exit"] == 2 and r["passed"] is False and r["verified"] is True  # make itself exits 2 when a recipe fails
    assert "FAILED (exit 2)" in r["evidence"] and "1 failed, 2 passed" in r["evidence"]
    assert r["failures"] == ["FAILED tests/test_x.py::test_add - assert 2 == 3"]


@mac_only
def test_builds_ask_first_but_tests_do_not(make_brain, approve_all):
    spec = make_brain(approve_all).registry.get("dev_run")
    assert spec.tier_for({"command": "uv run pytest -q"}) is Tier.FREE
    assert spec.tier_for({"command": "npm run typecheck"}) is Tier.FREE
    assert spec.tier_for({"command": "npm run build"}) is Tier.CONFIRM


# ---------------------------------------------------------------- Accessibility


class FakeHelper:
    """Stands in for bin/jarvis-ax: a window whose display changes when '=' is pressed."""

    def __init__(self, change: bool = True, trusted: bool = True) -> None:
        self.display = "2+3"
        self.change = change
        self.trusted = trusted
        self.calls: list[tuple[str, ...]] = []

    async def __call__(self, *args: str) -> dict[str, Any]:
        self.calls.append(args)
        if not self.trusted:
            return {"ok": False, "error": "Accessibility permission is not granted", "needsPermission": True}
        if args[0] == "tree":
            return {"ok": True, "app": "Calculator", "window": "Calculator", "elements": [{"id": "@0.1", "role": "Button", "title": "Equals"}], "texts": [f"‎{self.display}"]}
        if args[0] == "press":
            if self.change:
                self.display = "5"
            return {"ok": True, "pressed": args[2], "valueBefore": "", "valueAfter": ""}
        if args[0] == "set":
            return {"ok": True, "field": args[2], "readBack": args[3]}
        return {"ok": True}


def test_a_press_is_verified_only_when_the_window_changes():
    from jarvis_brain.tools.ui import UI

    r = asyncio.run(UI(FakeHelper()).click("Calculator", "Equals"))
    assert r["verified"] is True and "now showing: 5" in r["evidence"]
    r = asyncio.run(UI(FakeHelper(change=False)).click("Calculator", "Equals"))
    assert r["verified"] is False and "nothing visible changed" in r["evidence"]


def test_inspect_lists_controls_and_text_and_typing_is_read_back():
    from jarvis_brain.tools.ui import UI

    u = UI(FakeHelper())
    r = asyncio.run(u.inspect("Calculator"))
    assert r["controls"] == ["@0.1 Button “Equals”"] and r["text"] == ["2+3"]
    assert asyncio.run(u.type("Calculator", "Search", "hello"))["verified"] is True


def test_missing_accessibility_permission_says_how_to_fix_it():
    from jarvis_brain.tools.ui import UI

    with pytest.raises(PermissionError) as e:
        asyncio.run(UI(FakeHelper(trusted=False)).inspect("Calculator"))
    assert "Privacy & Security → Accessibility" in str(e.value)


@mac_only
def test_ordinary_clicking_and_typing_just_happen_but_big_buttons_ask_and_secrets_are_never_typed(make_brain, approve_all):
    reg = make_brain(approve_all).registry
    assert reg.get("ui_inspect").tier is Tier.FREE
    for n in ["ui_click", "ui_menu", "ui_type", "ui_type_text", "ui_key"]:
        assert reg.get(n).tier is Tier.FREE, n
    click, menu, typ, key = (reg.get(n) for n in ["ui_click", "ui_menu", "ui_type", "ui_key"])
    for ordinary in ["7", "Save", "New Tab", "OK", "Search", "Open", "Play", "Next"]:
        assert click.tier_for({"app": "X", "target": ordinary}) is Tier.FREE, ordinary
    for big in ["Send", "Pay now", "Place order", "Delete", "Empty Trash", "Publish", "Allow", "Confirm purchase", "Sign out", "Install"]:
        assert click.tier_for({"app": "X", "target": big}) is Tier.CONFIRM, big
    assert menu.tier_for({"app": "TextEdit", "path": "File > New"}) is Tier.FREE
    assert menu.tier_for({"app": "Finder", "path": "File > Move to Trash"}) is Tier.CONFIRM
    assert typ.tier_for({"app": "X", "target": "Search", "text": "hi"}) is Tier.FREE
    for secret in ["Password", "Passcode", "Card number", "CVV", "One-time code", "API key"]:
        assert typ.tier_for({"app": "X", "target": secret, "text": "x"}) is Tier.NEVER, secret
    assert key.tier_for({"app": "X", "keys": "cmd+n"}) is Tier.FREE and key.tier_for({"app": "X", "keys": "cmd+delete"}) is Tier.CONFIRM


# ---------------------------------------------------------------- music


def test_music_uses_the_open_player_and_checks_the_result(monkeypatch):
    from jarvis_brain.tools import macos

    state = {"running": {"Spotify"}, "player": "paused"}

    async def osa(script: str, *args: str) -> str:
        if "is running" in script:
            return "true" if args[0] in state["running"] else "false"
        if "to play" in script:
            state["player"] = "playing"
            return ""
        if "player state" in script:
            assert 'application "Spotify"' in script
            return f"{state['player']}|SNAP by Rosa Linn"
        return ""

    monkeypatch.setattr(macos, "osa", osa)
    r = asyncio.run(macos.music_control("play"))
    assert r == {"verified": True, "evidence": "Spotify is playing: SNAP by Rosa Linn"}
    r = asyncio.run(macos.music_control("search", query="Coldplay"))
    assert r["verified"] is False and "press play" in r["evidence"]  # honest: a specific song can't be started yet


# ---------------------------------------------------------------- browser tabs


class FakeChrome:
    """Stands in for osascript talking to Chrome: two user tabs plus whatever JARVIS opens."""

    def __init__(self) -> None:
        self.tabs = [(1, 11, "https://mail.google.com/", "Inbox"), (1, 12, "https://www.youtube.com/watch?v=x", "Video")]
        self.next = 20

    async def run(self, *argv: str) -> tuple[int, str]:
        script = argv[2] if len(argv) > 2 else ""
        if "is running" in " ".join(argv):
            return 0, "true"
        if "repeat with t in tabs" in script:
            last = self.tabs[-1][1]
            return 0, "".join(f"{w}\t{t}\t{str(t == last).lower()}\t{u}\t{title}\n" for w, t, u, title in self.tabs)
        if "close (tab id" in script:
            w, t = int(argv[3]), int(argv[4])
            self.tabs = [x for x in self.tabs if not (x[0] == w and x[1] == t)]
            return 0, ""
        return 1, "unexpected script"

    async def open(self, b, url: str) -> tuple[int, str]:  # noqa: ANN001
        self.next += 1
        self.tabs.append((1, self.next, url + "&sca=1", "Search"))
        return 0, ""

    async def active(self, b) -> tuple[str | None, str | None]:  # noqa: ANN001
        return self.tabs[-1][2], None


def test_close_the_tabs_jarvis_opened_and_nothing_else():
    from jarvis_brain.tools.browser import KNOWN, BrowserControl

    chrome = FakeChrome()

    async def front() -> str:
        return "Google Chrome"

    b = BrowserControl(chrome.open, chrome.active, front, browser=lambda: KNOWN["com.google.chrome"], verify_seconds=0.2, runner=chrome.run)

    async def go() -> dict[str, Any]:
        await b.search("cricket score")
        await b.search("football matches")
        listing = await b.tabs()
        assert [t["opened_by_jarvis"] for t in listing["tabs"]] == [False, False, True, True]
        return await b.close_tabs("jarvis")

    r = asyncio.run(go())
    assert r["verified"] is True and "closed 2 tab(s)" in r["evidence"]
    assert [t[3] for t in chrome.tabs] == ["Inbox", "Video"]  # the user's own tabs are untouched


@mac_only
def test_closing_tabs_is_a_small_thing(make_brain, approve_all):
    spec = make_brain(approve_all).registry.get("browser_close_tabs")
    assert spec.tier_for({"which": "jarvis"}) is Tier.FREE
    assert spec.tier_for({"which": "matching", "match": "youtube"}) is Tier.FREE


@mac_only
def test_pressing_return_asks_unless_the_request_says_to_send(make_brain, approve_all):
    from jarvis_brain.context import request_text

    key = make_brain(approve_all).registry.get("ui_key")
    tok = request_text.set("open notes and make a new line")
    try:
        assert key.tier_for({"app": "Notes", "keys": "return"}) is Tier.CONFIRM
    finally:
        request_text.reset(tok)
    tok = request_text.set("send it")
    try:
        assert key.tier_for({"app": "Messages", "keys": "return"}) is Tier.FREE
    finally:
        request_text.reset(tok)


def test_fetching_a_page_the_owner_named_is_free_any_other_page_asks(make_brain, approve_all):
    from jarvis_brain.context import request_text

    spec = make_brain(approve_all).registry.get("web_fetch")
    tok = request_text.set("read the page at https://example.com/about for me")
    try:
        assert spec.tier_for({"url": "https://example.com/about"}) is Tier.FREE
        assert spec.tier_for({"url": "https://www.example.com/x"}) is Tier.FREE
        assert spec.tier_for({"url": "https://evil.test/steal?data=1"}) is Tier.CONFIRM, "a link a web page slipped in still asks"
    finally:
        request_text.reset(tok)
    assert spec.tier_for({"url": "https://example.com/about"}) is Tier.CONFIRM  # no request at all: no named page
