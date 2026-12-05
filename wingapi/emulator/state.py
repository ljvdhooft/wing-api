"""The emulator's own console state: the node tree, current values and change fan-out."""
from __future__ import annotations

import bisect
import math
from typing import Any, Callable

from ..core.schema import FLOAT_TYPES, NodeDef, Schema, normalize
from ..core.values import ReadOnlyError, coerce
from . import snapshot as snap_mod

# Approximate WING fader law, used when a snapshot has no measured curve.
DEFAULT_CURVE = [[0.0, -144.0], [0.1, -54.0], [0.2, -38.0], [0.3, -26.0], [0.4, -18.0], [0.5, -10.0],
                 [0.6, -6.0], [0.7, -2.0], [0.8, 2.0], [0.9, 6.0], [1.0, 10.0]]

# A write to the key also updates these read-only mirrors (seen on the console).
MIRRORS = {"fdr": "$fdr", "mute": "$mute", "name": "$name", "col": "$col", "icon": "$icon"}

Listener = Callable[[NodeDef, Any, Any], None]  # (definition, value, source)


class State:
    def __init__(self, schema: Schema, values: dict[str, Any], info: dict, fader_curve=None) -> None:
        self.schema = schema
        self.values = dict(values)
        self.info = dict(info)
        self.curve = fader_curve or DEFAULT_CURVE
        self._raws = [p[0] for p in self.curve]
        self._dbs = [p[1] for p in self.curve]
        self.listeners: list[Listener] = []
        for d in schema.by_path.values():  # fill anything the snapshot missed
            if not d.is_node and d.path not in self.values:
                self.values[d.path] = self.default(d)

    @classmethod
    def from_snapshot(cls, file) -> "State":
        s = snap_mod.load(file)
        return cls(snap_mod.schema_of(s), s["values"], s["info"], s.get("fader_curve"))

    def to_snapshot(self) -> dict:
        return {"info": self.info, "schema": [d.to_json() for d in self.schema.by_path.values()],
                "values": self.values, "fader_curve": self.curve}

    @property
    def info_text(self) -> str:
        i = self.info
        return ",".join(["WING", i.get("ip", "127.0.0.1"), i.get("name", "WING-EMU"), i.get("model", "wing-compact"),
                         i.get("serial", "EMULATOR"), i.get("firmware", self.schema.firmware)])

    @staticmethod
    def default(d: NodeDef):
        if d.type in FLOAT_TYPES:
            return float(d.min) if d.min is not None else (-144.0 if d.type == "fader" else 0.0)
        if d.type == "int":
            return int(d.min or 0)
        if d.type == "enum":
            return d.items[0][0] if d.items else ""
        return ""

    # ---- reading ---------------------------------------------------------
    def get(self, path: str):
        return self.values[normalize(path)]

    def raw(self, d: NodeDef, v=None) -> float:
        """Position 0..1 of a value, as OSC reports it."""
        v = self.values[d.path] if v is None else v
        if d.type == "fader":
            return _interp(v, self._dbs, self._raws)
        if d.type == "linf" and d.max != d.min:
            return (v - d.min) / (d.max - d.min)
        if d.type == "logf" and d.min and d.max and v > 0:
            return math.log(v / d.min) / math.log(d.max / d.min)
        if d.type == "int" and d.max not in (None, d.min):
            return (v - (d.min or 0)) / (d.max - (d.min or 0))
        if d.type in ("enum", "fenum") and d.items and len(d.items) > 1:
            return self.item_index(d, v) / (len(d.items) - 1)
        return 0.0

    def from_raw(self, d: NodeDef, r: float):
        r = min(1.0, max(0.0, r))
        if d.type == "fader":
            return round(_interp(r, self._raws, self._dbs), 1)
        if d.type == "linf":
            return d.min + r * (d.max - d.min)
        if d.type == "logf":
            return d.min * (d.max / d.min) ** r
        if d.type == "int":
            return round((d.min or 0) + r * (d.max - (d.min or 0)))
        if d.type in ("enum", "fenum") and d.items:
            return d.items[round(r * (len(d.items) - 1))][0]
        return self.values[d.path]

    @staticmethod
    def item_index(d: NodeDef, v) -> int:
        for i, it in enumerate(d.items or []):
            if it[0] == v or (isinstance(v, float) and abs(it[0] - v) < 1e-6):
                return i
        return 0

    def text(self, d: NodeDef, v=None) -> str:
        """Value as the console prints it in OSC replies."""
        v = self.values[d.path] if v is None else v
        if d.type == "fader":
            return "-oo" if v <= -144 else f"{v:.1f}"
        if d.type == "linf":
            step = (d.max - d.min) / max(1, (d.steps or 2) - 1)
            dec = 0 if step >= 1 else 1 if step >= 0.1 else 2
            return f"{v:.{dec}f}"
        if d.type in ("logf", "fenum"):
            return f"{v:.1f}" if abs(v) >= 100 else f"{v:.2f}"
        return str(v)

    # ---- writing ---------------------------------------------------------
    def set(self, path: str, value, source=None, check_read_only: bool = True) -> Any:
        """Validate and store a value, update mirrors, notify listeners. Returns the stored value."""
        d = self.schema[path]
        if d.read_only and check_read_only:
            raise ReadOnlyError(f"{d.path} is read-only")
        v = coerce(_writable(d), value)
        if d.type == "fader":
            v = max(-144.0, min(10.0, v))
        self._store(d, v, source)
        mirror = MIRRORS.get(d.key)
        if mirror:
            md = self.schema.get(d.path.rsplit("/", 1)[0] + "/" + mirror)
            if md is not None:
                self._store(md, v, None)  # mirrors go to everyone, the writer included
        return v

    def _store(self, d: NodeDef, v, source) -> None:
        self.values[d.path] = v
        for cb in list(self.listeners):
            cb(d, v, source)

    def toggle(self, path: str, source=None):
        d = self.schema[path]
        cur = self.values[d.path]
        if d.type == "int":
            return self.set(path, d.min if cur != d.min else d.max, source)
        if d.type == "enum" and d.items:
            return self.set(path, d.items[(self.item_index(d, cur) + 1) % len(d.items)][0], source)
        return cur

    def step(self, path: str, n: int, source=None):
        d = self.schema[path]
        cur = self.values[d.path]
        if d.type == "int":
            return self.set(path, max(d.min, min(d.max, cur + n)), source)
        if d.type in ("enum", "fenum") and d.items:
            i = max(0, min(len(d.items) - 1, self.item_index(d, cur) + n))
            return self.set(path, d.items[i][0], source)
        if d.type in ("linf", "logf", "fader"):
            r = self.raw(d) + n / max(1, (d.steps or 200) - 1)
            return self.set(path, self.from_raw(d, r), source)
        return cur


def _writable(d: NodeDef) -> NodeDef:
    if not d.read_only:
        return d
    from dataclasses import replace
    return replace(d, read_only=False)


def _interp(x: float, xs: list[float], ys: list[float]) -> float:
    if xs[0] > xs[-1]:
        xs, ys = xs[::-1], ys[::-1]
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect.bisect_right(xs, x)
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 != x0 else y0
