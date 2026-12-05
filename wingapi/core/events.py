"""Change events and pattern subscriptions shared by all transports."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Change:
    """A parameter changed. ``source`` is ``"console"`` for pushes and ``"self"`` for this client's own writes."""

    path: str
    value: Any
    hash: int | None = None
    source: str = "console"


def compile_pattern(pattern: str) -> re.Pattern:
    """``*`` matches one path segment, ``**`` any number of segments."""
    out = []
    for part in re.split(r"(\*\*|\*)", pattern):
        out.append(".*" if part == "**" else "[^/]*" if part == "*" else re.escape(part))
    return re.compile("".join(out) + r"\Z")


class EventBus:
    def __init__(self) -> None:
        self._subs: list[tuple[re.Pattern, Callable]] = []

    def subscribe(self, pattern: str, callback: Callable[[Change], Any]) -> Callable[[], None]:
        """Call ``callback(change)`` for changes whose path matches; returns an unsubscribe function.

        Coroutine callbacks are scheduled on the running loop.
        """
        entry = (compile_pattern(pattern), callback)
        self._subs.append(entry)
        return lambda: self._subs.remove(entry) if entry in self._subs else None

    def emit(self, change: Change) -> None:
        for pat, cb in list(self._subs):
            if pat.match(change.path):
                try:
                    r = cb(change)
                    if asyncio.iscoroutine(r):
                        asyncio.ensure_future(r)
                except Exception:  # a broken callback must not kill the reader
                    log.exception("change callback failed for %s", change.path)
