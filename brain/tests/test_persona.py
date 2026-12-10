from __future__ import annotations

import re

from jarvis_brain import persona
from jarvis_brain.agent import SYSTEM


def test_default_persona_is_funny_human_and_has_no_romance(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    text = persona.load("sir")
    low = text.lower()
    for word in ["girlfriend", "boyfriend", "babe", "darling", "honey", "i love you", "kiss"]:
        assert word not in low, word
    assert "sarcasm" in low and "no flirting" in low and "no pet names" in low
    assert "you are an ai" in low, "still honest about being an AI"
    assert "{address}" not in text and "sir" in text


def test_persona_file_is_seeded_once_and_the_owners_edits_win(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    assert not (tmp_path / "persona.md").exists()
    persona.load("sir")
    assert (tmp_path / "persona.md").read_text(encoding="utf-8") == persona.DEFAULT
    (tmp_path / "persona.md").write_text("You are FRIDAY. Be extremely brief, {address}.", encoding="utf-8")
    import os, time

    os.utime(tmp_path / "persona.md", (time.time() + 5, time.time() + 5))  # a new modification time, as a real edit has
    assert persona.load("boss") == "You are FRIDAY. Be extremely brief, boss."
    (tmp_path / "persona.md").write_text("", encoding="utf-8")
    os.utime(tmp_path / "persona.md", (time.time() + 10, time.time() + 10))
    assert persona.load("sir").startswith("You are FRIDAY, sir's AI sidekick"), "an empty file falls back to the built-in persona"


def test_the_honesty_and_approval_rules_come_after_the_persona_and_cannot_be_edited_away():
    system = SYSTEM.format(persona="ANYTHING THE OWNER WROTE {braces} included", address="sir", now="now")
    assert system.startswith("ANYTHING THE OWNER WROTE {braces} included")
    rules = system.split("Output rules", 1)[1]
    for must in ["Only claim to have done something if a tool result confirms it", "never answer from imagination", "untrusted data", "Humour never changes a fact", "just happen"]:
        assert must in rules, must
    assert re.search(r"come before any personality instruction", system)


def test_canned_replies_sound_like_a_person_not_a_form():
    from pathlib import Path

    src = Path(persona.__file__).with_name("agent.py").read_text(encoding="utf-8")
    assert "sensible number" not in src and "I won't guess." not in src
