"""The emulator: native TCP, OSC, meters and discovery around one shared :class:`State`.

>>> emu = Emulator(State.from_snapshot("snapshot-3.1-0.json.gz"))
>>> await emu.start()            # ports 2222 (TCP + UDP discovery/meters) and 2223 (OSC)
>>> emu.desk_set("/ch/1/fdr", -5)  # a change "made on the desk": sent to all clients
"""
from __future__ import annotations

import asyncio
import logging
from importlib import resources

from .meters import MeterGenerator
from .native_server import NativeServer
from .osc_server import OscServer
from .state import State

log = logging.getLogger(__name__)


class _Discovery(asyncio.DatagramProtocol):
    def __init__(self, emu: "Emulator") -> None:
        self.emu = emu

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        log.debug("%s: udp %d: %r", addr[0], addr[1], data[:80])
        if data.startswith(b"WING?"):
            self.transport.sendto(self.emu.state.info_text.encode(), addr)


class Emulator:
    def __init__(self, state: State | None = None, host: str = "0.0.0.0",
                 native_port: int = 2222, osc_port: int = 2223,
                 name: str = "WING-EMULATOR", serial: str = "EMULATOR0001", advertise_ip: str | None = None) -> None:
        self.state = state or State.from_snapshot(bundled_snapshot())
        # announce our own identity, not the snapshot console's
        self.state.info.update(name=name, serial=serial)
        for path, value in (("/$syscfg/consolename", name), ("/$syscfg/$serial", serial)):
            if path in self.state.values:
                self.state.values[path] = value
        self.host = host
        self.meters = MeterGenerator()
        self.native = NativeServer(self.state, self.meters, host, native_port)
        self.osc = OscServer(self.state, host, osc_port)
        self._discovery = None
        # the address discovery replies with; behind NAT (Docker, Kubernetes) pass the one clients reach
        self.state.info["ip"] = advertise_ip or (host if host not in ("0.0.0.0", "") else _local_ip())

    async def start(self) -> None:
        await self.native.start()
        await self.osc.start()
        loop = asyncio.get_running_loop()
        try:  # discovery shares the native port number, over UDP
            self._discovery, _ = await loop.create_datagram_endpoint(
                lambda: _Discovery(self), local_addr=(self.host, self.native.port), allow_broadcast=True)
        except OSError:
            self._discovery = None
        if self._discovery:
            self.meters.use(self._discovery)
        else:
            self.meters.bind(self.host, 0)
        self.meters.start()

    async def stop(self) -> None:
        self.meters.stop()
        if self._discovery:
            self._discovery.close()
        await self.native.stop()
        await self.osc.stop()

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.stop()

    # ---- control hooks -----------------------------------------------------------
    def desk_set(self, path: str, value):
        """Change a value as if on the desk: every client is notified, read-only nodes allowed."""
        return self.state.set(path, value, source="desk", check_read_only=False)

    def drop_clients(self) -> None:
        self.native.drop_clients()

    def set_delay(self, seconds: float) -> None:
        """Delay handling of every native read by ``seconds`` (fault injection)."""
        self.native.delay = seconds


def bundled_snapshot():
    files = sorted(f for f in resources.files("wingapi.data").iterdir() if f.name.startswith("snapshot-"))
    if not files:
        raise FileNotFoundError("no bundled snapshot; pass one with --snapshot")
    return files[-1]


def _local_ip() -> str:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()
