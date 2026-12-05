"""Async client for the WING native protocol (TCP port 2222)."""
from __future__ import annotations

import asyncio
import collections
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.client import WingClient, WingError
from ..core.events import Change, EventBus
from ..core.schema import NodeDef, Schema, UnknownPath, normalize
from ..core.values import ReadOnlyError, coerce, is_float
from . import tokens as T
from .framing import CH_CONTROL, Decoder, Encoder

log = logging.getLogger(__name__)

PORT = 2222
KEEPALIVE_HASH = 0xC9CB20E0  # /$syscfg/consolename: a cheap read that keeps the link open


@dataclass
class _Request:
    kind: str                 # "get" or "defs"
    hash: int | None
    fut: asyncio.Future
    value: Any = None
    has_value: bool = False
    defs: list[NodeDef] = field(default_factory=list)


class NativeClient(WingClient):
    """Native TCP client.

    Replies are matched in order: every ``get`` or ``children`` request is
    answered by the console with data ending in ``DE``. ``D7 hash value``
    pairs that aren't a reply to a pending get are pushed changes, delivered
    through :meth:`on_change`.

    ``read_only`` defaults to ``True``: writes raise :class:`ReadOnlyError`
    until the client is opened with ``read_only=False``.
    """

    def __init__(self, host: str, port: int = PORT, *, schema: Schema | None = None,
                 read_only: bool = True, keepalive: float = 5.0) -> None:
        self.host, self.port = host, port
        self.schema = schema
        self.read_only = read_only
        self.keepalive = keepalive
        self.events = EventBus()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._enc, self._dec = Encoder(), Decoder()
        self._tok = T.StreamDecoder()
        self._pending: collections.deque[_Request] = collections.deque()
        self._cur_hash: int | None = None
        self._tasks: list[asyncio.Task] = []
        self._closed = asyncio.Event()
        self._meters = None

    # ---- lifecycle -------------------------------------------------------
    async def connect(self) -> None:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), timeout=5)
        self._closed.clear()
        # Select the control channel right away: the console only pushes change
        # events to connections that have selected it.
        self.send(CH_CONTROL, b"")
        await self._writer.drain()
        self._tasks = [asyncio.create_task(self._read_loop(), name="wing-reader")]
        if self.keepalive:
            self._tasks.append(asyncio.create_task(self._keepalive_loop(), name="wing-keepalive"))

    async def close(self) -> None:
        if self._meters:
            await self._meters.close()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if self._writer:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except OSError:
                pass
            self._writer = None
        self._fail_pending(WingError("connection closed"))
        self._closed.set()

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._closed.is_set()

    # ---- low level -------------------------------------------------------
    def send(self, channel: int, data: bytes) -> None:
        if not self._writer:
            raise WingError("not connected")
        self._writer.write(self._enc.encode(channel, data))

    async def _request(self, kind: str, h: int | None, payload: bytes, timeout: float):
        req = _Request(kind, h, asyncio.get_running_loop().create_future())
        self._pending.append(req)
        self.send(CH_CONTROL, payload)
        await self._writer.drain()
        try:
            return await asyncio.wait_for(asyncio.shield(req.fut), timeout)
        except asyncio.TimeoutError:
            raise WingError(f"no reply to {kind} {h if h is None else f'{h:08x}'}") from None

    async def _read_loop(self) -> None:
        try:
            while True:
                data = await self._reader.read(65536)
                if not data:
                    raise WingError("console closed the connection")
                for ch, run in self._dec.feed(data):
                    if ch == CH_CONTROL:
                        for kind, val in self._tok.feed(run):
                            self._on_token(kind, val)
                    else:
                        log.debug("ignoring %d bytes on channel %d", len(run), ch)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # connection lost
            log.warning("reader stopped: %s", e)
            self._fail_pending(e if isinstance(e, WingError) else WingError(str(e)))
            self._closed.set()

    def _on_token(self, kind: str, val) -> None:
        if kind == T.HASH:
            self._cur_hash = val
        elif kind in T.VALUE_KINDS:
            h = self._cur_hash
            for req in self._pending:
                if req.kind == "get" and req.hash == h and not req.has_value:
                    req.value, req.has_value = val, True
                    return
            if h is not None:
                path = (self.schema.path_of(h) if self.schema else None) or f"#{h:08x}"
                self.events.emit(Change(path, val, h, "console"))
        elif kind == T.DEF:
            if self._pending and self._pending[0].kind == "defs":
                self._pending[0].defs.append(val)
        elif kind == T.END:
            if self._pending:
                req = self._pending.popleft()
                if req.fut.done():
                    return
                if req.kind == "defs":
                    req.fut.set_result(req.defs)
                elif req.has_value:
                    req.fut.set_result(req.value)
                else:
                    req.fut.set_exception(WingError(f"no value for {req.hash:08x}"))
            self._cur_hash = None

    def _fail_pending(self, exc: Exception) -> None:
        while self._pending:
            req = self._pending.popleft()
            if not req.fut.done():
                req.fut.set_exception(exc)

    async def _keepalive_loop(self) -> None:
        while True:
            await asyncio.sleep(self.keepalive)
            try:
                await self._request("get", KEEPALIVE_HASH, T.get_request(KEEPALIVE_HASH), 3)
            except WingError as e:
                log.warning("keepalive failed: %s", e)

    # ---- path helpers ----------------------------------------------------
    def _resolve(self, path: str | int) -> tuple[int, NodeDef | None]:
        if isinstance(path, int):
            return path, self.schema.by_hash.get(path) if self.schema else None
        if path.startswith("#"):
            return int(path[1:], 16), None
        if not self.schema:
            raise UnknownPath(f"{path}: no schema loaded; pass a hash or load a schema")
        d = self.schema[path]
        return d.hash, d

    # ---- public API ------------------------------------------------------
    async def get(self, path: str | int, timeout: float = 2.0) -> Any:
        """Read one parameter. ``path`` is a path (needs a schema), a hash, or ``"#38ae75c2"``."""
        h, _ = self._resolve(path)
        return await self._request("get", h, T.get_request(h), timeout)

    async def set(self, path: str | int, value: Any) -> None:
        """Write one parameter. The value is checked against the node's definition when known."""
        if self.read_only:
            raise ReadOnlyError("client opened with read_only=True")
        h, d = self._resolve(path)
        v = coerce(d, value)
        self.send(CH_CONTROL, T.enc_hash(h) + T.enc_value(v, as_float=is_float(d)))
        await self._writer.drain()
        # the console doesn't echo a write to the client that made it
        p = d.path if d else f"#{h:08x}"
        self.events.emit(Change(p, v, h, "self"))

    async def click(self, path: str | int) -> None:
        """Toggle a switch (native ``D8``)."""
        if self.read_only:
            raise ReadOnlyError("client opened with read_only=True")
        h, _ = self._resolve(path)
        self.send(CH_CONTROL, T.enc_hash(h) + bytes((T.T_CLICK,)))
        await self._writer.drain()

    async def step(self, path: str | int, steps: int) -> None:
        """Move a parameter by ``steps`` increments (native ``D9``, -128..127)."""
        if self.read_only:
            raise ReadOnlyError("client opened with read_only=True")
        h, _ = self._resolve(path)
        self.send(CH_CONTROL, T.enc_hash(h) + bytes((T.T_STEP, steps & 0xFF)))
        await self._writer.drain()

    async def children(self, path: str | int = "/", timeout: float = 3.0) -> list[NodeDef]:
        """Ask the console for the definitions of a node's children."""
        if path in ("/", "", None):
            h, base = None, ""
        else:
            h, d = self._resolve(path)
            base = d.path if d else normalize(path) if isinstance(path, str) else f"#{h:08x}"
        defs = await self._request("defs", h, T.def_request(h), timeout)
        for d in defs:
            d.path = f"{base}/{d.key}"
        return defs

    async def walk(self, root: str = "/", concurrency: int = 16,
                   progress: Callable[[int], None] | None = None, firmware: str = "") -> Schema:
        """Build a full :class:`Schema` by requesting definitions recursively from ``root``."""
        schema = Schema(firmware=firmware)
        start = None if normalize(root) == "/" else self._resolve(root)[0]
        queue: list[tuple[int | None, str]] = [(start, "" if start is None else normalize(root))]
        while queue:
            batch, queue = queue[:concurrency], queue[concurrency:]
            results = await asyncio.gather(*(
                self._request("defs", h, T.def_request(h), 10) for h, _ in batch))
            for (_, base), defs in zip(batch, results):
                for d in defs:
                    d.path = f"{base}/{d.key}"
                    schema.add(d)
                    if d.is_node:
                        queue.append((d.hash, d.path))
            if progress:
                progress(len(schema))
        return schema

    async def refresh(self, path: str) -> int:
        """Re-read the definitions below ``path`` into the schema.

        Plugin parameters are named after the selected model (``/ch/1/dyn/thr``
        for one compressor, other names for another), so call this after a
        model change. Returns the number of nodes now below ``path``.
        """
        if self.schema is None:
            raise WingError("no schema loaded")
        sub = await self.walk(path)
        self.schema.remove_subtree(path)
        for d in sub.by_path.values():
            self.schema.add(d)
        return len(sub)

    def meters(self, groups: dict[str, Any], renew: float = 4.0):
        """Subscribe to meters. ``groups`` maps a group name to indexes, e.g. ``{"ch": range(1, 9)}``.

        Returns an async context manager / iterator of :class:`~wingapi.native.meters.MeterFrame`.
        """
        from .meters import MeterHub
        if self._meters is None:
            self._meters = MeterHub(self)
        return self._meters.stream(groups, renew)
