"""Native protocol server (TCP 2222), backed by :class:`State`."""
from __future__ import annotations

import asyncio
import logging
import struct

from ..core.schema import FLOAT_TYPES, TYPES, UNITS, NodeDef
from ..core.values import ReadOnlyError
from ..native import tokens as T
from ..native.framing import CH_CONTROL, CH_METERS, Decoder, Encoder
from .websocket import OP_BIN, OP_CLOSE, OP_CONT, OP_PING, OP_PONG, OP_TEXT, FrameDecoder, handshake_response
from .websocket import frame as ws_frame

log = logging.getLogger(__name__)

MAX_CLIENTS = 16
WS_CHUNK = 1400
IDLE_TIMEOUT = 15.0  # measured on a WING Compact (fw 3.1-0): silent clients are dropped after ~14-15 s


def encode_def(d: NodeDef) -> bytes:
    """A node definition record (``DF len body``), the inverse of :func:`tokens.parse_def`."""
    name, lname = d.name.encode(), d.long_name.encode()
    flags = (UNITS.index(d.unit) if d.unit in UNITS else 0) | (TYPES.index(d.type) << 4) | (0x200 if d.read_only else 0)
    body = struct.pack(">IIH", d.parent, d.hash, d.index) + bytes([len(name)]) + name + bytes([len(lname)]) + lname
    body += struct.pack(">H", flags)
    if d.type in ("linf", "logf"):
        body += struct.pack(">ffI", d.min, d.max, d.steps or 0)
    elif d.type == "int":
        body += struct.pack(">ii", int(d.min or 0), int(d.max or 0))
    elif d.type == "string":
        body += struct.pack(">H", d.max_len or 0)
    elif d.type in ("enum", "fenum"):
        items = d.items or []
        body += struct.pack(">H", len(items))
        for val, lng in items:
            lb = lng.encode()
            body += (bytes([len(val.encode())]) + val.encode()) if d.type == "enum" else struct.pack(">f", val)
            body += bytes([len(lb)]) + lb
    if len(body) < 0x10000:
        return b"\xdf" + struct.pack(">H", len(body)) + body
    return b"\xdf\x00\x00" + struct.pack(">I", len(body)) + body


def encode_value(d: NodeDef, v) -> bytes:
    if d.type in FLOAT_TYPES and isinstance(v, (int, float)) and not isinstance(v, bool):
        return T.enc_float(float(v))
    return T.enc_value(v)


