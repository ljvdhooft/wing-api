"""Minimal WebSocket server side (RFC 6455) for the native protocol.

The console accepts an HTTP upgrade on its native port (2222) and then carries
the same native byte stream in binary frames; apps such as WING-Q and WING
Copilot connect this way.
"""
from __future__ import annotations

import base64
import hashlib
import struct

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


def handshake_response(request: bytes) -> bytes | None:
    """The ``101 Switching Protocols`` reply for an upgrade request, or ``None`` if it isn't one."""
    headers = {}
    for line in request.split(b"\r\n")[1:]:
        k, _, v = line.partition(b":")
        headers[k.strip().lower()] = v.strip()
    key = headers.get(b"sec-websocket-key")
    if not key:
        return None
    accept = base64.b64encode(hashlib.sha1(key + GUID).digest())
    return (b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")


def frame(payload: bytes, opcode: int = OP_BIN) -> bytes:
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([n])
    elif n < 0x10000:
        head += bytes([126]) + struct.pack(">H", n)
    else:
        head += bytes([127]) + struct.pack(">Q", n)
    return head + payload


class FrameDecoder:
    """Feed raw bytes, get ``(opcode, payload)`` for each complete frame (unmasked)."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        self.buf += data
        out = []
        while len(self.buf) >= 2:
            b0, b1 = self.buf[0], self.buf[1]
            n, i = b1 & 0x7F, 2
            if n == 126:
                if len(self.buf) < 4:
                    break
                n, i = struct.unpack_from(">H", self.buf, 2)[0], 4
            elif n == 127:
                if len(self.buf) < 10:
                    break
                n, i = struct.unpack_from(">Q", self.buf, 2)[0], 10
            masked = b1 & 0x80
            mask = bytes(self.buf[i:i + 4]) if masked else b""
            i += 4 if masked else 0
            if len(self.buf) < i + n:
                break
            payload = bytes(self.buf[i:i + n])
            if masked:
                payload = bytes(b ^ mask[k % 4] for k, b in enumerate(payload))
            del self.buf[:i + n]
            out.append((b0 & 0x0F, payload))
        return out
