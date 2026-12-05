"""Linked parameters: the read-only values the console derives from others.

Each rule was recorded on a WING Compact (firmware 3.1-0); the recordings are
in ``reference/console-links*-3.1-0.json`` and replayed by the tests.

* ``$fdr`` and ``$mute`` follow ``fdr`` and ``mute``.
* ``$name``, ``$col`` and ``$icon`` of a strip with a custom link (``clink``,
  channels and aux inputs) follow the connected source (``/io/in/<grp>/<in>``)
  while ``clink`` is 1, and the strip's own values while it is 0. Strips
  without ``clink`` follow their own values.
* ``$sololed`` follows ``$solo``; ``/$stat/solo`` is 1 while any strip is
  soloed. Remote solo writes don't clear other solos, even with exclusive
  solo enabled.

Not modelled: DCA and mute-group offsets in ``$fdr``/``$mute``, the monitor
dim level (``/cfg/mon/*/$lvlact``) on solo, stereo links.
"""
from __future__ import annotations

from ..core.schema import NodeDef

SIMPLE = {"fdr": "$fdr", "mute": "$mute"}
IDENTITY = ("name", "col", "icon")


class Rules:
    def __init__(self, state) -> None:
        self.state = state
        sch = state.schema
        # strips with a custom link to their input source
        self.linked = [p.rsplit("/", 1)[0] for p in sch.by_path if p.endswith("/clink")
                       and sch.get(p.rsplit("/", 1)[0] + "/in/conn/grp")]
        # strip-level solo switches (those with a solo LED next to them)
        self.solos = [p for p in sch.by_path if p.endswith("/$solo") and sch.get(p[:-5] + "$sololed")]

    # ---- helpers -------------------------------------------------------
    def _derive(self, path: str, value) -> None:
        d = self.state.schema.get(path)
        if d is not None and self.state.values.get(path) != value:
            self.state._store(d, value, None)  # derived values go to every client

    def source_of(self, strip: str) -> str | None:
        v = self.state.values
        grp, idx = v.get(f"{strip}/in/conn/grp"), v.get(f"{strip}/in/conn/in")
        src = f"/io/in/{grp}/{idx}"
        return src if grp not in (None, "OFF") and self.state.schema.get(src) else None

    def refresh_identity(self, strip: str) -> None:
        v = self.state.values
        src = self.source_of(strip) if v.get(f"{strip}/clink") == 1 else None
        base = src or strip
        for k in IDENTITY:
            if f"{base}/{k}" in v:
                self._derive(f"{strip}/${k}", v[f"{base}/{k}"])

    # ---- entry point -------------------------------------------------------
    def after_set(self, d: NodeDef, value) -> None:
        path, key = d.path, d.key
        parent = path.rsplit("/", 1)[0]
        if key in SIMPLE:
            self._derive(f"{parent}/{SIMPLE[key]}", value)
        elif key == "$solo" and path in self.solos:
            self._derive(f"{parent}/$sololed", value)
            v = self.state.values
            self._derive("/$stat/solo", int(any(v.get(p) for p in self.solos)))
        elif key in IDENTITY or key == "clink":
            if path.startswith("/io/in/"):
                for strip in self.linked:
                    if self.source_of(strip) == parent and self.state.values.get(f"{strip}/clink") == 1:
                        self.refresh_identity(strip)
            elif parent in self.linked:
                self.refresh_identity(parent)
            elif key != "clink":
                self._derive(f"{parent}/${key}", value)
        elif path.endswith("/in/conn/grp") or path.endswith("/in/conn/in"):
            strip = path.rsplit("/", 3)[0]
            if strip in self.linked:
                self.refresh_identity(strip)
