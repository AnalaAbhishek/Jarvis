"""Where JARVIS keeps its private files. Everything lives under one user-only directory."""

from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    base = os.environ.get("JARVIS_DATA_DIR")
    d = Path(base) if base else Path.home() / "Library" / "Application Support" / "JARVIS"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d
