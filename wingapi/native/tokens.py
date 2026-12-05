"""Token codec for the native control channel, and the node definition parser.

Multi-byte values are big endian. See the token table in the plan or in
"WING Remote Protocols", chapter "WING native / binary data interface".
"""
from __future__ import annotations

import struct

from ..core.schema import TYPES, UNITS, NodeDef

# token kinds produced by the decoder
INT, IDX, STR, NAME, FLOAT, RAW, HASH, CLICK, STEP, ROOT, UP, REQ, DEFREQ, END, DEF, UNKNOWN = (
    "int", "idx", "str", "name", "float", "raw", "hash", "click", "step",
    "root", "up", "req", "defreq", "end", "def", "unknown",
)
VALUE_KINDS = frozenset({INT, STR, FLOAT, RAW})

T_EMPTY_STR, T_STR8, T_IDX16, T_INT16, T_INT32, T_FLOAT, T_RAW = 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6
T_HASH, T_CLICK, T_STEP, T_ROOT, T_UP, T_REQ, T_DEFREQ, T_END, T_DEF = 0xD7, 0xD8, 0xD9, 0xDA, 0xDB, 0xDC, 0xDD, 0xDE, 0xDF


# ---- encoding -----------------------------------------------------------
def enc_hash(h: int) -> bytes:
    return bytes((T_HASH,)) + struct.pack(">I", h)


def enc_int(v: int) -> bytes:
    if 0 <= v <= 0x3F:
        return bytes((v,))
    if -0x8000 <= v <= 0x7FFF:
        return bytes((T_INT16,)) + struct.pack(">h", v)
    return bytes((T_INT32,)) + struct.pack(">i", v)


def enc_float(v: float) -> bytes:
    return bytes((T_FLOAT,)) + struct.pack(">f", v)


def enc_raw(v: float) -> bytes:
    return bytes((T_RAW,)) + struct.pack(">f", v)


def enc_str(s: str) -> bytes:
    b = s.encode()
    if not b:
        return bytes((T_EMPTY_STR,))
    if len(b) <= 64:
        return bytes((0x7F + len(b),)) + b
    if len(b) <= 256:
        return bytes((T_STR8, len(b) - 1)) + b
    raise ValueError("string longer than 256 bytes")


def enc_value(v, as_float: bool = False) -> bytes:
    if as_float:
        return enc_float(float(v))
    if isinstance(v, bool):
        return enc_int(int(v))
    if isinstance(v, int):
        return enc_int(v)
    if isinstance(v, float):
        return enc_float(v)
    if isinstance(v, str):
        return enc_str(v)
    raise TypeError(f"cannot encode {type(v).__name__}")


def get_request(h: int) -> bytes:
    return enc_hash(h) + bytes((T_REQ,))


def def_request(h: int | None) -> bytes:
    """Request the definitions of a node's children (``None`` = root)."""
    return bytes((T_ROOT,)) + (enc_hash(h) if h is not None else b"") + bytes((T_DEFREQ,))


