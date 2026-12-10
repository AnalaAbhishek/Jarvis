"""Owner check: Touch ID / Mac password via a tiny Swift helper, or Windows Hello on Windows. Fails closed: no helper, no approval."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path


def helper_path() -> Path:
    override = os.environ.get("JARVIS_AUTH_HELPER")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[4] / "bin" / "jarvis-auth"


_HELLO = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Security.Credentials.UI.UserConsentVerifier, Windows.Security.Credentials.UI, ContentType = WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }
$r = Await ([Windows.Security.Credentials.UI.UserConsentVerifier]::RequestVerificationAsync($env:J_REASON)) ([Windows.Security.Credentials.UI.UserConsentVerificationResult])
if ($r -eq 'Verified') { exit 0 } else { [Console]::Error.WriteLine($r); exit 1 }
"""


async def _verify_windows(reason: str, timeout: float) -> bool:
    """Windows Hello (PIN, fingerprint or face). Fails closed when Hello is not set up or the check is cancelled."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _HELLO,
            env={**os.environ, "J_REASON": reason[:120]}, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            return (await asyncio.wait_for(proc.wait(), timeout)) == 0
        except TimeoutError:
            proc.kill()
            return False
    except OSError:
        return False


async def verify_owner(reason: str, timeout: float = 60.0) -> bool:
    if os.name == "nt":
        return await _verify_windows(reason, timeout)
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
