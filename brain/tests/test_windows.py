"""Windows support. The parsing tests run everywhere; the rest only run on Windows (GitHub's Windows machines)."""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

from jarvis_brain.tools import win
from jarvis_brain.tools.files import _walk_search
from jarvis_brain.tools.messaging import parse_vcards

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

VCF = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Tanu Oakwood\r\nTEL;TYPE=CELL:+91 98765 43210\r\nTEL;TYPE=HOME,VOICE:022 1234 5678\r\nEND:VCARD\r\n"
    "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Very Long Name That\r\n  Wraps\r\nitem1.TEL:9000011111\r\nEND:VCARD\r\n"
    "BEGIN:VCARD\r\nVERSION:3.0\r\nTEL:+1 555 0100\r\nEND:VCARD\r\n"  # no name: skipped
)


def test_vcards_give_name_label_and_number():
    rows = parse_vcards(VCF)
    assert ("Tanu Oakwood", "cell", "+91 98765 43210") in rows
    assert ("Tanu Oakwood", "home", "022 1234 5678") in rows
    assert ("Very Long Name That Wraps", "phone", "9000011111") in rows
    assert all(r[0] for r in rows) and len(rows) == 3


def test_walk_search_finds_names_and_skips_junk(tmp_path):
    (tmp_path / "Notes").mkdir()
    (tmp_path / "Notes" / "Exam plan.txt").write_text("x")
    (tmp_path / "node_modules" / "plan").mkdir(parents=True)
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "plan.txt").write_text("x")
    r = _walk_search("plan", [tmp_path])
    assert r["count"] == 1 and r["matches"][0].endswith("Exam plan.txt")


def test_app_names_match_start_menu_entries(monkeypatch):
    apps = [{"Name": "Google Chrome", "AppID": "Chrome"}, {"Name": "Notepad", "AppID": "np"}, {"Name": "Spotify", "AppID": "sp"},
            {"Name": "Microsoft Edge", "AppID": "edge"}]

    async def fake() -> list[dict[str, str]]:
        return apps

    monkeypatch.setattr(win, "start_apps", fake)
    assert asyncio.run(win.resolve_app("chrome"))["Name"] == "Google Chrome"
    assert asyncio.run(win.resolve_app("edge"))["Name"] == "Microsoft Edge"
    assert asyncio.run(win.resolve_app("spotify"))["AppID"] == "sp"
    with pytest.raises(LookupError):
        asyncio.run(win.resolve_app("photoshop"))
    with pytest.raises(ValueError):
        asyncio.run(win.resolve_app("notepad; calc"))


def test_window_matching_uses_process_details():
    p = {"id": 1, "name": "chrome", "desc": "Google Chrome", "product": "Google Chrome", "title": "New Tab"}
    assert win._matches(p, "Google Chrome") and win._matches(p, "chrome")
    assert not win._matches(p, "Notepad")


def test_browser_open_refuses_non_web_addresses():
    for bad in ("file:///C:/Windows", "javascript:alert(1)", "notaurl"):
        with pytest.raises(ValueError):
            asyncio.run(win.browser_open(bad))


def test_quitting_friday_or_explorer_is_refused():
    for name in ("FRIDAY", "explorer"):
        with pytest.raises(PermissionError):
            asyncio.run(win.app_quit(name))


# ------------------------------------------------------------------ real Windows only


@on_windows
def test_data_folder_is_in_appdata(monkeypatch, tmp_path):
    from jarvis_brain.paths import data_dir

    monkeypatch.delenv("JARVIS_DATA_DIR", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert data_dir() == tmp_path / "JARVIS" and data_dir().is_dir()


@on_windows
def test_powershell_runs_with_inputs_as_data():
    code, out = asyncio.run(win.ps("Write-Output $env:J_THING", thing="a; Remove-Item x"))
    assert code == 0 and out.strip() == "a; Remove-Item x"


@on_windows
def test_battery_and_start_menu_are_readable():
    b = win.battery()
    assert b is not None and ("no_battery" in b or 0 <= b["percent"] <= 100)
    assert isinstance(asyncio.run(win.system_battery()), str)
    apps = asyncio.run(win.start_apps())
    assert any(a["Name"] for a in apps)


@on_windows
def test_system_snapshot_on_windows():
    from jarvis_brain.system import WinProbe

    snap = asyncio.run(WinProbe().snapshot())
    assert snap["mem"]["total"] > 0 and 0 <= snap["cpu"]["pct"] <= 100 and snap["disk"]["total"] > 0


@on_windows
def test_recycle_bin_moves_a_file(tmp_path):
    f = tmp_path / "bin-me.txt"
    f.write_text("x")
    win.recycle(f)
    assert not f.exists()


@on_windows
def test_brain_registers_windows_tools(make_brain, approve_all):
    b = make_brain(approve_all)
    names = set(b.registry.names()) if hasattr(b.registry, "names") else {t.name for t in b.registry.all()}
    assert {"app_open", "app_quit", "system_volume", "system_battery", "music_control", "files_trash", "whatsapp_send", "browser_open"} <= names
    assert "shell_run" not in names and "ui_click" not in names and "calendar_today" not in names
    assert os.name == "nt"
