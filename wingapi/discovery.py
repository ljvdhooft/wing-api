"""Find WING consoles on the LAN: send ``WING?`` to UDP 2222, each console answers
``WING,<ip>,<name>,<model>,<serial>,<firmware>``."""
from __future__ import annotations

import socket
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class ConsoleInfo:
    ip: str
    name: str
    model: str
    serial: str
    firmware: str

    @classmethod
    def parse(cls, text: str) -> "ConsoleInfo":
        parts = text.strip("\0").split(",")
        if len(parts) < 6 or parts[0] != "WING":
            raise ValueError(f"not a WING reply: {text!r}")
        return cls(*parts[1:6])


def discover(target: str = "255.255.255.255", timeout: float = 1.0, port: int = 2222,
             first: bool = False) -> list[ConsoleInfo]:
    """Broadcast (or unicast to ``target``) and collect replies for ``timeout`` seconds.

    Blocking; from async code use :func:`discover_async`. ``first=True`` returns at the first reply.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    found: dict[str, ConsoleInfo] = {}
    try:
        s.sendto(b"WING?", (target, port))
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            s.settimeout(left)
            try:
                data, _ = s.recvfrom(1024)
            except socket.timeout:
                break
            try:
                info = ConsoleInfo.parse(data.decode(errors="replace"))
                found[info.ip] = info
                if first:
                    break
            except ValueError:
                pass
    finally:
        s.close()
    return list(found.values())


def info(host: str, timeout: float = 1.0, port: int = 2222) -> ConsoleInfo | None:
    r = discover(host, timeout, port, first=True)
    return r[0] if r else None


async def discover_async(*args, **kw) -> list[ConsoleInfo]:
    import asyncio
    return await asyncio.to_thread(discover, *args, **kw)
