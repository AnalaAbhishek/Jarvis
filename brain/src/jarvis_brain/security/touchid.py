"""Touch ID / Mac-password check via a tiny Swift helper. Fails closed: no helper, no approval."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path


def helper_path() -> Path:
    override = os.environ.get("JARVIS_AUTH_HELPER")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[4] / "bin" / "jarvis-auth"


async def verify_owner(reason: str, timeout: float = 60.0) -> bool:
    helper = helper_path()
    if not helper.exists() or not os.access(helper, os.X_OK):
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            str(helper),
            reason[:120],
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            return (await asyncio.wait_for(proc.wait(), timeout)) == 0
        except TimeoutError:
            proc.kill()
            return False
    except OSError:
        return False
