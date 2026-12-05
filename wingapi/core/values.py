"""Value checks and conversion for writes, driven by a node's definition."""
from __future__ import annotations

from .schema import FLOAT_TYPES, NodeDef


class ReadOnlyError(PermissionError):
    """Raised on a write to a read-only node, or by a client opened with ``read_only=True``."""


def coerce(d: NodeDef | None, value):
    """Return ``value`` converted to the Python type the node expects, or raise ``ValueError``.

    Without a definition the value is passed through unchanged.
    """
    if d is None:
        return value
    if d.read_only:
        raise ReadOnlyError(f"{d.path} is read-only")
    t = d.type
    if t == "node":
        raise ValueError(f"{d.path} is a node, not a parameter")
    if t in ("linf", "logf", "fader"):
        v = float(value)
        if d.min is not None and d.max is not None and not d.min <= v <= d.max:
            raise ValueError(f"{d.path}: {v} outside {d.min}..{d.max}")
        return v
    if t == "fenum":
        v = float(value)
        allowed = [i[0] for i in d.items or []]
        if allowed and not any(abs(v - a) < 1e-6 for a in allowed):
            raise ValueError(f"{d.path}: {v} not one of {allowed}")
        return v
    if t == "int":
        v = int(value)
        if d.min is not None and d.max is not None and not d.min <= v <= d.max:
            raise ValueError(f"{d.path}: {v} outside {d.min}..{d.max}")
        return v
    if t == "enum":
        names = [i[0] for i in d.items or []]
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < len(names) and str(value) not in names:
            return names[value]
        v = str(value)
        if names and v not in names:
            raise ValueError(f"{d.path}: {v!r} not one of {names}")
        return v
    if t == "string":
        v = str(value)
        if d.max_len is not None and len(v.encode()) > d.max_len:
            raise ValueError(f"{d.path}: longer than {d.max_len} bytes")
        return v
    return value


def is_float(d: NodeDef | None) -> bool:
    return d is not None and d.type in FLOAT_TYPES
