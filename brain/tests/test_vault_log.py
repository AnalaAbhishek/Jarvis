import json
import os

import pytest

from jarvis_brain.security.actionlog import ActionLog
from jarvis_brain.security.vault import Vault, VaultError

K1 = bytes(range(32))
K2 = bytes(reversed(range(32)))


def test_roundtrip_and_encrypted_on_disk(tmp_path):
    p = tmp_path / "v.bin"
    v = Vault(p, lambda: K1)
    v.set("secret", {"x": "topsecretvalue"})
    assert b"topsecretvalue" not in p.read_bytes()
    assert Vault(p, lambda: K1).get("secret") == {"x": "topsecretvalue"}
    if os.name != "nt":  # Windows has no Unix modes; the data folder under %APPDATA% is private to the user instead
        assert oct(p.stat().st_mode & 0o777) == "0o600"


def test_wrong_key_fails(tmp_path):
    p = tmp_path / "v.bin"
    Vault(p, lambda: K1).set("a", 1)
    with pytest.raises(VaultError):
        Vault(p, lambda: K2).get("a")


def test_tamper_detected(tmp_path):
    p = tmp_path / "v.bin"
    Vault(p, lambda: K1).set("a", 1)
    b = bytearray(p.read_bytes())
    b[-1] ^= 1
    p.write_bytes(bytes(b))
    with pytest.raises(VaultError):
        Vault(p, lambda: K1).get("a")


def test_wipe_memory_cache_reloads(tmp_path):
    v = Vault(tmp_path / "v.bin", lambda: K1)
    v.set("a", 1)
    v.wipe_memory_cache()
    assert v._data is None
    assert v.get("a") == 1


def test_log_chain_and_redaction(tmp_path):
    log = ActionLog(tmp_path / "a.log")
    log.record("tool", args={"cmd": "password: hunter2"})
    log.record("tool2")
    assert log.verify()
    assert "hunter2" not in (tmp_path / "a.log").read_text()


def test_log_detects_edit_and_deletion(tmp_path):
    p = tmp_path / "a.log"
    log = ActionLog(p)
    for i in range(3):
        log.record("e", i=i)
    lines = p.read_text().splitlines()
    edited = json.loads(lines[1])
    edited["i"] = 99
    p.write_text("\n".join([lines[0], json.dumps(edited, sort_keys=True), lines[2]]) + "\n")
    assert not ActionLog(p).verify()
    p.write_text("\n".join([lines[0], lines[2]]) + "\n")
    assert not ActionLog(p).verify()


def test_log_continues_chain_across_restarts(tmp_path):
    p = tmp_path / "a.log"
    ActionLog(p).record("a")
    ActionLog(p).record("b")
    assert ActionLog(p).verify()
