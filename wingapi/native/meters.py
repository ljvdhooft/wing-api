"""Meter subscriptions: requests on native channel 3, data back over UDP.

Each subscription has a 4-byte report id. The console sends UDP packets of
``<report id><int16 values...>``; levels are in 1/256 dB. A subscription stops
5 s after the last renew, so streams renew every ``renew`` seconds.
"""
from __future__ import annotations

import asyncio
import itertools
import struct
from dataclasses import dataclass
from typing import Any

from .framing import CH_METERS

# group -> (request token, values per item, takes an index)
# Only "ch" (8 values) is verified against a console; the rest follow the spec's tables.
GROUPS: dict[str, tuple[int, int, bool]] = {
    "ch": (0xA0, 8, True), "aux": (0xA1, 8, True), "bus": (0xA2, 8, True),
    "main": (0xA3, 8, True), "matrix": (0xA4, 8, True), "dca": (0xA5, 4, True),
    "fx": (0xA6, 10, True), "source": (0xA7, 8, True), "output": (0xA8, 8, True),
    "monitor": (0xA9, 6, False), "rta": (0xAA, 120, False),
    "ch2": (0xAB, 11, True), "aux2": (0xAC, 11, True), "bus2": (0xAD, 11, True),
    "main2": (0xAE, 11, True), "matrix2": (0xAF, 11, True),
}
# names of the values for the common strip layout (ch, aux, bus, main, matrix)
STRIP_FIELDS = ("in_l", "in_r", "out_l", "out_r", "gate_key", "gate_gain", "dyn_key", "dyn_gain")

_ids = itertools.count(0x5701)


@dataclass
class MeterFrame:
    report_id: int
    values: dict[tuple[str, int], tuple[float, ...]]  # (group, index) -> values in dB (raw / 256)


def build_request(groups: dict[str, Any]) -> tuple[bytes, list[tuple[str, int, int]]]:
    """Return the collection definition bytes and the layout ``[(group, index, n_values)]``."""
    body, layout = bytearray([0xDC]), []
    for g, idxs in groups.items():
        tok, n, indexed = GROUPS[g]
        body.append(tok)
        if indexed:
            for i in idxs:
                if not 1 <= i <= 128:
                    raise ValueError(f"{g} index {i} out of range")
                body.append(i - 1)
                layout.append((g, i, n))
        else:
            layout.append((g, 0, n))
    body.append(0xDE)
    return bytes(body), layout


def decode_packet(pkt: bytes, layout) -> MeterFrame:
    rid = struct.unpack_from(">I", pkt)[0]
    words = struct.unpack_from(f">{(len(pkt) - 4) // 2}h", pkt, 4)
    out, p = {}, 0
    for g, i, n in layout:
        out[(g, i)] = tuple(w / 256 for w in words[p:p + n])
        p += n
    return MeterFrame(rid, out)


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, hub: "MeterHub") -> None:
        self.hub = hub

    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) >= 4:
            q = self.hub.queues.get(struct.unpack_from(">I", data)[0])
            if q:
                if q.full():
                    q.get_nowait()  # drop the oldest frame rather than block
                q.put_nowait(data)


class MeterHub:
    """One UDP socket per client; streams are told apart by report id."""

    def __init__(self, client) -> None:
        self.client = client
        self.queues: dict[int, asyncio.Queue] = {}
        self.transport = None
        self.port = 0

    async def _ensure(self) -> None:
        if self.transport is None:
            loop = asyncio.get_running_loop()
            self.transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(self), local_addr=("0.0.0.0", 0))
            self.port = self.transport.get_extra_info("sockname")[1]
            self.client.send(CH_METERS, b"\xd3" + struct.pack(">H", self.port))

    def stream(self, groups, renew):
        return MeterStream(self, groups, renew)

    async def close(self) -> None:
        if self.transport:
            self.transport.close()
            self.transport = None


class MeterStream:
    def __init__(self, hub: MeterHub, groups, renew: float) -> None:
        self.hub, self.renew = hub, renew
        self.request, self.layout = build_request(groups)
        self.rid = next(_ids)
        self._task = None

    async def __aenter__(self):
        await self.hub._ensure()
        self.hub.queues[self.rid] = asyncio.Queue(maxsize=64)
        self.hub.client.send(CH_METERS, b"\xd4" + struct.pack(">I", self.rid) + self.request)
        self._task = asyncio.create_task(self._renew_loop())
        return self

    async def __aexit__(self, *exc) -> None:
        if self._task:
            self._task.cancel()
        self.hub.queues.pop(self.rid, None)

    async def _renew_loop(self) -> None:
        while True:
            await asyncio.sleep(self.renew)
            self.hub.client.send(CH_METERS, b"\xd4" + struct.pack(">I", self.rid))

    def __aiter__(self):
        return self

    async def __anext__(self) -> MeterFrame:
        return decode_packet(await self.hub.queues[self.rid].get(), self.layout)