# ---- decoding -----------------------------------------------------------
def decode_one(b: bytes | bytearray, i: int):
    """Decode the token at ``b[i]``. Returns ``(kind, value, next_i)`` or ``None`` if incomplete."""
    n = len(b)
    if i >= n:
        return None
    t = b[i]
    i += 1

    def need(k: int) -> bool:
        return i + k <= n

    if t <= 0x3F:
        return INT, t, i
    if t <= 0x7F:
        return IDX, t - 0x3F, i
    if t <= 0xBF:
        k = t - 0x7F
        return (STR, bytes(b[i:i + k]).decode(errors="replace"), i + k) if need(k) else None
    if t <= 0xCF:
        k = t - 0xBF
        return (NAME, bytes(b[i:i + k]).decode(errors="replace"), i + k) if need(k) else None
    if t == T_EMPTY_STR:
        return STR, "", i
    if t == T_STR8:
        if not need(1):
            return None
        k = b[i] + 1
        return (STR, bytes(b[i + 1:i + 1 + k]).decode(errors="replace"), i + 1 + k) if need(1 + k) else None
    if t in (T_IDX16, T_INT16):
        if not need(2):
            return None
        if t == T_IDX16:
            return IDX, struct.unpack_from(">H", b, i)[0] + 1, i + 2
        return INT, struct.unpack_from(">h", b, i)[0], i + 2
    if t in (T_INT32, T_FLOAT, T_RAW, T_HASH):
        if not need(4):
            return None
        fmt, kind = {T_INT32: (">i", INT), T_FLOAT: (">f", FLOAT), T_RAW: (">f", RAW), T_HASH: (">I", HASH)}[t]
        return kind, struct.unpack_from(fmt, b, i)[0], i + 4
    if t == T_CLICK:
        return CLICK, None, i
    if t == T_STEP:
        return (STEP, struct.unpack_from(">b", b, i)[0], i + 1) if need(1) else None
    if t in (T_ROOT, T_UP, T_REQ, T_DEFREQ, T_END):
        return {T_ROOT: ROOT, T_UP: UP, T_REQ: REQ, T_DEFREQ: DEFREQ, T_END: END}[t], None, i
    if t == T_DEF:
        if not need(2):
            return None
        k = struct.unpack_from(">H", b, i)[0]
        j = i + 2
        if k == 0:
            if not need(6):
                return None
            k = struct.unpack_from(">I", b, j)[0]
            j += 4
        if j + k > n:
            return None
        return DEF, parse_def(bytes(b[j:j + k])), j + k
    return UNKNOWN, t, i


class StreamDecoder:
    """Incremental decoder: feed bytes, get complete tokens; partial tokens are kept."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[tuple[str, object]]:
        self._buf += data
        out, i = [], 0
        while True:
            r = decode_one(self._buf, i)
            if r is None:
                break
            out.append(r[:2])
            i = r[2]
        del self._buf[:i]
        return out


def decode(data: bytes) -> list[tuple[str, object]]:
    return StreamDecoder().feed(data)


def parse_def(d: bytes) -> NodeDef:
    """Parse the body of a node definition record (after ``DF len``)."""
    parent, h, idx = struct.unpack_from(">IIH", d, 0)
    p = 10
    k = d[p]; name = d[p + 1:p + 1 + k].decode(errors="replace"); p += 1 + k
    k = d[p]; long_name = d[p + 1:p + 1 + k].decode(errors="replace"); p += 1 + k
    flags = struct.unpack_from(">H", d, p)[0]; p += 2
    ti, ui = (flags >> 4) & 0xF, flags & 0xF
    nd = NodeDef(
        hash=h, parent=parent, index=idx, name=name, long_name=long_name,
        type=TYPES[ti] if ti < len(TYPES) else f"type{ti}",
        unit=UNITS[ui] if ui < len(UNITS) else f"unit{ui}",
        read_only=bool(flags & 0x200),
    )
    t = nd.type
    if t in ("linf", "logf"):
        nd.min, nd.max, nd.steps = struct.unpack_from(">ffI", d, p)
    elif t == "int":
        nd.min, nd.max = struct.unpack_from(">ii", d, p)
    elif t == "string":
        nd.max_len = struct.unpack_from(">H", d, p)[0]
    elif t in ("enum", "fenum"):
        cnt = struct.unpack_from(">H", d, p)[0]; p += 2
        items = []
        for _ in range(cnt):
            if t == "enum":
                k = d[p]; val = d[p + 1:p + 1 + k].decode(errors="replace"); p += 1 + k
            else:
                val = struct.unpack_from(">f", d, p)[0]; p += 4
            k = d[p]; lng = d[p + 1:p + 1 + k].decode(errors="replace"); p += 1 + k
            items.append([val, lng])
        nd.items = items
    return nd
