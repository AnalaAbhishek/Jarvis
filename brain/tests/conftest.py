from __future__ import annotations

import sys

import pytest

from jarvis_brain.brain import Brain

KEY = bytes(range(32))


@pytest.fixture
def stand_in_tools_cover_everything(monkeypatch):
    """The completeness check only knows real tool names; let the `t_*` stand-ins count for any request."""
    from jarvis_brain.remote.coverage import VERB_TOOLS

    fakes = ("t_verified", "t_unverified", "t_confirm", "t_strong", "t_boom")
    for verb, tools in list(VERB_TOOLS.items()):
        monkeypatch.setitem(VERB_TOOLS, verb, tools + fakes)


@pytest.fixture(autouse=True)
def same_region_and_contacts_everywhere(monkeypatch):
    """Tests are written for an Indian number plan and the Mac Contacts path (with AppleScript stubbed): pin both, so the
    machine's own region (a US build server, say) or Windows' vCard source cannot change what a test means."""
    monkeypatch.setenv("JARVIS_COUNTRY_CODE", "91")
    monkeypatch.setattr("jarvis_brain.tools.messaging.CONTACTS_SOURCE", "macos")


mac_only = pytest.mark.skipif(sys.platform == "win32", reason="tests a Mac-only tool")


@pytest.fixture(autouse=True)
def no_real_telegram(monkeypatch):
    """This Mac has a real bot token in the Keychain: tests must never reach the real Telegram."""
    monkeypatch.setattr("jarvis_brain.remote.notify._keychain_token", lambda: None)


@pytest.fixture
def approve_all():
    calls: list[str] = []

    async def v(reason: str) -> bool:
        calls.append(reason)
        return True

    v.calls = calls  # type: ignore[attr-defined]
    return v


@pytest.fixture
def deny_all():
    async def v(reason: str) -> bool:
        return False

    return v


@pytest.fixture
def make_brain(tmp_path):
    def _make(verifier, timeout: float = 2.0) -> Brain:
        return Brain(tmp_path, key_provider=lambda: KEY, verifier=verifier, confirm_timeout=timeout)

    return _make
