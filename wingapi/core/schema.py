"""Parameter schema: node definitions and the path <-> hash index.

The WING addresses every node by a 32-bit hash (native protocol) and by a
path such as ``/ch/1/fdr`` (OSC). A :class:`Schema` maps between the two and
holds each node's definition (type, unit, range, enum items, read-only flag).
Schemas are built by walking the console's tree and stored as gzipped JSON.
"""
from __future__ import annotations

import gzip
import json
from dataclasses import asdict, dataclass, field
from importlib import resources
from pathlib import Path

TYPES = ("node", "linf", "logf", "fader", "int", "enum", "fenum", "string")
UNITS = ("", "dB", "%", "ms", "Hz", "m", "s", "oct")
FLOAT_TYPES = frozenset({"linf", "logf", "fader", "fenum"})


class UnknownPath(KeyError):
    """Raised when a path is not in the schema."""


def normalize(path: str) -> str:
    """Return the canonical form of a path: ``ch.1.fdr`` and ``ch/1/fdr/`` become ``/ch/1/fdr``."""
    p = path.strip().replace(".", "/").strip("/")
    return "/" + p if p else "/"


@dataclass
class NodeDef:
    """Definition of one node, as reported by the console (native ``DD`` request)."""

    hash: int
    parent: int
    index: int
    name: str
    long_name: str = ""
    type: str = "node"
    unit: str = ""
    read_only: bool = False
    min: float | int | None = None
    max: float | int | None = None
    steps: int | None = None
    max_len: int | None = None
    # enum: [[value, long name], ...]; fenum: [[float value, long name], ...]
    items: list | None = None
    path: str = ""

    @property
    def key(self) -> str:
        """Path component of this node: its name, or its index for numbered nodes."""
        return self.name or str(self.index)

    @property
    def is_node(self) -> bool:
        return self.type == "node"

    def to_json(self) -> dict:
        keep = ("hash", "parent", "index", "name")
        return {k: v for k, v in asdict(self).items() if k in keep or not (v is None or v is False or v == "")}

    @classmethod
    def from_json(cls, d: dict) -> "NodeDef":
        return cls(**d)


@dataclass
class Schema:
    """All node definitions of one console firmware, indexed by path and by hash."""

    firmware: str = ""
    by_path: dict[str, NodeDef] = field(default_factory=dict)
    by_hash: dict[int, NodeDef] = field(default_factory=dict)
    _children: dict[str, list[NodeDef]] = field(default_factory=dict, repr=False)

    def add(self, d: NodeDef) -> None:
        self.by_path[d.path] = d
        self.by_hash[d.hash] = d
        parent = d.path.rsplit("/", 1)[0] or "/"
        self._children.setdefault(parent, []).append(d)

    def remove_subtree(self, path: str) -> None:
        """Drop every node below ``path`` (the node itself stays)."""
        base = normalize(path).rstrip("/") + "/"
        for p in [p for p in self.by_path if p.startswith(base)]:
            d = self.by_path.pop(p)
            if self.by_hash.get(d.hash) is d:
                del self.by_hash[d.hash]
        for p in [p for p in self._children if p == base[:-1] or p.startswith(base)]:
            del self._children[p]

    def __len__(self) -> int:
        return len(self.by_path)

    def __contains__(self, path: str) -> bool:
        return normalize(path) in self.by_path

    def get(self, path: str) -> NodeDef | None:
        return self.by_path.get(normalize(path))

    def __getitem__(self, path: str) -> NodeDef:
        d = self.get(path)
        if d is None:
            raise UnknownPath(path)
        return d

    def path_of(self, h: int) -> str | None:
        d = self.by_hash.get(h)
        return d.path if d else None

    def children(self, path: str = "/") -> list[NodeDef]:
        return list(self._children.get(normalize(path), []))

    # ---- persistence -------------------------------------------------
    def save(self, file: str | Path) -> None:
        data = {"firmware": self.firmware, "nodes": [d.to_json() for d in self.by_path.values()]}
        raw = json.dumps(data, separators=(",", ":")).encode()
        Path(file).write_bytes(gzip.compress(raw) if str(file).endswith(".gz") else raw)

    @classmethod
    def load(cls, file: str | Path) -> "Schema":
        raw = Path(file).read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw)
        s = cls(firmware=data.get("firmware", ""))
        for n in data["nodes"]:
            s.add(NodeDef.from_json(n))
        return s

    @classmethod
    def bundled(cls, firmware: str | None = None) -> "Schema | None":
        """Load the schema shipped with the package: an exact firmware match, else the newest one."""
        files = sorted(
            (f for f in resources.files("wingapi.data").iterdir() if f.name.startswith("schema-")),
            key=lambda f: f.name,
        )
        if not files:
            return None
        pick = files[-1]
        if firmware:
            short = firmware.split("-g")[0]
            pick = next((f for f in files if f.name == f"schema-{short}.json.gz"), pick)
        with resources.as_file(pick) as p:
            return cls.load(p)
