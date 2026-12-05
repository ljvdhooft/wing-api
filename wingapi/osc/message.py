"""OSC 1.0 message and bundle codec, plus address pattern matching.

Supported argument types: ``i`` int32, ``f`` float32, ``s`` string, ``b`` blob
(core OSC 1.0), and the common extensions ``h`` int64, ``d`` double, ``t``
time tag, ``c`` char, ``T``/``F`` booleans, ``N`` nil, ``I`` impulse.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Union

IMMEDIATE = 1  # time tag meaning "now"


@dataclass(frozen=True)
class Arg:
    """An argument with an explicit type tag, e.g. ``Arg("d", 0.5)`` or ``Arg("I")``."""

    tag: str
    value: Any = None


@dataclass
class Message:
    address: str
    args: list = field(default_factory=list)
    tags: str = ""  # type tags as received (without the comma); filled by decode

    def __iter__(self):
        return iter(self.args)


@dataclass
class Bundle:
    elements: list = field(default_factory=list)  # Messages and Bundles
    timetag: int = IMMEDIATE

    def messages(self):
        """All messages in this bundle and nested bundles, in order."""
        for e in self.elements:
            yield from (e.messages() if isinstance(e, Bundle) else (e,))


Packet = Union[Message, Bundle]


class OscError(ValueError):
    pass


# ---- encoding -----------------------------------------------------------
def _pad(b: bytes) -> bytes:
    return b + b"\0" * (4 - len(b) % 4)


def _blob(b: bytes) -> bytes:
    return struct.pack(">i", len(b)) + b + b"\0" * (-len(b) % 4)


def _encode_arg(a) -> tuple[str, bytes]:
    if isinstance(a, Arg):
        t, v = a.tag, a.value
    elif a is True or a is False:
        return ("T" if a else "F"), b""
    elif a is None:
        return "N", b""
    elif isinstance(a, int):
        t, v = ("i" if -2**31 <= a < 2**31 else "h"), a
    elif isinstance(a, float):
        t, v = "f", a
    elif isinstance(a, str):
        t, v = "s", a
    elif isinstance(a, (bytes, bytearray, memoryview)):
        t, v = "b", bytes(a)
    else:
        raise OscError(f"cannot encode {type(a).__name__}")
    if t == "i":
        return t, struct.pack(">i", v)
    if t == "f":
        return t, struct.pack(">f", v)
    if t == "s":
        return t, _pad(v.encode())
    if t == "b":
        return t, _blob(v)
    if t == "h":
        return t, struct.pack(">q", v)
    if t == "d":
        return t, struct.pack(">d", v)
    if t == "t":
        return t, struct.pack(">Q", v)
    if t == "c":
        return t, struct.pack(">I", ord(v))
    if t in "TFNI":
        return t, b""
    raise OscError(f"unsupported type tag {t!r}")


def encode(packet: Packet | str, *args) -> bytes:
    """Encode a packet. Shortcut: ``encode("/ch/1/fdr", -10.0)``."""
    if isinstance(packet, str):
        packet = Message(packet, list(args))
    if isinstance(packet, Bundle):
        out = b"#bundle\0" + struct.pack(">Q", packet.timetag)
        for e in packet.elements:
            b = encode(e)
            out += struct.pack(">i", len(b)) + b
        return out
    if not packet.address.startswith("/"):
        raise OscError(f"address must start with '/': {packet.address!r}")
    tags, data = [], []
    for a in packet.args:
        t, b = _encode_arg(a)
        tags.append(t)
        data.append(b)
    return _pad(packet.address.encode()) + _pad(("," + "".join(tags)).encode()) + b"".join(data)


# ---- decoding -----------------------------------------------------------
def _read_str(b: bytes, i: int) -> tuple[str, int]:
    end = b.find(b"\0", i)
    if end < 0:
        raise OscError("unterminated string")
    return b[i:end].decode(errors="replace"), (end + 4) & ~3


def decode(data: bytes) -> Packet:
    if data.startswith(b"#bundle\0"):
        if len(data) < 16:
            raise OscError("short bundle")
        tt = struct.unpack_from(">Q", data, 8)[0]
        i, els = 16, []
        while i < len(data):
            n = struct.unpack_from(">i", data, i)[0]
            els.append(decode(data[i + 4:i + 4 + n]))
            i += 4 + n
        return Bundle(els, tt)
    address, i = _read_str(data, 0)
    if i >= len(data) or data[i:i + 1] != b",":
        # old implementations may omit the type tag string
        return Message(address, [data[i:]] if i < len(data) else [], "")
    tags, i = _read_str(data, i)
    tags = tags[1:]
    args = []
    for t in tags:
        if t == "i":
            args.append(struct.unpack_from(">i", data, i)[0]); i += 4
        elif t == "f":
            args.append(struct.unpack_from(">f", data, i)[0]); i += 4
        elif t in "sS":
            s, i = _read_str(data, i); args.append(s)
        elif t == "b":
            n = struct.unpack_from(">i", data, i)[0]
            args.append(data[i + 4:i + 4 + n]); i += 4 + n + (-n % 4)
        elif t == "h":
            args.append(struct.unpack_from(">q", data, i)[0]); i += 8
        elif t == "d":
            args.append(struct.unpack_from(">d", data, i)[0]); i += 8
        elif t == "t":
            args.append(struct.unpack_from(">Q", data, i)[0]); i += 8
        elif t in "cr":
            v = struct.unpack_from(">I", data, i)[0]; i += 4
            args.append(chr(v) if t == "c" else v)
        elif t == "m":
            args.append(data[i:i + 4]); i += 4
        elif t in "TF":
            args.append(t == "T")
        elif t in "NI":
            args.append(None)
        else:
            raise OscError(f"unknown type tag {t!r}")
    return Message(address, args, tags)


# ---- address patterns -----------------------------------------------------
@lru_cache(maxsize=1024)
def _pattern_re(pattern: str) -> re.Pattern:
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pattern.index("]", i)
            body = pattern[i + 1:j]
            neg = body.startswith("!")
            body = body[1:] if neg else body
            out.append("[" + ("^" if neg else "") + body.replace("\\", "\\\\") + "]")
            i = j
        elif c == "{":
            j = pattern.index("}", i)
            out.append("(?:" + "|".join(re.escape(p) for p in pattern[i + 1:j].split(",")) + ")")
            i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out) + r"\Z")


def match(pattern: str, address: str) -> bool:
    """OSC 1.0 pattern match: ``?``, ``*``, ``[a-z]``, ``[!0-9]``, ``{foo,bar}`` (none cross ``/``)."""
    if pattern == address:
        return True
    try:
        return bool(_pattern_re(pattern).match(address))
    except (ValueError, re.error):
        return False
