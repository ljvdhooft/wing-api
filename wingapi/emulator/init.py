"""Initialized start states for the emulator.

The console's init values aren't published, so :func:`initialized` derives
them from a snapshot:

* every name and tag (``name``, ``tags``, ``$name``) becomes empty; other
  strings (system info, safe masks) keep their values;
* a parameter that exists many times (``/ch/*/eq/1f``, ``/io/in/*/*/mute``) takes
  the value most instances share, which in a normal show is the untouched
  default; parameters whose instances mostly differ (routing such as
  ``/ch/*/in/conn/in``) keep their per-instance values;
* solo, mute and fader states are cleared (solo off, unmuted, faders at -oo);
* read-only mirrors are recomputed by the rules.

For exact init values, load a show file saved from an initialized console
with :func:`apply_show_file` (WING ``.snap``/``.show`` JSON).
"""
from __future__ import annotations

import collections
import json
import re
from pathlib import Path

from ..core.schema import NodeDef
from .state import State

_NUM = re.compile(r"/\d+(?=/|$)")


USER_STRINGS = frozenset({"name", "tags", "$name", "namesession"})


def _group(path: str) -> str:
    return _NUM.sub("/#", path)


def initialized(base: State) -> State:
    st = State(base.schema, base.values, base.info, base.curve)
    groups: dict[str, list[NodeDef]] = collections.defaultdict(list)
    for d in st.schema.by_path.values():
        if not d.is_node:
            # plugin parameters change type with the selected model, so group by type too
            groups[(_group(d.path), d.type, len(d.items or []))].append(d)
    for members in groups.values():
        t = members[0].type
        if t == "string":
            if members[0].key in USER_STRINGS:
                for d in members:
                    st.values[d.path] = ""
            continue
        if len(members) < 4:
            continue  # one-off settings keep the snapshot's value
        vals = [st.values[d.path] for d in members]
        common, n = collections.Counter(map(repr, vals)).most_common(1)[0]
        if n * 2 < len(members):
            continue  # values mostly differ per instance: index-dependent, keep them
        value = vals[[repr(v) for v in vals].index(common)]
        for d in members:
            st.values[d.path] = value
    for d in st.schema.by_path.values():
        if d.is_node:
            continue
        if d.key in ("$solo", "$sololed", "mute", "$mute", "$presolo") and d.type == "int":
            st.values[d.path] = int(d.min or 0)
        elif d.type == "fader":
            st.values[d.path] = -144.0
    st.values["/$stat/solo"] = 0
    for strip in st.rules.linked:
        st.rules.refresh_identity(strip)
    return st


def _flatten(obj, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _flatten(v, f"{prefix}/{k}")
    else:
        yield prefix, obj


def apply_show_file(st: State, file: str | Path) -> int:
    """Overlay values from a WING show/snapshot JSON file; returns how many parameters were set.

    The values may sit at the top level or under ``ae_data`` / ``ce_data``.
    """
    data = json.loads(Path(file).read_text())
    roots = [data[k] for k in ("ae_data", "ce_data") if isinstance(data.get(k), dict)] or [data]
    count = 0
    for root in roots:
        for path, value in _flatten(root):
            d = st.schema.get(path)
            if d is None or d.is_node:
                continue
            st.values[d.path] = value
            count += 1
    for strip in st.rules.linked:
        st.rules.refresh_identity(strip)
    return count
