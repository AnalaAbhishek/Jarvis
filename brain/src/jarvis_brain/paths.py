"""Where JARVIS keeps its private files. Everything lives under one user-only directory."""

from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    base = os.environ.get("JARVIS_DATA_DIR")
    if base:
        d = Path(base)
    elif os.name == "nt":  # Windows: %APPDATA%\JARVIS (per user, roams with the profile)
        d = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "JARVIS"
    else:
        d = Path.home() / "Library" / "Application Support" / "JARVIS"
    d.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":  # Windows profiles are already private to the user; chmod there only toggles read-only
        os.chmod(d, 0o700)
    return d
