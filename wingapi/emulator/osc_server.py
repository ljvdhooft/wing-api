"""OSC server (UDP 2223), backed by :class:`State`, mimicking the console's replies."""
from __future__ import annotations

import logging
import re
import time

from ..core.schema import FLOAT_TYPES, NodeDef, normalize
from ..core.values import ReadOnlyError
from ..osc import Arg, Message, open_server
from .native_server import encode_value
from ..native import tokens as T

log = logging.getLogger(__name__)

SUB_RE = re.compile(r"^/(?:%(\d+)/)?\*([sSb])$")
SUB_TTL = 10.0


class OscServer:
    def __init__(self, state, host: str = "0.0.0.0", port: int = 2223) -> None:
        self.state, self.host, self.port = state, host, port
        self.ep = None
        self._seen: set = set()
        self.sub: tuple[tuple[str, int], str, float] | None = None  # (address, mode, expiry)
        state.listeners.append(self._on_change)

    async def start(self) -> None:
        self.ep = await open_server(self.port, self.host)
        self.port = self.ep.local_address[1]
        self.ep.set_default_handler(self._on_message)

    async def stop(self) -> None:
        if self.ep:
            self.ep.close()

    # ---- requests ------------------------------------------------------------
    def _on_message(self, m: Message, addr) -> None:
        key = (addr[0], m.address if not m.args else m.address + " <set>")
        if key not in self._seen:
            self._seen.add(key)
            log.info("%s: osc %s %s %r", addr[0], m.address, m.tags, m.args[:3])
        st = self.state
        if m.address == "/?":
            self.ep.send("/*", st.info_text, to=addr)
            return
        sm = SUB_RE.match(m.address)
        if sm:
            dest = (addr[0], int(sm.group(1))) if sm.group(1) else addr
            self.sub = (dest, sm.group(2), time.monotonic() + SUB_TTL)
            return
        path = normalize(m.address)
        if path == "/":
            self.ep.send("/", *[d.key for d in st.schema.children("/")], to=addr)
            return
        d = st.schema.get(path)
        if d is None:
            return
        if d.is_node:
            self.ep.send(path, *[k.key for k in st.schema.children(path)], to=addr)
            return
        if not m.args:
            self.ep.send(self.reply(d, path), to=addr)
            return
        try:
            st.set(path, self.parse(d, m.args[0]), self)
        except (ReadOnlyError, ValueError, TypeError) as e:
            log.debug("OSC write ignored: %s", e)

    def reply(self, d: NodeDef, path: str) -> Message:
        st, v = self.state, self.state.values[d.path]
        if d.type in ("string", "enum"):
            return Message(path, [str(v)])
        if d.type == "int":
            return Message(path, [str(v), float(st.raw(d)), v - int(d.min or 0)])
        return Message(path, [st.text(d), float(st.raw(d)), Arg("f", float(v))])

    @staticmethod
    def parse(d: NodeDef, a):
        if isinstance(a, str):
            if d.type in FLOAT_TYPES:
                return -144.0 if a == "-oo" else float(a)
            if d.type == "int":
                return int(float(a))
            return a
        if d.type == "enum" and isinstance(a, (int, float)):
            return int(a)  # coerce maps an index to the item
        return a

    # ---- events ----------------------------------------------------------------
    def _on_change(self, d: NodeDef, v, source) -> None:
        if self.sub is None or source is self:  # OSC-made changes aren't sent to the subscriber
            return
        dest, mode, expiry = self.sub
        if time.monotonic() > expiry:
            self.sub = None
            return
        st = self.state
        if mode == "b":
            self.ep.send("/", T.enc_hash(d.hash) + encode_value(d, v), to=dest)
        elif mode == "s":
            self.ep.send(self.reply(d, d.path), to=dest)
        elif d.type == "int":
            self.ep.send(d.path, Arg("i", v - int(d.min or 0)), to=dest)
        elif d.type == "enum":
            self.ep.send(d.path, Arg("i", st.item_index(d, v)), to=dest)
        elif d.type == "string":
            self.ep.send(d.path, str(v), to=dest)
        else:
            self.ep.send(d.path, Arg("f", float(v)), to=dest)
