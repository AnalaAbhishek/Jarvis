from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum


class State(StrEnum):
    STANDBY = "STANDBY"
    LISTENING = "LISTENING"
    PROCESSING = "PROCESSING"
    SPEAKING = "SPEAKING"
    ERROR = "ERROR"


_ALLOWED: dict[State, set[State]] = {
    State.STANDBY: {State.LISTENING, State.SPEAKING, State.PROCESSING, State.ERROR},
    State.LISTENING: {State.PROCESSING, State.SPEAKING, State.STANDBY, State.ERROR},
    State.PROCESSING: {State.SPEAKING, State.LISTENING, State.STANDBY, State.ERROR},
    State.SPEAKING: {State.LISTENING, State.STANDBY, State.PROCESSING, State.ERROR},
    State.ERROR: {State.STANDBY},
}


class StateMachine:
    def __init__(self) -> None:
        self.state = State.STANDBY
        self._listeners: list[Callable[[State], None]] = []

    def on_change(self, fn: Callable[[State], None]) -> None:
        self._listeners.append(fn)

    def set(self, new: State) -> bool:
        if new == self.state:
            return True
        if new not in _ALLOWED[self.state]:
            return False
        self.state = new
        for fn in self._listeners:
            fn(new)
        return True
