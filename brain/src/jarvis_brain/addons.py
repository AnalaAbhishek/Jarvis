"""Private add-ons: Python files the owner keeps in `<data folder>/addons/`, never shipped with the app.

Each add-on is one `.py` file (or a folder with `__init__.py`) that defines `setup(brain)`. `setup` may register tools on
`brain.registry` and returns an optional dict of hooks, all async and all optional:

    brief(brain)    -> {"line": str | None, "attention": [str, ...]}   extra lines for the brief
    greeting(brain) -> [str, ...]                                       facts FRIDAY may mention when the laptop opens
    nudges(brain)   -> [{"id", "text", "cooldown_min"}, ...]           things FRIDAY may say on its own (see nudges.py)
    orders          -> [order dict, ...]                                extra autopilot standing orders (off by default)
    runners         -> {kind: async fn(order) -> dict}                  the routines those orders run

An add-on that fails to load is skipped and logged; FRIDAY starts without it.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

HOOK_TIMEOUT = 3.0


class Addons:
    def __init__(self) -> None:
        self.loaded: list[dict[str, Any]] = []  # {"name": str, "hooks": dict}
        self.failed: list[dict[str, str]] = []

    def load(self, brain: Any, folder: Path) -> None:
        if not folder.is_dir():
            return
        for entry in sorted(folder.iterdir()):
            if entry.name.startswith((".", "_")):
                continue
            if entry.is_dir() and (entry / "__init__.py").is_file():
                path, name = entry / "__init__.py", entry.name
            elif entry.suffix == ".py":
                path, name = entry, entry.stem
            else:
                continue
            try:
                hooks = self._import(name, path).setup(brain) or {}
                if not isinstance(hooks, dict):
                    raise TypeError("setup(brain) must return a dict of hooks or None")
                self.loaded.append({"name": name, "hooks": hooks})
                brain.log.record("addon.loaded", name=name)
            except Exception as e:  # noqa: BLE001 - a broken add-on must never stop FRIDAY
                self.failed.append({"name": name, "error": f"{type(e).__name__}: {e}"[:200]})
                brain.log.record("addon.failed", name=name, error=f"{type(e).__name__}: {e}"[:200])

    @staticmethod
    def _import(name: str, path: Path) -> Any:
        mod_name = f"friday_addon_{name}"
        spec = importlib.util.spec_from_file_location(mod_name, path, submodule_search_locations=[str(path.parent)] if path.name == "__init__.py" else None)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        if not callable(getattr(mod, "setup", None)):
            raise AttributeError("no setup(brain) function")
        return mod

    def hooks(self, key: str) -> list[Any]:
        return [a["hooks"][key] for a in self.loaded if key in a["hooks"]]

    async def gather(self, key: str, brain: Any) -> list[Any]:
        """Call every add-on's async hook `key(brain)`; slow or failing ones are skipped."""
        out: list[Any] = []
        for fn in self.hooks(key):
            try:
                res = await asyncio.wait_for(_call(fn, brain), HOOK_TIMEOUT)
            except Exception:  # noqa: BLE001
                continue
            if res is not None:
                out.append(res)
        return out

    def status(self) -> dict[str, Any]:
        return {"loaded": [a["name"] for a in self.loaded], "failed": self.failed}


def _call(fn: Callable[[Any], Awaitable[Any]], brain: Any) -> Awaitable[Any]:
    return fn(brain)
