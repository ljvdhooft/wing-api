"""Synthetic meters: answers channel-3 meter requests with UDP packets at about 20 per second."""
from __future__ import annotations

import asyncio
import math
import socket
import struct
import time

from ..native.meters import GROUPS

TOKENS = {tok: (name, n, indexed) for name, (tok, n, indexed) in GROUPS.items()}
TTL = 5.0
RATE = 20.0


class MeterGenerator:
    """``mode``: ``"silence"`` (-128 dB), ``"level"`` (constant ``level`` dB) or ``"sine"`` (slow moving levels)."""

    def __init__(self) -> None:
        self.mode, self.level = "silence", -20.0
        self.subs: dict[tuple[str, int, int], tuple[list, float]] = {}  # (ip, port, rid) -> (layout, expiry)
        self.ports: dict[object, int] = {}  # connection -> UDP port it declared
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._task = None
        self._send = self.sock.sendto
        self.source_port = 0

    def bind(self, host: str, port: int) -> None:
        """Send from the console's port (2222) like the real desk, if it is free."""
        try:
            self.sock.bind((host, port))
        except OSError:
            self.sock.bind((host, 0))
        self.source_port = self.sock.getsockname()[1]

    def use(self, transport) -> None:
        """Send through an existing UDP transport (the discovery socket on port 2222)."""
        self.sock.close()
        self.sock = None
        self._send = transport.sendto
        self.source_port = transport.get_extra_info("sockname")[1]

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
        if self.sock:
            self.sock.close()

    def on_request(self, ip: str, conn, data: bytes) -> None:
        i, rid = 0, None
        while i < len(data):
            t = data[i]
            if t == 0xD3 and i + 3 <= len(data):
                self.ports[conn] = struct.unpack_from(">H", data, i + 1)[0]
                i += 3
            elif t == 0xD4 and i + 5 <= len(data):
                rid = struct.unpack_from(">I", data, i + 1)[0]
                i += 5
                port = self.ports.get(conn)
                key = (ip, port, rid)
                if port and key in self.subs:  # renew
                    self.subs[key] = (self.subs[key][0], time.monotonic() + TTL)
            elif t == 0xDC:
                j = data.find(b"\xde", i)
                if j < 0:
                    return
                layout = self._layout(data[i + 1:j])
                port = self.ports.get(conn)
                if port and rid is not None:
                    self.subs[(ip, port, rid)] = (layout, time.monotonic() + TTL)
                i = j + 1
            else:
                i += 1

    @staticmethod
    def _layout(body: bytes) -> list[tuple[str, int, int]]:
        out, group = [], None
        for b in body:
            if b in TOKENS:
                group = TOKENS[b]
                if not group[2]:
                    out.append((group[0], 0, group[1]))
            elif group and group[2] and b <= 0x7F:
                out.append((group[0], b + 1, group[1]))
        return out

    def _value(self, g: str, i: int, k: int, t: float) -> int:
        if self.mode == "silence":
            db = -128.0
        elif self.mode == "level":
            db = self.level
        else:
            db = -30.0 + 20.0 * math.sin(t * math.pi + i * 0.7 + k * 0.1)
        if g in ("ch", "aux", "bus", "main", "matrix") and k in (4, 5, 6, 7):
            db = 0.0  # gate/dyn key and gain reduction
        return max(-32768, min(32767, int(db * 256)))

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(1 / RATE)
            now, t = time.monotonic(), time.time()
            for key, (layout, expiry) in list(self.subs.items()):
                if now > expiry:
                    del self.subs[key]
                    continue
                ip, port, rid = key
                words = [self._value(g, i, k, t) for g, i, n in layout for k in range(n)]
                try:
                    self._send(struct.pack(f">I{len(words)}h", rid, *words), (ip, port))
                except OSError:
                    pass
