"""The interface every WING transport implements, so hub tools don't depend on the protocol."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable

from .events import Change, EventBus
from .schema import NodeDef, Schema


class WingError(Exception):
    """Protocol or connection error."""


class WingClient(ABC):
    schema: Schema | None
    read_only: bool
    events: EventBus

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def get(self, path: str | int, timeout: float = 2.0) -> Any: ...

    @abstractmethod
    async def set(self, path: str | int, value: Any) -> None: ...

    @abstractmethod
    async def children(self, path: str = "/") -> list[NodeDef]: ...

    def describe(self, path: str) -> NodeDef | None:
        return self.schema.get(path) if self.schema else None

    def on_change(self, pattern: str, callback: Callable[[Change], Any]) -> Callable[[], None]:
        return self.events.subscribe(pattern, callback)

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()
