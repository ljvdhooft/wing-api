"""WING client over OSC (UDP 2223), built on the generic :mod:`wingapi.osc` endpoint.

Same interface as :class:`~wingapi.native.NativeClient`. Differences:

* OSC has no type descriptions, so value checks and ``children`` details come
  from the shared schema (the console's own tree, walked over TCP).
* The console allows one OSC event subscription at a time (the last client to
  ask wins). The subscription starts when the first ``on_change`` handler is
  added and is renewed every ``renew`` seconds.
* The OSC subscriber is not sent changes made over OSC (seen on firmware
  3.1-0); changes from the desk and from native clients do arrive. The client
  still emits its own writes locally with ``source == "self"``.
* No meters over OSC; use the native client for those.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from ..core.client import WingClient, WingError
from ..core.events import Change, EventBus
from ..core.schema import NodeDef, Schema, normalize
from ..core.values import ReadOnlyError, coerce
from ..osc import Arg, Message, open_client

log = logging.getLogger(__name__)

PORT = 2223
SUBSCRIBE = "/*S"  # single-argument events in the node's native type


def reply_value(m: Message, d: NodeDef | None = None) -> Any:
    """Pick the value from a WING reply or event.

    Gets answer ``,sff`` / ``,sfi`` (text, raw 0..1, value) or ``,s``; ``/*S``
    events carry one argument. The console reports an int's numeric argument
    relative to the node's minimum (``/ch/1/col`` = 1 arrives as 0) and an
    enum's as an index, so ints are read from the text where there is one and
    shifted by the minimum where there isn't.
    """
    if not m.args:
        return None
    t = d.type if d else None
    if t in ("string", "enum"):
        v = m.args[0]
        if isinstance(v, int) and not isinstance(v, bool) and d.items and 0 <= v < len(d.items):
            return d.items[v][0]
        return v
    if t == "int":
        v = m.args[0]
        if isinstance(v, str):
            try:
                return int(v)
            except ValueError:
                pass
        if len(m.args) == 3:
            v = m.args[2]
        return int(v) + int(d.min or 0) if isinstance(v, (int, float)) else v
    if len(m.args) == 3 and m.tags in ("sff", "sfi"):
        return m.args[2]
    if len(m.args) == 1:
        return m.args[0]
    return m.args


class OscClient(WingClient):
    def __init__(self, host: str, port: int = PORT, *, schema: Schema | None = None,
                 read_only: bool = True, renew: float = 8.0) -> None:
        self.host, self.port = host, port
        self.schema = schema
        self.read_only = read_only
        self.renew = renew
        self.events = EventBus()
        self.ep = None
        self._sub_task: asyncio.Task | None = None

    async def connect(self) -> None:
        self.ep = await open_client(self.host, self.port)
        self.ep.set_default_handler(self._on_message)
        await self.info()  # fails fast if the console doesn't answer

    async def close(self) -> None:
        if self._sub_task:
            self._sub_task.cancel()
            await asyncio.gather(self._sub_task, return_exceptions=True)
            self._sub_task = None
        if self.ep:
            self.ep.close()
            self.ep = None

    async def info(self, timeout: float = 1.0) -> list[str]:
        """``[ "WING", ip, name, model, serial, firmware ]`` from ``/?``."""
        m = await self.ep.query("/?", reply_address="/*", timeout=timeout)
        return str(m.args[0]).split(",")

    def _def(self, path: str) -> NodeDef | None:
        return self.schema.get(path) if self.schema else None

    async def get(self, path: str | int, timeout: float = 1.0) -> Any:
        if not isinstance(path, str) or path.startswith("#"):
            raise WingError("the OSC client addresses parameters by path, not hash")
        p = normalize(path)
        try:
            m = await self.ep.query(p, timeout=timeout)
        except TimeoutError:
            raise WingError(f"no OSC reply for {p}") from None
        return reply_value(m, self._def(p))

    async def set(self, path: str | int, value: Any) -> None:
        if self.read_only:
            raise ReadOnlyError("client opened with read_only=True")
        if not isinstance(path, str):
            raise WingError("the OSC client addresses parameters by path, not hash")
        p = normalize(path)
        d = self._def(p)
        v = coerce(d, value)
        if d is not None:
            tag = {"string": "s", "enum": "s", "int": "i"}.get(d.type, "f")
            arg = Arg(tag, int(v) if tag == "i" else float(v) if tag == "f" else str(v))
        else:
            arg = Arg("i", int(v)) if isinstance(v, (bool, int)) else v
        self.ep.send(p, arg)
        self.events.emit(Change(p, v, d.hash if d else None, "self"))

    async def children(self, path: str = "/", timeout: float = 1.0) -> list[NodeDef]:
        """Children of a node, listed live by the console; details from the schema when known."""
        p = normalize(path)
        m = await self.ep.query(p, timeout=timeout)
        base = "" if p == "/" else p
        out = []
        for name in m.args:
            cp = f"{base}/{name}"
            out.append(self._def(cp) or NodeDef(0, 0, 0, str(name), path=cp))
        return out

    # ---- events ------------------------------------------------------------
    def on_change(self, pattern: str, callback: Callable[[Change], Any]) -> Callable[[], None]:
        unsub = self.events.subscribe(pattern, callback)
        if self._sub_task is None and self.ep is not None:
            self._sub_task = asyncio.get_running_loop().create_task(self._subscribe_loop())
        return unsub

    async def _subscribe_loop(self) -> None:
        while True:
            self.ep.send(SUBSCRIBE)
            await asyncio.sleep(self.renew)

    def _on_message(self, m: Message, addr) -> None:
        if m.address.startswith("/*") or not m.args:
            return
        d = self._def(m.address)
        self.events.emit(Change(m.address, reply_value(m, d), d.hash if d else None, "console"))
