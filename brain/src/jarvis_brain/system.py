"""Real measurements of this Mac for the command centre, read from macOS's own tools. Nothing here is estimated or invented:
a metric that cannot be read is `None` with the reason in `errors` / `unavailable`, and the screen says so.

GPU load and temperatures need elevated rights on macOS (powermetrics needs sudo), so they are reported as unavailable, not guessed.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from typing import Any

Runner = Callable[[list[str], float], Awaitable[str]]

UNAVAILABLE = {
    "gpu": "macOS only reports GPU load to privileged tools (powermetrics needs sudo); FRIDAY does not run those",
    "temperature": "macOS does not expose temperature sensors without privileged tools",
}


async def run_cmd(argv: list[str], timeout: float = 8.0) -> str:
    p = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        raise RuntimeError(f"{argv[0]} timed out") from None
    return out.decode(errors="replace")


# ---------------------------------------------------------------------- parsers (pure functions, unit-tested with real output)


def parse_top_cpu(text: str) -> dict[str, float]:
    """The LAST 'CPU usage' line (the first sample of `top -l 2` is an average since boot, the second is the live reading)."""
    m = re.findall(r"CPU usage:\s*([\d.]+)% user,\s*([\d.]+)% sys,\s*([\d.]+)% idle", text)
    if not m:
        raise ValueError("no CPU usage line")
    user, sys_, idle = (float(x) for x in m[-1])
    return {"pct": round(max(0.0, min(100.0, 100.0 - idle)), 1), "user": user, "sys": sys_, "idle": idle}


def parse_vm_stat(text: str, memsize: int) -> dict[str, Any]:
    """Memory in use the way Activity Monitor counts it: active + wired + compressed pages (approximate)."""
    ps = re.search(r"page size of (\d+) bytes", text)
    page = int(ps[1]) if ps else 16384

    def pages(label: str) -> int:
        m = re.search(rf"{label}:\s+(\d+)\.", text)
        return int(m[1]) if m else 0

    used = (pages("Pages active") + pages("Pages wired down") + pages("Pages occupied by compressor")) * page
    used = min(used, memsize)
    return {"used": used, "total": memsize, "pct": round(100.0 * used / memsize, 1) if memsize else 0.0, "approx": True}


def parse_swap(text: str) -> dict[str, Any]:
    m = re.search(r"total = ([\d.]+)([MG]).*?used = ([\d.]+)([MG])", text)
    if not m:
        raise ValueError("no swap usage line")

    def mb(v: str, u: str) -> float:
        return float(v) * (1024 if u == "G" else 1)

    total, used = mb(m[1], m[2]), mb(m[3], m[4])
    return {"used_mb": round(used, 1), "total_mb": round(total, 1), "pct": round(100.0 * used / total, 1) if total else 0.0}


def parse_default_iface(text: str) -> str:
    m = re.search(r"interface:\s*(\S+)", text)
    if not m:
        raise ValueError("no default route")
    return m[1]


def parse_netstat(text: str, iface: str) -> tuple[int, int]:
    """(bytes in, bytes out) for the interface's link row. Counted from the right, so a missing address column does not matter."""
    for ln in text.splitlines():
        f = ln.split()
        if f and f[0] == iface and len(f) > 3 and f[2].startswith("<Link#"):
            tail = f[-7:]  # Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll
            return int(tail[2]), int(tail[5])
    raise ValueError(f"no counters for {iface}")


def parse_pmset(text: str) -> dict[str, Any] | None:
    m = re.search(r"(\d+)%;\s*([a-zA-Z ]+?);\s*(?:(\d+:\d+) remaining|\(no estimate\)|[^;\n]*)", text)
    if not m:
        return None  # a desktop Mac: no battery
    state = m[2].strip().lower()
    return {"pct": int(m[1]), "state": state, "remaining": m[3], "on_ac": "AC Power" in text}


def parse_boot_seconds(text: str) -> int:
    m = re.search(r"sec = (\d+)", text)
    if not m:
        raise ValueError("no boot time")
    return int(m[1])


def parse_ps(text: str, top: int = 8) -> dict[str, Any]:
    rows = []
    for ln in text.splitlines():
        f = ln.split(None, 3)
        if len(f) == 4 and f[0].isdigit():
            try:
                rows.append({"pid": int(f[0]), "cpu": float(f[1]), "mem": float(f[2]), "name": os.path.basename(f[3])[:40]})
            except ValueError:
                continue
    return {"count": len(rows), "top": rows[:top]}


# ---------------------------------------------------------------------- the probe


