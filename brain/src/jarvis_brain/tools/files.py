"""File work beyond reading: find, create/edit (with a backup first), make folders, move/rename, move to the Trash.

Same boundary as the read tools: only under Documents, Desktop, Downloads and Developer, never hidden files.
Nothing is ever deleted permanently: "delete" means "move to the Trash". Every write is checked by reading the result back.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import time
from pathlib import Path
from typing import Any

from ..paths import data_dir
from ..security.tiers import Registry, Tier, ToolSpec
from .builtin import HOME, ROOTS, _allowed

MAX_WRITE = 1_000_000
MAX_HITS = 30
_SKIP = ("node_modules", "/.git/", "/Library/", "__pycache__", "/.venv/", "/dist/", "/out/")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _short(p: Path) -> str:
    return str(p).replace(str(HOME), "~", 1)


async def files_search(query: str, folder: str = "") -> dict[str, Any]:
    """Find files and folders by name with Spotlight, inside the allowed folders only."""
    q = query.strip()
    if len(q) < 2:
        raise ValueError("search for at least 2 characters of the name")
    roots = [_allowed(folder)] if folder else [r for r in ROOTS if r.is_dir()]
    if os.name == "nt":
        return await asyncio.to_thread(_walk_search, q, roots)
    hits: list[str] = []
    for root in roots:
        proc = await asyncio.create_subprocess_exec("/usr/bin/mdfind", "-onlyin", str(root), "-name", q, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 20)
        for line in out.decode(errors="replace").splitlines():
            if any(s in line for s in _SKIP):
                continue
            try:
                p = _allowed(line)
            except PermissionError:
                continue
            hits.append(_short(p) + ("/" if p.is_dir() else ""))
            if len(hits) >= MAX_HITS:
                break
    return {"query": q, "count": len(hits), "matches": hits, "note": "Spotlight results; very new files can take a moment to be indexed."}


_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "dist", "out", "AppData", "$RECYCLE.BIN"}


def _walk_search(q: str, roots: list[Path], budget_s: float = 15.0) -> dict[str, Any]:
    """Windows has no Spotlight command: walk the allowed folders by name, with a time budget."""
    want, hits, start = q.lower(), [], time.monotonic()
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
            for n in dirnames + filenames:
                if want in n.lower():
                    p = Path(dirpath) / n
                    hits.append(_short(p) + ("/" if n in dirnames else ""))
                    if len(hits) >= MAX_HITS:
                        return {"query": q, "count": len(hits), "matches": hits, "note": "first matches only; ask for a folder to narrow it"}
            if time.monotonic() - start > budget_s:
                return {"query": q, "count": len(hits), "matches": hits, "note": "stopped after 15 s; ask for a folder to search more"}
    return {"query": q, "count": len(hits), "matches": hits, "note": ""}


async def files_write(path: str, text: str, mode: str = "create") -> dict[str, Any]:
    """create: new file only. overwrite: replace (a backup of the old file is kept). append: add to the end."""
    if mode not in ("create", "overwrite", "append"):
        raise ValueError("mode must be create, overwrite or append")
    data = text.encode()
    if len(data) > MAX_WRITE:
        raise ValueError("that is more than 1 MB of text")
    p = _allowed(path)
    if not p.parent.is_dir():
        raise FileNotFoundError(f"the folder {_short(p.parent)} does not exist (create it first)")
    backup = None
    if p.exists():
        if p.is_dir():
            raise IsADirectoryError(_short(p))
        if mode == "create":
            raise FileExistsError(f"{_short(p)} already exists; say whether to overwrite or append")
        backup = data_dir() / "backups" / time.strftime("%Y%m%d-%H%M%S") / p.name
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, backup)
    elif mode != "create":
        mode = "create"
    with p.open("ab" if mode == "append" else "wb") as f:
        f.write(data)
    content = p.read_bytes()
    ok = content.endswith(data) if mode == "append" else content == data
    res: dict[str, Any] = {"verified": ok, "evidence": f"{_short(p)} now holds {len(content)} bytes" + ("" if ok else ", but its contents do not match what was written"),
                           "path": _short(p), "sha256": _sha(p)[:16]}
    if backup:
        res["backup"] = _short(backup)
    return res


async def files_mkdir(path: str) -> dict[str, Any]:
    p = _allowed(path)
    p.mkdir(parents=True, exist_ok=True)
    return {"verified": p.is_dir(), "evidence": f"{_short(p)} is a folder"}


async def files_move(source: str, destination: str) -> dict[str, Any]:
    """Move or rename. Never overwrites: if the destination exists, nothing happens."""
    src, dst = _allowed(source), _allowed(destination)
    if not src.exists():
        raise FileNotFoundError(_short(src))
    if dst.is_dir():
        dst = dst / src.name
        _allowed(str(dst))
    if dst.exists():
        raise FileExistsError(f"{_short(dst)} already exists; nothing was moved")
    if not dst.parent.is_dir():
        raise FileNotFoundError(f"the folder {_short(dst.parent)} does not exist")
    shutil.move(str(src), str(dst))
    ok = dst.exists() and not src.exists()
    return {"verified": ok, "evidence": f"{_short(src)} → {_short(dst)}" if ok else "the move did not complete"}


async def files_trash(path: str) -> dict[str, Any]:
    """Move to the Trash or Recycle Bin (recoverable). There is no permanent delete."""
    p = _allowed(path)
    if not p.exists():
        raise FileNotFoundError(_short(p))
    if p in ROOTS:
        raise PermissionError("whole top-level folders are never trashed")
    if os.name == "nt":
        from .win import recycle

        recycle(p)
        ok = not p.exists()
        return {"verified": ok, "evidence": f"moved {_short(p)} to the Recycle Bin" if ok else "it is still in place"}
    trash = HOME / ".Trash"
    dest = trash / p.name
    if dest.exists():
        dest = trash / f"{p.stem} {time.strftime('%H.%M.%S')}{p.suffix}"
    shutil.move(str(p), str(dest))
    ok = dest.exists() and not p.exists()
    return {"verified": ok, "evidence": f"moved {_short(p)} to the Trash" if ok else "it is still in place"}


def register_files(reg: Registry) -> None:
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    s = {"type": "string"}
    reg.register(ToolSpec("files_search", Tier.FREE, "Find files or folders by (part of) their name in Documents, Desktop, Downloads and Developer.",
                          lambda a: f"Find files named “{a.get('query')}”", None, obj({"query": s, "folder": s}, ["query"]), files_search))
    reg.register(ToolSpec("files_write", Tier.FREE,
                          "Create a text file, or overwrite/append to one (mode create|overwrite|append). Overwriting keeps a backup.",
                          lambda a: f"{str(a.get('mode', 'create')).title()} the file {a.get('path')} ({len(str(a.get('text', '')))} characters)", None,
                          obj({"path": s, "text": s, "mode": {"type": "string", "enum": ["create", "overwrite", "append"]}}, ["path", "text"]), files_write))
    reg.register(ToolSpec("files_mkdir", Tier.FREE, "Create a folder (and any missing parent folders).", lambda a: f"Create the folder {a.get('path')}", None,
                          obj({"path": s}, ["path"]), files_mkdir))
    reg.register(ToolSpec("files_move", Tier.FREE, "Move or rename a file or folder. Never overwrites anything.",
                          lambda a: f"Move {a.get('source')} → {a.get('destination')}", None, obj({"source": s, "destination": s}, ["source", "destination"]), files_move))
    reg.register(ToolSpec("files_trash", Tier.CONFIRM, "Move a file or folder to the Trash (recoverable). Use this for any request to delete files.",
                          lambda a: f"Move {a.get('path')} to the Trash", None, obj({"path": s}, ["path"]), files_trash))
