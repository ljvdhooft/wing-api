"""Python API for the Behringer WING: native TCP (port 2222) and OSC (UDP 2223) clients."""
from __future__ import annotations

from .core import Change, NodeDef, ReadOnlyError, Schema, UnknownPath, WingClient, WingError
from .discovery import ConsoleInfo, discover, discover_async
from .native import NativeClient

__version__ = "0.1.0"


async def connect(host: str, transport: str = "native", *, schema: Schema | None = None,
                  read_only: bool = True, port: int | None = None, **kw) -> WingClient:
    """Open a client. Without ``schema``, the bundled schema matching the console's firmware is used.

    ``port`` is the transport's port (native TCP 2222, OSC UDP 2223); discovery uses the native one.

    Use as ``async with await connect(...)`` or call ``close()`` yourself.
    """
    if transport not in ("native", "osc"):
        raise ValueError(f"unknown transport {transport!r}")
    if schema is None:
        ci = await discover_async(host, 1.0, port=port if port and transport == "native" else 2222, first=True)
        schema = Schema.bundled(ci[0].firmware if ci else None)
    if port:
        kw["port"] = port
    if transport == "osc":
        from .wing_osc import OscClient
        c = OscClient(host, schema=schema, read_only=read_only, **kw)
    else:
        c = NativeClient(host, schema=schema, read_only=read_only, **kw)
    await c.connect()
    return c
