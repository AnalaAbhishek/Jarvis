"""The kill switch. The phrase is set by the user, stored only as a salted scrypt hash, and matched locally."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Awaitable, Callable

from .actionlog import ActionLog
from .egress import EgressGuard
from .vault import Vault

_KEY = "killswitch"
_MIN_WORDS = 3
_MIN_CHARS = 12


def normalize(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9\s]", " ", text.lower()).split()


def _hash(words: list[str], salt: bytes) -> bytes:
    return hashlib.scrypt(" ".join(words).encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


class KillSwitch:
    def __init__(
        self,
        vault: Vault,
        egress: EgressGuard,
        log: ActionLog,
        strong_verifier: Callable[[str], Awaitable[bool]],
    ) -> None:
        self._vault = vault
        self._egress = egress
        self._log = log
        self._verify = strong_verifier
        self._active = False
        self._callbacks: list[Callable[[], None]] = []

    @property
    def active(self) -> bool:
        return self._active

    @property
    def configured(self) -> bool:
        return self._vault.get(_KEY) is not None

    def on_trigger(self, fn: Callable[[], None]) -> None:
        self._callbacks.append(fn)

    def set_phrase(self, phrase: str) -> None:
        words = normalize(phrase)
        if len(words) < _MIN_WORDS or len(" ".join(words)) < _MIN_CHARS:
            raise ValueError(f"kill phrase needs at least {_MIN_WORDS} words and {_MIN_CHARS} characters")
        salt = secrets.token_bytes(16)
        self._vault.set(_KEY, {"salt": salt.hex(), "hash": _hash(words, salt).hex(), "words": len(words)})
        self._log.record("killswitch.configured")

    def matches(self, text: str) -> bool:
        """True if the user's phrase appears anywhere in `text`. Cheap enough to run on every transcript."""
        cfg = self._vault.get(_KEY)
        if not cfg:
            return False
        n = cfg["words"]
        salt = bytes.fromhex(cfg["salt"])
        want = bytes.fromhex(cfg["hash"])
        words = normalize(text)
        for i in range(0, len(words) - n + 1):
            if hmac.compare_digest(_hash(words[i : i + n], salt), want):
                return True
        return False

    def trigger(self, reason: str) -> None:
        """Sever the network, drop decrypted memory, run every registered stop hook. Idempotent."""
        if self._active:
            return
        self._active = True
        self._egress.sever()
        self._vault.wipe_memory_cache()
        for cb in self._callbacks:
            try:
                cb()
            except Exception as e:  # a failing hook must never stop the others
                self._log.record("killswitch.hook_failed", error=repr(e))
        self._log.record("killswitch.triggered", reason=reason)

    async def reset(self) -> bool:
        """Re-arm after a kill. Requires the owner to authenticate (Touch ID / Mac password)."""
        if not self._active:
            return True
        if not await self._verify("Re-enable FRIDAY after kill switch"):
            self._log.record("killswitch.reset_denied")
            return False
        self._egress.restore()
        self._active = False
        self._log.record("killswitch.reset")
        return True
