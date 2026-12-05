"""Take a snapshot of a real console: schema, every value, identity and the fader curve.

The fader curve (fader position 0..1 -> dB) is measured by writing raw
positions to one fader and reading the dB value back, then restoring it.
That needs a client opened with ``read_only=False``; without it the
snapshot falls back to a built-in approximation.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import struct
from pathlib import Path

from ..core.client import WingError
from ..core.schema import NodeDef, Schema
from ..native import tokens as T
from ..native.framing import CH_CONTROL

CURVE_PROBE = "/ch/40/fdr"


async def read_values(client, schema: Schema, batch: int = 256, progress=None) -> dict[str, object]:
    leaves = [d for d in schema.by_path.values() if not d.is_node]
    values: dict[str, object] = {}
    for i in range(0, len(leaves), batch):
        chunk = leaves[i:i + batch]
        res = await asyncio.gather(*(client.get(d.hash, timeout=5) for d in chunk), return_exceptions=True)
        for d, r in zip(chunk, res):
            if not isinstance(r, Exception):
                values[d.path] = r
        if progress:
            progress(len(values), len(leaves))
    return values


async def measure_fader_curve(client, points: int = 101) -> list[list[float]]:
    """``[[raw, dB], ...]`` measured on CURVE_PROBE, which is restored afterwards."""
    h = client.schema[CURVE_PROBE].hash
    old = await client.get(h)
    curve = []
    try:
        for k in range(points):
            raw = k / (points - 1)
            client.send(CH_CONTROL, T.enc_hash(h) + T.enc_raw(raw))
            curve.append([raw, round(await client.get(h), 3)])
    finally:
        client.send(CH_CONTROL, T.enc_hash(h) + T.enc_float(old))
        await client.get(h)
    return curve


async def take(client, info: dict, progress=None) -> dict:
    schema = await client.walk(firmware=info.get("firmware", ""))
    client.schema = schema
    values = await read_values(client, schema, progress=progress)
    curve = None
    if not client.read_only:
        try:
            curve = await measure_fader_curve(client)
        except WingError:
            curve = None
    return {
        "info": info,
        "schema": [d.to_json() for d in schema.by_path.values()],
        "values": values,
        "fader_curve": curve,
    }


def save(snap: dict, file: str | Path) -> None:
    Path(file).write_bytes(gzip.compress(json.dumps(snap, separators=(",", ":")).encode()))


def load(file) -> dict:
    raw = (file if hasattr(file, "read_bytes") else Path(file)).read_bytes()
    return json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


def schema_of(snap: dict) -> Schema:
    s = Schema(firmware=snap["info"].get("firmware", ""))
    for n in snap["schema"]:
        s.add(NodeDef.from_json(n))
    return s
