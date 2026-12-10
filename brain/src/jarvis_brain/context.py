"""What the owner actually asked for, available to tools while their request runs.

Some decisions must follow the owner's words, not the model's reading of them: for example, typing text is only followed by Enter
(which sends it in chat apps) when the request itself asks to send.
"""

from __future__ import annotations

import re
from contextvars import ContextVar

#: The owner's request (command text) for the task or HUD command currently running; None outside of one.
request_text: ContextVar[str | None] = ContextVar("request_text", default=None)

ASKS_TO_SEND = re.compile(r"\b(send|sent|submit|post|reply|ask|enter|message|msg|whatsapp|text (him|her|them)|tell (him|her|them))\b", re.I)


def asked_to_send() -> bool:
    """True if the current request asks to send something (or no request is known, e.g. direct tool use)."""
    req = request_text.get()
    return req is None or bool(ASKS_TO_SEND.search(req))
