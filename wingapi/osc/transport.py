"""Async OSC over UDP: one endpoint type serves as client and server.

>>> ep = await open_client("10.0.0.129", 2223)
>>> reply = await ep.query("/ch/1/fdr")
>>> ep.add_handler("/ch/*/fdr", lambda msg, addr: print(msg.args))
"""
from __future__ import annotations

import asyncio
import collections
import logging
from typing import Any, Callable

from .message import Bundle, Message, OscError, decode, encode, match

log = logging.getLogger(__name__)

Handler = Callable[[Message, tuple], Any]


class OscEndpoint(asyncio.DatagramProtocol):
    """A UDP socket that sends and receives OSC packets.

    Incoming messages are matched against registered handler patterns (and,
    for incoming wildcard addresses, the other way round). Bundles are
    unpacked and handled immediately; time tags are not scheduled.
    """

    def __init__(self, remote: tuple[str, int] | None = None) -> None:
        self.remote = remote
        self.transport: asyncio.DatagramTransport | None = None
        self._handlers: list[tuple[str, Handler]] = []
        self._waiters: dict[str, collections.deque[asyncio.Future]] = {}
        self._default: Handler | None = None

    # ---- asyncio protocol ----------------------------------------------
    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        try:
            packet = decode(data)
        except (OscError, IndexError, ValueError) as e:
            log.debug("bad OSC packet from %s: %s", addr, e)
            return
        msgs = packet.messages() if isinstance(packet, Bundle) else (packet,)
        for m in msgs:
            self._dispatch(m, addr)

    def error_received(self, exc) -> None:
        log.debug("OSC socket error: %s", exc)

    # ---- dispatch --------------------------------------------------------
    def _dispatch(self, m: Message, addr) -> None:
        q = self._waiters.get(m.address)
        while q:
            fut = q.popleft()
            if not fut.done():
                fut.set_result(m)
                return
        hit = False
        for pattern, cb in list(self._handlers):
            if match(pattern, m.address) or match(m.address, pattern):
                hit = True
                self._call(cb, m, addr)
        if not hit and self._default:
            self._call(self._default, m, addr)

    @staticmethod
    def _call(cb, m, addr) -> None:
        try:
            r = cb(m, addr)
            if asyncio.iscoroutine(r):
                asyncio.ensure_future(r)
        except Exception:
            log.exception("OSC handler failed for %s", m.address)

    def add_handler(self, pattern: str, callback: Handler) -> Callable[[], None]:
        """Call ``callback(message, (host, port))`` for matching messages; returns a remove function."""
        entry = (pattern, callback)
        self._handlers.append(entry)
        return lambda: self._handlers.remove(entry) if entry in self._handlers else None

    def set_default_handler(self, callback: Handler | None) -> None:
        """Called for messages no handler matched."""
        self._default = callback

    # ---- sending ---------------------------------------------------------
    @property
    def local_address(self) -> tuple[str, int]:
        return self.transport.get_extra_info("sockname")

    def send(self, packet: Message | Bundle | str, *args, to: tuple[str, int] | None = None) -> None:
        """Send a packet; ``send("/addr", 1, 2.0)`` builds the message for you."""
        dest = to or self.remote
        if dest is None:
            raise OscError("no destination: pass to=(host, port)")
        self.transport.sendto(encode(packet, *args), dest)

    async def query(self, address: str, *args, reply_address: str | None = None,
                    timeout: float = 1.0, to: tuple[str, int] | None = None) -> Message:
        """Send a message and wait for the next message at ``reply_address`` (default: same address)."""
        key = reply_address or address
        fut = asyncio.get_running_loop().create_future()
        self._waiters.setdefault(key, collections.deque()).append(fut)
        self.send(address, *args, to=to)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(f"no OSC reply to {address}") from None
        finally:
            q = self._waiters.get(key)
            if q is not None:
                if fut in q:
                    q.remove(fut)
                if not q:
                    del self._waiters[key]

    def close(self) -> None:
        if self.transport:
            self.transport.close()
            self.transport = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        self.close()


async def open_client(host: str, port: int, local_port: int = 0, local_host: str = "0.0.0.0") -> OscEndpoint:
    """An endpoint whose default destination is ``host:port``; replies come back to its own port."""
    loop = asyncio.get_running_loop()
    _, ep = await loop.create_datagram_endpoint(
        lambda: OscEndpoint((host, port)), local_addr=(local_host, local_port))
    return ep


async def open_server(port: int, host: str = "0.0.0.0") -> OscEndpoint:
    """An endpoint listening on ``host:port``; reply with ``ep.send(..., to=addr)``."""
    loop = asyncio.get_running_loop()
    _, ep = await loop.create_datagram_endpoint(lambda: OscEndpoint(), local_addr=(host, port))
    return ep