class SystemProbe:
    def __init__(self, run: Runner = run_cmd, *, clock: Callable[[], float] = time.monotonic, now: Callable[[], float] = time.time, ttl: float = 2.5) -> None:
        self._run, self._clock, self._now, self._ttl = run, clock, now, ttl
        self._cache: dict[str, Any] | None = None
        self._at = -1e9
        self._lock = asyncio.Lock()
        self._net: tuple[float, int, int] | None = None  # (time, bytes in, bytes out) of the previous sample

    async def snapshot(self) -> dict[str, Any]:
        async with self._lock:
            if self._cache is not None and self._clock() - self._at < self._ttl:
                return self._cache
            errors: dict[str, str] = {}

            async def guard(name: str, coro: Awaitable[Any]) -> Any:
                try:
                    return await coro
                except Exception as e:  # one unreadable metric must never hide the others
                    errors[name] = str(e)[:120]
                    return None

            cpu, mem, swap, net, battery, boot, procs = await asyncio.gather(
                guard("cpu", self._cpu()), guard("mem", self._mem()), guard("swap", self._swap()), guard("net", self._network()),
                guard("battery", self._battery()), guard("uptime", self._boot()), guard("processes", self._procs()),
            )
            disk = None
            try:
                du = shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\" if os.name == "nt" else "/System/Volumes/Data" if os.path.isdir("/System/Volumes/Data") else "/")
                disk = {"used": du.used, "total": du.total, "free": du.free, "pct": round(100.0 * du.used / du.total, 1)}
            except OSError as e:
                errors["disk"] = str(e)[:120]
            try:
                load = [round(x, 2) for x in os.getloadavg()]
            except (OSError, AttributeError):  # Windows has no load average
                load = None
            self._cache = {
                "ts": self._now(), "cpu": cpu, "mem": mem, "swap": swap, "disk": disk, "net": net, "battery": battery, "load": load,
                "cores": os.cpu_count(), "uptime_s": (int(self._now()) - boot) if boot else None, "processes": procs,
                "gpu": None, "temperature": None, "unavailable": dict(UNAVAILABLE), "errors": errors,
            }
            self._at = self._clock()
            return self._cache

    async def _cpu(self) -> dict[str, float]:
        out = await self._run(["top", "-l", "2", "-n", "0", "-s", "1"], 10.0)
        return parse_top_cpu(out)

    async def _mem(self) -> dict[str, Any]:
        size = int((await self._run(["sysctl", "-n", "hw.memsize"], 5.0)).strip())
        return parse_vm_stat(await self._run(["vm_stat"], 5.0), size)

    async def _swap(self) -> dict[str, Any]:
        return parse_swap(await self._run(["sysctl", "vm.swapusage"], 5.0))

    async def _network(self) -> dict[str, Any]:
        iface = parse_default_iface(await self._run(["route", "-n", "get", "default"], 5.0))
        rx, tx = parse_netstat(await self._run(["netstat", "-ib"], 5.0), iface)
        now = self._clock()
        prev, self._net = self._net, (now, rx, tx)
        if prev is None or now - prev[0] <= 0:
            return {"iface": iface, "down_bps": None, "up_bps": None}  # a rate needs two samples
        dt = now - prev[0]
        return {"iface": iface, "down_bps": max(0, int((rx - prev[1]) / dt)), "up_bps": max(0, int((tx - prev[2]) / dt))}

    async def _battery(self) -> dict[str, Any] | None:
        return parse_pmset(await self._run(["pmset", "-g", "batt"], 5.0))

    async def _boot(self) -> int:
        return parse_boot_seconds(await self._run(["sysctl", "-n", "kern.boottime"], 5.0))

    async def _procs(self) -> dict[str, Any]:
        return parse_ps(await self._run(["ps", "-Ao", "pid=,pcpu=,pmem=,comm=", "-r"], 5.0))


class WinProbe(SystemProbe):
    """The same snapshot on Windows, read straight from the Windows API (no command-line tools)."""

    async def _cpu(self) -> dict[str, float]:
        import ctypes

        def times() -> tuple[int, int, int]:
            i, k, u = (ctypes.c_ulonglong() for _ in range(3))
            ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))  # type: ignore[attr-defined]
            return i.value, k.value, u.value

        i1, k1, u1 = times()
        await asyncio.sleep(0.5)
        i2, k2, u2 = times()
        total = (k2 - k1) + (u2 - u1)  # kernel time includes idle
        if total <= 0:
            return {"pct": 0.0, "user": 0.0, "sys": 0.0, "idle": 100.0}
        idle = 100.0 * (i2 - i1) / total
        user = 100.0 * (u2 - u1) / total
        return {"pct": round(max(0.0, 100.0 - idle), 1), "user": round(user, 1), "sys": round(max(0.0, 100.0 - idle - user), 1), "idle": round(idle, 1)}

    async def _mem(self) -> dict[str, Any]:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                        ("tpage", ctypes.c_ulonglong), ("apage", ctypes.c_ulonglong), ("tvirt", ctypes.c_ulonglong), ("avirt", ctypes.c_ulonglong), ("x", ctypes.c_ulonglong)]

        m = MS()
        m.len = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))  # type: ignore[attr-defined]
        used = m.total - m.avail
        return {"used": used, "total": m.total, "pct": round(100.0 * used / m.total, 1) if m.total else 0.0, "approx": False}

    async def _swap(self) -> dict[str, Any]:
        raise RuntimeError("not read on Windows")

    async def _network(self) -> dict[str, Any]:
        raise RuntimeError("not read on Windows")

    async def _battery(self) -> dict[str, Any] | None:
        from .tools.win import battery

        b = battery()
        if not b or b.get("no_battery"):
            return None
        on_ac = b["source"] == "AC power"
        state = "charging" if b["charging"] else ("charged" if on_ac else "discharging")
        left = None if b["minutes_left"] is None else f"{b['minutes_left'] // 60}:{b['minutes_left'] % 60:02d}"
        return {"pct": b["percent"], "state": state, "remaining": left, "on_ac": on_ac}

    async def _boot(self) -> int:
        import ctypes

        ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong  # type: ignore[attr-defined]
        return int(self._now() - ctypes.windll.kernel32.GetTickCount64() / 1000)  # type: ignore[attr-defined]

    async def _procs(self) -> dict[str, Any]:
        raise RuntimeError("not read on Windows")
