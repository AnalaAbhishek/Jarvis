"""Phone pairing and device authentication.

Pairing: the owner asks the laptop for a one-time code (valid 5 minutes, 5 wrong guesses kill it). The phone trades the
code for a device id + device secret, shown to the phone once and stored here only as a SHA-256 hash in the vault.
Every API call then uses a short-lived access token (10 minutes, HMAC-signed) that the phone gets with its secret.
Revoking a device or suspending remote control takes effect on the very next request: tokens are re-checked each time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from ..security.actionlog import ActionLog
from ..security.vault import Vault

CODE_TTL = 300.0
CODE_ATTEMPTS = 5
TOKEN_TTL = 600.0
MAX_DEVICES = 8
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _h(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass
class Device:
    id: str
    name: str
    created: float
    last_seen: float

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "created": self.created, "last_seen": self.last_seen}


class PairingError(Exception):
    pass


class Devices:
    def __init__(self, vault: Vault, log: ActionLog, clock: Any = time.time) -> None:
        self._vault = vault
        self._log = log
        self._now = clock
        self._code: tuple[str, float] | None = None  # (hash of code, expiry): in RAM only, never persisted
        self._attempts = 0

    # ------------------------------------------------------------------ storage

    def _all(self) -> dict[str, dict[str, Any]]:
        return dict(self._vault.get("remote_devices", {}))

    def _save(self, devs: dict[str, dict[str, Any]]) -> None:
        self._vault.set("remote_devices", devs)

    def _key(self) -> bytes:
        k = self._vault.get("remote_signing_key")
        if not k:
            k = secrets.token_hex(32)
            self._vault.set("remote_signing_key", k)
        return bytes.fromhex(k)

    def list(self) -> list[Device]:
        return [Device(i, d["name"], d["created"], d.get("last_seen", 0.0)) for i, d in self._all().items()]

    @property
    def suspended(self) -> bool:
        return bool(self._vault.get("remote_suspended", False))

    def suspend(self, reason: str) -> None:
        self._vault.set("remote_suspended", True)
        self._log.record("remote.suspended", reason=reason)

    def resume(self) -> None:
        """Only reachable from the laptop (local API / CLI), never from a phone."""
        self._vault.set("remote_suspended", False)
        self._log.record("remote.resumed")

    # ------------------------------------------------------------------ pairing

    def new_code(self) -> tuple[str, float]:
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(8))
        expires = self._now() + CODE_TTL
        self._code = (_h(raw), expires)
        self._attempts = 0
        self._log.record("remote.pair_code_issued")
        return f"{raw[:4]}-{raw[4:]}", expires

    def pair(self, code: str, name: str) -> tuple[Device, str]:
        if self._code is None:
            raise PairingError("no pairing code is active; create one on the laptop")
        want, expires = self._code
        if self._now() > expires:
            self._code = None
            raise PairingError("the pairing code expired; create a new one on the laptop")
        given = code.strip().upper().replace("-", "").replace(" ", "")
        if not hmac.compare_digest(_h(given), want):
            self._attempts += 1
            self._log.record("remote.pair_failed", attempts=self._attempts)
            if self._attempts >= CODE_ATTEMPTS:
                self._code = None
                raise PairingError("too many wrong codes; that code is now dead. Create a new one on the laptop")
            raise PairingError("wrong pairing code")
        devs = self._all()
        if len(devs) >= MAX_DEVICES:
            raise PairingError(f"already {MAX_DEVICES} paired devices; revoke one first")
        self._code = None  # single use
        did = "dev_" + secrets.token_hex(6)
        secret = secrets.token_urlsafe(32)
        clean = " ".join(name.split())[:40] or "Phone"
        now = self._now()
        devs[did] = {"name": clean, "secret_hash": _h(secret), "created": now, "last_seen": now}
        self._save(devs)
        self._log.record("remote.paired", device=did, name=clean)
        return Device(did, clean, now, now), secret

    def revoke(self, device_id: str) -> bool:
        devs = self._all()
        if devs.pop(device_id, None) is None:
            return False
        self._save(devs)
        self._log.record("remote.revoked", device=device_id)
        return True

    # ------------------------------------------------------------------ tokens

    def issue_token(self, device_id: str, secret: str) -> tuple[str, float]:
        d = self._all().get(device_id)
        if d is None or not hmac.compare_digest(_h(secret), d["secret_hash"]):
            self._log.record("remote.token_refused", device=device_id[:16])
            raise PermissionError("unknown device or wrong secret")
        exp = self._now() + TOKEN_TTL
        body = _b64(json.dumps({"d": device_id, "exp": exp, "n": secrets.token_hex(4)}).encode())
        sig = _b64(hmac.new(self._key(), body.encode(), hashlib.sha256).digest())
        return f"{body}.{sig}", exp

    def verify(self, token: str | None) -> Device | None:
        """The device behind a valid, unexpired token whose device is still paired; else None."""
        if not token or token.count(".") != 1:
            return None
        body, sig = token.split(".")
        good = _b64(hmac.new(self._key(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        try:
            claims = json.loads(_unb64(body))
        except Exception:
            return None
        if float(claims.get("exp", 0)) < self._now():
            return None
        devs = self._all()
        d = devs.get(str(claims.get("d")))
        if d is None:
            return None  # revoked
        now = self._now()
        if now - d.get("last_seen", 0) > 60:  # throttle vault writes
            d["last_seen"] = now
            self._save(devs)
        return Device(str(claims["d"]), d["name"], d["created"], d["last_seen"])
