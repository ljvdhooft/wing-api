"""Python API for the Behringer WING: native TCP client (more transports to come)."""
from __future__ import annotations

from .core import Change, NodeDef, ReadOnlyError, Schema, UnknownPath, WingClient, WingError
from .discovery import ConsoleInfo, discover
from .native import NativeClient

__version__ = "0.1.0"


async def connect(host: str, transport: str = "native", *, schema: Schema | None = None,
                  read_only: bool = True, **kw) -> WingClient:
    """Open a client. Without ``schema``, the bundled schema matching the console's firmware is used.

    Use as ``async with await connect(...)`` or call ``close()`` yourself.
    """
    if transport != "native":
        raise ValueError(f"transport {transport!r} not available yet")
    if schema is None:
        ci = discover(host, 1.0)
        schema = Schema.bundled(ci[0].firmware if ci else None)
    c = NativeClient(host, schema=schema, read_only=read_only, **kw)
    await c.connect()
    return c
