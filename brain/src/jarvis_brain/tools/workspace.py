"""Read-only data for the UI's contextual workspaces: file browsing and project status."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from .builtin import HOME, ROOTS, _allowed


async def _git(path: Path, *args: str) -> str:
    proc = await asyncio.create_subprocess_exec("/usr/bin/git", "-C", str(path), *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    return out.decode(errors="replace").strip()


def browse(path: str) -> dict[str, Any]:
    p = _allowed(path)
    if not p.is_dir():
        raise NotADirectoryError(str(p))
    entries = []
    for i in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        if i.name.startswith("."):
            continue
        entries.append({"name": i.name, "path": str(i), "dir": i.is_dir(), "bytes": None if i.is_dir() else i.stat().st_size})
    parent = str(p.parent) if p.parent != HOME and any(p.parent == r or p.parent.is_relative_to(r) for r in ROOTS) else None
    return {"type": "workspace", "kind": "files", "title": str(p).replace(str(HOME), "~"), "parent": parent, "items": entries[:200]}


async def project(path: str) -> dict[str, Any]:
    p = _allowed(path)
    if not p.is_dir():
        raise NotADirectoryError(str(p))
    branch = await _git(p, "rev-parse", "--abbrev-ref", "HEAD")
    is_git = bool(branch)
    status = await _git(p, "status", "--porcelain") if is_git else ""
    log = await _git(p, "log", "--oneline", "-6") if is_git else ""
    top = [i.name + ("/" if i.is_dir() else "") for i in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())) if not i.name.startswith(".")][:40]
    return {
        "type": "workspace",
        "kind": "coding",
        "title": str(p).replace(str(HOME), "~"),
        "git": {"repo": is_git, "branch": branch if is_git else None, "changed": len([ln for ln in status.splitlines() if ln.strip()]), "commits": log.splitlines()},
        "items": top,
    }
