"""Developer workflows: find the user's projects and run their own test/typecheck/lint/build commands, then summarise the result.

Only commands discovered in a project's own files can run (package.json scripts, pytest, make, cargo, go): never free-form shell.
Tests/typecheck/lint run freely; builds ask first (they write files). Exit status is the evidence of the result.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
from pathlib import Path
from typing import Any

from ..security.tiers import Registry, Tier, ToolSpec
from .builtin import HOME, _allowed

DEV_ROOT = HOME / "Developer"
RUN_TIMEOUT = 600.0
MAX_TAIL = 6000
_SCRIPTS = ("test", "test:all", "typecheck", "lint", "build")
_SAFE = re.compile(r"(^|[\s:])(test|tests|pytest|typecheck|lint|check)([\s:]|$)")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_FAIL = re.compile(r"(FAIL|FAILED|✗|×|Error:|error TS\d+|AssertionError|Traceback|panicked|ERR!|failed)", re.I)
_NAMED = re.compile(r"^\s*(FAILED|ERROR|FAIL)\s+\S|error TS\d+|^\s*×\s")
_TOTALS = re.compile(r"(\d+\s+(passed|failed)\b.*)$", re.I)


def _commands(d: Path) -> list[str]:
    cmds: list[str] = []
    pkg = d / "package.json"
    if pkg.is_file():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
        except (ValueError, OSError):
            scripts = {}
        cmds += [("npm test" if s == "test" else f"npm run {s}") for s in _SCRIPTS if s in scripts]
    if (d / "pyproject.toml").is_file() or (d / "pytest.ini").is_file():
        if (d / "tests").is_dir() or (d / "test").is_dir():
            cmds.append("uv run pytest -q" if (d / "uv.lock").is_file() else "python3 -m pytest -q")
    mk = d / "Makefile"
    if mk.is_file():
        targets = set(re.findall(r"^([a-zA-Z][\w-]*):", mk.read_text(encoding="utf-8", errors="replace"), re.M))
        cmds += [f"make {t}" for t in ("test", "lint", "build") if t in targets]
    if (d / "Cargo.toml").is_file():
        cmds += ["cargo test", "cargo build"]
    if (d / "go.mod").is_file():
        cmds += ["go test ./...", "go build ./..."]
    return cmds


def find_projects(root: Path | None = None) -> list[dict[str, Any]]:
    """Projects (and sub-projects one level down, e.g. JARVIS/brain) with the commands they define."""
    root = root or DEV_ROOT
    out = []
    if not root.is_dir():
        return out
    for d in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for cand in [d, *sorted(c for c in d.iterdir() if c.is_dir() and not c.name.startswith(".") and c.name not in ("node_modules", "dist", "out"))]:
            cmds = _commands(cand)
            if cmds:
                out.append({"name": str(cand.relative_to(root)), "path": str(cand).replace(str(HOME), "~", 1), "commands": cmds})
    return out


async def dev_projects() -> dict[str, Any]:
    return {"root": "~/Developer", "projects": find_projects()}


def _resolve(project: str) -> Path:
    """A project name from dev_projects ("JARVIS", "JARVIS/brain") or a path under the allowed folders."""
    p = (DEV_ROOT / project) if not project.startswith(("/", "~")) else Path(project).expanduser()
    p = _allowed(str(p))
    if not p.is_dir():
        names = ", ".join(x["name"] for x in find_projects())
        raise FileNotFoundError(f"no project called '{project}'. Known projects: {names}")
    return p


def summarize(out: str) -> dict[str, Any]:
    text = _ANSI.sub("", out)
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    # Test runners' own one-line verdicts first (pytest "FAILED tests/x.py::t - Error", vitest "FAIL", tsc "error TS2345"), then anything error-like.
    named = [ln.strip()[:200] for ln in lines if _NAMED.search(ln)]
    generic = [ln.strip()[:200] for ln in lines if _FAIL.search(ln) and sum(ln.count(c) for c in "=_-") < 10]  # skip "==== FAILURES ====" rulers
    failures = (named or generic)[:15]
    totals = [m.group(1).strip()[:160] for ln in lines[-40:] if (m := _TOTALS.search(ln))][-3:]
    return {"totals": totals, "failures": failures, "tail": "\n".join(lines)[-MAX_TAIL:]}


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.update({"CI": "1", "FORCE_COLOR": "0", "NO_COLOR": "1"})  # plain, non-interactive output
    return env


async def dev_run(project: str, command: str) -> dict[str, Any]:
    d = _resolve(project)
    allowed = _commands(d)
    if command not in allowed:
        raise PermissionError(f"'{command}' is not one of this project's commands: {', '.join(allowed) or 'none found'}")
    # A login shell, so the user's own PATH (Homebrew, node, uv) applies even when the app started JARVIS with a bare one.
    proc = await asyncio.create_subprocess_exec("/bin/zsh", "-lc", command, cwd=str(d), env=_env(), stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT, start_new_session=True)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), RUN_TIMEOUT)
    except (TimeoutError, asyncio.CancelledError) as e:
        os.killpg(proc.pid, signal.SIGTERM)  # the whole process tree (npm -> node -> workers)
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except TimeoutError:
            os.killpg(proc.pid, signal.SIGKILL)
        if isinstance(e, asyncio.CancelledError):
            raise
        raise TimeoutError(f"'{command}' ran for more than {int(RUN_TIMEOUT // 60)} minutes and was stopped") from None
    code = proc.returncode or 0
    s = summarize(out.decode(errors="replace"))
    where = str(d).replace(str(HOME), "~", 1)
    verdict = "passed" if code == 0 else f"FAILED (exit {code})"
    return {"verified": True, "evidence": f"{command} in {where} {verdict}" + (f": {'; '.join(s['totals'])}" if s["totals"] else ""),
            "exit": code, "passed": code == 0, **s}


def register_dev(reg: Registry) -> None:
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    reg.register(ToolSpec("dev_projects", Tier.FREE, "List the user's code projects in ~/Developer and the test/typecheck/lint/build commands each one has.",
                          lambda a: "List my projects", None, obj({}), dev_projects))
    reg.register(
        ToolSpec(
            "dev_run",
            Tier.FREE,
            "Run one of a project's own commands (from dev_projects), e.g. project='JARVIS/brain', command='uv run pytest -q', and report pass/fail with the failing lines. "
            "Explain failures from the returned output; do not guess.",
            lambda a: f"Run “{a.get('command')}” in {a.get('project')}",
            # Tests, typecheck and lint run freely; anything else (builds) writes files and asks first.
            lambda a: Tier.FREE if _SAFE.search(str(a.get("command", ""))) else Tier.CONFIRM,
            obj({"project": {"type": "string"}, "command": {"type": "string"}}, ["project", "command"]),
            dev_run,
        )
    )
