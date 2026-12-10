"""Which operating system the brain is running on. Tools that only exist on one of them are registered only there."""

from __future__ import annotations

import sys

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
#: The word FRIDAY uses for the computer in replies ("this Mac" / "this PC").
MACHINE = "PC" if IS_WIN else "Mac"
