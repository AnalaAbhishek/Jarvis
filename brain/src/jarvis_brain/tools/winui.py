"""Windows stand-in for tools/ui.py's UI class, as far as WhatsApp needs it: bring an app to the front, read the focused box,
press a named button, read the window's text, press Enter.

It uses Windows UI Automation (the accessibility API screen readers use) through PowerShell, which ships with every Windows
10 and 11. The one rule that matters most is kept here as well: a key is pressed only when the app's own window is in front,
so Enter can never land in some other app.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from .ui import _TEXT_ROLES, _same
from .win import ps

#: App keys used by the Mac code, mapped to the Windows process name.
_PROCESS = {"net.whatsapp.WhatsApp": "WhatsApp"}

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @'
using System; using System.Runtime.InteropServices;
public static class FW {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
  public static uint FrontPid() { uint p; GetWindowThreadProcessId(GetForegroundWindow(), out p); return p; }
}
'@
$A = [System.Windows.Automation.AutomationElement]
$T = [System.Windows.Automation.TreeScope]
function Done($o) { $o | ConvertTo-Json -Compress -Depth 5; exit 0 }
$procs = @(Get-Process -Name $env:J_APP -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 })
if ($procs.Count -eq 0) { Done @{ ok = $false; error = "$($env:J_APP) is not running" } }
$p = $procs[0]
$h = $p.MainWindowHandle
$win = $A::FromHandle($h)
$pids = @(Get-Process -Name $env:J_APP | ForEach-Object { [uint32]$_.Id })
function Front { $pids -contains [FW]::FrontPid() }
switch ($env:J_CMD) {
  'activate' {
    if ([FW]::IsIconic($h)) { [FW]::ShowWindow($h, 9) | Out-Null }
    (New-Object -ComObject WScript.Shell).AppActivate($p.Id) | Out-Null
    [FW]::SetForegroundWindow($h) | Out-Null
    Start-Sleep -Milliseconds 300
    if (Front) { Done @{ ok = $true } } else { Done @{ ok = $false; error = "could not bring $($env:J_APP) to the front" } }
  }
  'focused' {
    $f = $A::FocusedElement
    if (-not $f -or -not ($pids -contains [uint32]$f.Current.ProcessId)) { Done @{ ok = $true; focusedRole = ''; focusedValue = $null } }
    $ct = $f.Current.ControlType.ProgrammaticName
    $role = if ($ct -match 'Edit|Document') { 'TextArea' } else { $ct }
    $val = $null
    try { $val = $f.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch {
      try { $val = $f.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(4000) } catch {} }
    if ($val -eq '') { $val = $null }
    Done @{ ok = $true; focusedRole = $role; focusedValue = $val }
  }
  'press' {
    $before = $win.Current.Name
    $cond = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)
    $hit = $null
    foreach ($b in $win.FindAll($T::Descendants, $cond)) { if ($b.Current.Name -like "*$($env:J_ARG)*") { $hit = $b; break } }
    if (-not $hit) { Done @{ ok = $false; error = "no button named like '$($env:J_ARG)' in $($env:J_APP)" } }
    $name = $hit.Current.Name
    $hit.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    Start-Sleep -Milliseconds 800
    $after = ''
    try { $after = $A::FromHandle((Get-Process -Id $p.Id).MainWindowHandle).Current.Name } catch {}
    Done @{ ok = $true; pressed = $name; windowBefore = $before; windowAfter = $after }
  }
  'tree' {
    $names = New-Object System.Collections.Generic.List[string]
    $all = $win.FindAll($T::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    $n = 0
    foreach ($e in $all) { if ($n -ge 400) { break }; $t = $e.Current.Name; if ($t) { $names.Add($t); $n++ } }
    Done @{ ok = $true; window = $win.Current.Name; texts = $names; elements = @() }
  }
  'key' {
    if ($env:J_ARG -ne 'return') { Done @{ ok = $false; error = 'only the Enter key is supported on Windows' } }
    if (-not (Front)) { Done @{ ok = $false; error = "$($env:J_APP) is not in front, so the key was NOT pressed" } }
    [FW]::keybd_event(0x0D, 0, 0, [UIntPtr]::Zero); [FW]::keybd_event(0x0D, 0, 2, [UIntPtr]::Zero)
    Done @{ ok = $true }
  }
  default { Done @{ ok = $false; error = "unknown command $($env:J_CMD)" } }
}
"""


class WinUI:
    """Same calls as tools.ui.UI that WhatsApp uses; menus do not exist on Windows and are refused."""

    async def _run(self, cmd: str, app: str, arg: str = "") -> dict[str, Any]:
        code, out = await ps(_SCRIPT, timeout=25.0, cmd=cmd, app=_PROCESS.get(app, app), arg=arg)
        try:
            return json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "error": (out.strip() or f"UI Automation failed ({code})")[:200]}

    async def _call(self, cmd: str, app: str, *args: str) -> dict[str, Any]:
        if cmd == "menu":
            raise RuntimeError("Windows apps have no menu bar to use")
        r = await self._run(cmd, app, args[0] if args else "")
        if not r.get("ok"):
            raise RuntimeError(str(r.get("error", "failed")))
        return r

    async def ensure_front(self, app: str) -> None:
        for _ in range(12):
            r = await self._run("activate", app)
            if r.get("ok"):
                return
            await asyncio.sleep(0.5)
        raise RuntimeError(f"{_PROCESS.get(app, app)} did not come to the front, so nothing was typed")

    async def box_cleared(self, app: str, text: str, seconds: float = 3.0) -> bool | None:
        deadline = asyncio.get_running_loop().time() + seconds
        state: bool | None = None
        while True:
            r = await self._call("focused", app)
            if r.get("focusedRole") in _TEXT_ROLES:
                v = r.get("focusedValue")
                if v is None or _same(text) not in _same(str(v)):
                    return True
                state = False
            if asyncio.get_running_loop().time() > deadline:
                return state
            await asyncio.sleep(0.4)
