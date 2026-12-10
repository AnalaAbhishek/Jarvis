"""Browser tool logic with macOS replaced by stand-ins (no browser is opened by these tests)."""

from __future__ import annotations

import asyncio
import plistlib

import pytest

from jarvis_brain.tools.browser import KNOWN, BrowserControl, _same_page, check_url, default_browser, search_url


def test_default_browser_from_launch_services():
    pl = plistlib.dumps({"LSHandlers": [{"LSHandlerURLScheme": "mailto", "LSHandlerRoleAll": "com.apple.mail"},
                                        {"LSHandlerURLScheme": "https", "LSHandlerRoleAll": "com.google.Chrome"}]})
    assert default_browser(pl).name == "Google Chrome"
    assert default_browser(b"not a plist").name == "Safari"
    assert default_browser(plistlib.dumps({"LSHandlers": []})).name == "Safari"


def test_search_url_is_encoded_and_bounded():
    u = search_url("latest AI-agent frameworks & tools")
    assert u.startswith("https://www.google.com/search?q=") and "&tools" not in u and "%26" in u
    with pytest.raises(ValueError):
        search_url("   ")
    with pytest.raises(ValueError):
        search_url("x" * 301)


def test_only_web_addresses_can_be_opened():
    assert check_url("https://example.com/a") == "https://example.com/a"
    for bad in ["javascript:alert(1)", "file:///etc/passwd", "ftp://x.org", "https://", "vnc://mac.local"]:
        with pytest.raises(ValueError):
            check_url(bad)


def test_same_page_matching():
    want = search_url("ai agents")
    assert _same_page(want, "https://www.google.com/search?q=ai+agents&sca_esv=123&source=hp")
    assert not _same_page(want, "https://www.google.com/search?q=something+else")
    assert not _same_page(want, "https://evil.example/search?q=ai+agents")
    assert _same_page("https://example.com/docs", "https://www.example.com/docs/intro")


def _ctl(tab_results, open_code=0, front="Google Chrome"):
    calls = {"open": [], "tab": 0}

    async def opener(b, url):
        calls["open"].append((b.name, url))
        return open_code, "" if open_code == 0 else "LSOpenURLsWithRole() failed"

    async def tab(b):
        i = min(calls["tab"], len(tab_results) - 1)
        calls["tab"] += 1
        return tab_results[i]

    async def fr():
        return front

    return BrowserControl(opener, tab, fr, browser=lambda: KNOWN["com.google.chrome"], verify_seconds=1.0), calls


def test_search_is_verified_by_reading_the_tab_back():
    want = search_url("ai agents")
    ctl, calls = _ctl([("chrome://newtab/", None), (want + "&sca=1", None)])
    res = asyncio.run(ctl.search("ai agents"))
    assert res["verified"] is True and res["checks"]["tab_url_matches"] is True
    assert calls["open"] == [("Google Chrome", want)]
    assert "active tab is showing" in res["evidence"]


def test_missing_automation_permission_is_reported_not_hidden():
    ctl, _ = _ctl([(None, "Automation access to the browser is not allowed yet (System Settings → Privacy & Security → Automation)")], front="loginwindow")
    res = asyncio.run(ctl.search("ai agents"))
    assert res["verified"] is False and res["checks"]["tab_url_matches"] is None
    assert "could not be confirmed" in res["evidence"] and "Automation" in res["evidence"]
    assert "locked" in res["note"]


def test_wrong_page_is_not_verified():
    ctl, _ = _ctl([("https://www.google.com/search?q=other", None)])
    res = asyncio.run(ctl.search("ai agents"))
    assert res["verified"] is False and res["checks"]["tab_url_matches"] is False


def test_launch_failure_raises():
    ctl, _ = _ctl([(None, None)], open_code=1)
    with pytest.raises(RuntimeError):
        asyncio.run(ctl.search("ai agents"))


def test_app_names_resolve_to_installed_apps_only(tmp_path, monkeypatch):
    from jarvis_brain.tools import builtin

    for a in ["Google Chrome", "Safari", "Visual Studio Code", "Claude", "WhatsApp", "Notes"]:
        (tmp_path / f"{a}.app").mkdir()
    monkeypatch.setattr(builtin, "APP_DIRS", [tmp_path])
    assert builtin.resolve_app("chrome") == "Google Chrome"
    assert builtin.resolve_app("whats app") == "WhatsApp"
    assert builtin.resolve_app("Safari.app") == "Safari"
    with pytest.raises(LookupError) as e:
        builtin.resolve_app("chat gpt")  # not installed: never swap in a different app
    assert "browser_open" in str(e.value) and "chatgpt.com" in str(e.value)
    with pytest.raises(LookupError) as e:
        builtin.resolve_app("Notess")
    assert "Notes" in str(e.value)


def test_fillers_do_not_hide_commands():
    from jarvis_brain.agent import _ACTION_INTENT

    for t in ["Ok open chat gpt", "yo jarvis, close the tab", "hey, quit safari", "Jarvis open chrome"]:
        assert _ACTION_INTENT.search(t), t
    assert not _ACTION_INTENT.search("ok what is the capital of France")
