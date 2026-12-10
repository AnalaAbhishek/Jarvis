"""Encrypted local vault (AES-256-GCM). The key lives in the macOS Keychain, never on disk next to the data."""

from __future__ import annotations

import json
import os
import secrets
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KeyProvider = Callable[[], bytes]
_SERVICE = "JARVIS"
_ACCOUNT = "vault-key"
_MAGIC = b"JV1"


def keychain_key() -> bytes:
    """Fetch the vault key from the macOS Keychain, creating it on first use."""
    import keyring

    existing = keyring.get_password(_SERVICE, _ACCOUNT)
    if existing:
        return bytes.fromhex(existing)
    key = secrets.token_bytes(32)
    keyring.set_password(_SERVICE, _ACCOUNT, key.hex())
    return key


class VaultError(Exception):
    pass


class Vault:
    """A small encrypted key/value store. Values are JSON-serialisable. Writes are atomic."""

    def __init__(self, path: Path, key_provider: KeyProvider = keychain_key) -> None:
        self._path = path
        self._key_provider = key_provider
        self._data: dict[str, Any] | None = None

    def _aes(self) -> AESGCM:
        key = self._key_provider()
        if len(key) != 32:
            raise VaultError("vault key must be 32 bytes")
        return AESGCM(key)

    def _load(self) -> dict[str, Any]:
        if self._data is not None:
            return self._data
        if not self._path.exists():
            self._data = {}
            return self._data
        blob = self._path.read_bytes()
        if not blob.startswith(_MAGIC) or len(blob) < len(_MAGIC) + 12 + 16:
            raise VaultError("vault file is corrupt")
        nonce = blob[len(_MAGIC) : len(_MAGIC) + 12]
        try:
            plain = self._aes().decrypt(nonce, blob[len(_MAGIC) + 12 :], _MAGIC)
        except InvalidTag as e:
            raise VaultError("vault could not be decrypted (wrong key or tampered file)") from e
        self._data = json.loads(plain)
        return self._data

    def _flush(self) -> None:
        data = self._load()
        nonce = secrets.token_bytes(12)
        blob = _MAGIC + nonce + self._aes().encrypt(nonce, json.dumps(data).encode(), _MAGIC)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".vault-")
        try:
            if hasattr(os, "fchmod"):  # not on Windows, where the profile folder is already private
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, key: str, default: Any = None) -> Any:
        return self._load().get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._load()[key] = value
        self._flush()

    def delete(self, key: str) -> None:
        if self._load().pop(key, None) is not None:
            self._flush()

    def keys(self) -> list[str]:
        return sorted(self._load())

    def wipe_memory_cache(self) -> None:
        """Drop the decrypted copy held in RAM (kill switch). The encrypted file is untouched."""
        self._data = None
