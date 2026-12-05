"""Blocking wrapper around the async client, for scripts and REPL use.

The client runs on its own event loop in a background thread; change
callbacks run on that thread.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any, Callable

from . import connect
from .core import Change, NodeDef, Schema


class Wing:
    def __init__(self, host: str, **kw) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name="wing-loop")
        self._thread.start()
        self._c = self._run(connect(host, **kw))

    def _run(self, coro, timeout: float | None = 30):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    @property
    def client(self):
        return self._c

    @property
    def schema(self) -> Schema | None:
        return self._c.schema

    def get(self, path, timeout: float = 2.0) -> Any:
        return self._run(self._c.get(path, timeout))

    def set(self, path, value) -> None:
        self._run(self._c.set(path, value))

    def children(self, path: str = "/") -> list[NodeDef]:
        return self._run(self._c.children(path))

    def describe(self, path: str) -> NodeDef | None:
        return self._c.describe(path)

    def walk(self, **kw) -> Schema:
        return self._run(self._c.walk(**kw), timeout=None)

    def on_change(self, pattern: str, callback: Callable[[Change], Any]) -> Callable[[], None]:
        return self._c.on_change(pattern, callback)

    def close(self) -> None:
        try:
            self._run(self._c.close())
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(2)

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()