class NativeConnection:
    def __init__(self, server: "NativeServer", reader, writer) -> None:
        self.server, self.reader, self.writer = server, reader, writer
        self.enc, self.dec, self.tok = Encoder(), Decoder(), T.StreamDecoder()
        self.cur: NodeDef | None = None  # None = root
        self.control_selected = False
        self.got_data = False
        self.ws_logged = 0
        self.ws = None  # FrameDecoder once the client upgraded to WebSocket
        self.peer = writer.get_extra_info("peername")

    def send(self, channel: int, data: bytes) -> None:
        if not self.writer.is_closing():
            out = self.enc.encode(channel, data)
            if self.ws is None:
                self.writer.write(out)
            else:  # the console sends WebSocket data in binary frames of at most 1400 bytes
                for i in range(0, len(out), WS_CHUNK):
                    self.writer.write(ws_frame(out[i:i + WS_CHUNK]))

    async def run(self) -> None:
        try:
            while True:
                data = await asyncio.wait_for(self.reader.read(65536), IDLE_TIMEOUT)
                if not data:
                    break
                if self.server.delay:
                    await asyncio.sleep(self.server.delay)
                if not self.got_data and data.startswith(b"GET "):
                    while b"\r\n\r\n" not in data:
                        more = await asyncio.wait_for(self.reader.read(65536), IDLE_TIMEOUT)
                        if not more:
                            return
                        data += more
                    head, _, data = data.partition(b"\r\n\r\n")
                    reply = handshake_response(head)
                    if reply is None:
                        self.writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                        return
                    self.writer.write(reply)
                    self.ws = FrameDecoder()
                    self.got_data = True
                    log.info("%s: websocket upgrade: %r", self.peer[0], head)
                if self.ws is not None:
                    data = self._unwrap(data)
                    if data is None:
                        return
                if not self.got_data:
                    self.got_data = True
                    log.info("%s: first bytes: %s", self.peer[0], data[:48].hex())
                for ch, run in self.dec.feed(data):
                    if ch == CH_CONTROL:
                        self.control_selected = True
                        for kind, val in self.tok.feed(run):
                            self.on_token(kind, val)
                    elif ch == CH_METERS:
                        self.server.meters.on_request(self.peer[0], self, run)
                    else:
                        log.info("%s: unhandled channel %d: %s", self.peer[0], ch, run[:64].hex())
                if self.dec.channel == CH_CONTROL:
                    self.control_selected = True
                await self.writer.drain()
        except (asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            self.writer.close()

    def _leaves(self, path: str):
        for k in self.server.state.schema.children(path):
            if k.is_node:
                yield from self._leaves(k.path)
            else:
                yield k

    def _unwrap(self, data: bytes) -> bytes | None:
        """Payload of the WebSocket frames in ``data``; ``None`` when the client closed."""
        out = bytearray()
        for op, payload in self.ws.feed(data):
            if self.ws_logged < 20:
                self.ws_logged += 1
                log.info("%s: ws frame op=%d len=%d %s", self.peer[0], op, len(payload), payload[:96].hex())
            if op in (OP_BIN, OP_TEXT, OP_CONT):
                out += payload
            elif op == OP_PING:
                self.writer.write(ws_frame(payload, OP_PONG))
            elif op == OP_CLOSE:
                self.writer.write(ws_frame(payload[:2], OP_CLOSE))
                return None
        return bytes(out)

    # ---- channel 1 ---------------------------------------------------------
    def child(self, pick) -> NodeDef | None:
        base = self.cur.path if self.cur else "/"
        kids = self.server.state.schema.children(base)
        return pick(kids)

    def on_token(self, kind: str, val) -> None:
        st = self.server.state
        if kind == T.ROOT:
            self.cur = None
        elif kind == T.UP:
            self.cur = st.schema.by_hash.get(self.cur.parent) if self.cur else None
        elif kind == T.HASH:
            self.cur = st.schema.by_hash.get(val)
            if self.cur is None:
                log.info("%s: unknown hash %08x", self.peer[0], val)
        elif kind == T.IDX:
            self.cur = self.child(lambda ks: next((k for k in ks if k.index == val), ks[val - 1] if 0 < val <= len(ks) else None)) or self.cur
        elif kind == T.NAME:
            self.cur = self.child(lambda ks: next((k for k in ks if k.name == val), None)) or self.cur
        elif kind == T.REQ:
            d = self.cur
            if d is not None and not d.is_node:
                self.send(CH_CONTROL, T.enc_hash(d.hash) + encode_value(d, st.values[d.path]) + b"\xde")
            else:
                # a node read returns every value below it, depth first (as the console does)
                out = bytearray()
                for leaf in self._leaves(d.path if d else "/"):
                    out += T.enc_hash(leaf.hash) + encode_value(leaf, st.values[leaf.path])
                self.send(CH_CONTROL, bytes(out) + b"\xde")
        elif kind == T.DEFREQ:
            base = self.cur.path if self.cur else "/"
            body = b"".join(encode_def(k) for k in st.schema.children(base))
            self.send(CH_CONTROL, body + b"\xde")
        elif kind in T.VALUE_KINDS:
            self.write(val, raw=(kind == T.RAW))
        elif kind == T.CLICK and self.cur is not None:
            self._guard(lambda: st.toggle(self.cur.path, self))
        elif kind == T.STEP and self.cur is not None:
            self._guard(lambda: st.step(self.cur.path, val, self))

    def write(self, val, raw: bool) -> None:
        d = self.cur
        if d is None or d.is_node:
            return
        st = self.server.state
        if raw:
            val = st.from_raw(d, val)
        self._guard(lambda: st.set(d.path, val, self))

    @staticmethod
    def _guard(fn) -> None:
        try:
            fn()
        except (ReadOnlyError, ValueError, TypeError) as e:
            log.debug("write ignored: %s", e)  # the console ignores invalid writes silently


class NativeServer:
    def __init__(self, state, meters, host: str = "0.0.0.0", port: int = 2222) -> None:
        self.state, self.meters = state, meters
        self.host, self.port = host, port
        self.conns: set[NativeConnection] = set()
        self.delay = 0.0  # fault injection: seconds added before handling each read
        self.server = None
        state.listeners.append(self._on_change)

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._accept, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for c in list(self.conns):
            c.writer.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _accept(self, reader, writer) -> None:
        if len(self.conns) >= MAX_CLIENTS:
            writer.close()
            return
        c = NativeConnection(self, reader, writer)
        self.conns.add(c)
        log.info("client connected: %s (%d open)", c.peer, len(self.conns))
        try:
            await c.run()
        finally:
            self.conns.discard(c)
            log.info("client gone: %s", c.peer)

    def drop_clients(self) -> None:
        for c in list(self.conns):
            c.writer.close()

    def _on_change(self, d: NodeDef, v, source) -> None:
        msg = T.enc_hash(d.hash) + encode_value(d, v)
        for c in self.conns:
            if c is not source and c.control_selected:
                c.send(CH_CONTROL, msg)
