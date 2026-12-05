"""Command line: ``wing discover | info | get | set | ls | watch | meters | walk``.

The console address comes from ``--host`` or the ``WING_HOST`` environment variable.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

from . import connect, discover
from .core import Schema


def _parse_value(s: str):
    for conv in (int, float):
        try:
            return conv(s)
        except ValueError:
            pass
    return s


def _parse_range(s: str) -> list[int]:
    out = []
    for part in s.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def _fmt(d) -> str:
    extra = ""
    if d.min is not None:
        extra = f" {d.min:g}..{d.max:g}" + (f" ({d.steps} steps)" if d.steps else "")
    if d.items:
        extra = " [" + ", ".join(str(i[0]) for i in d.items[:12]) + (", ..." if len(d.items) > 12 else "") + "]"
    if d.max_len:
        extra = f" max {d.max_len}"
    ro = " ro" if d.read_only else ""
    return f"{d.path:40s} {d.type:6s} {d.unit:3s}{ro}{extra}"


async def _run(a) -> int:
    if a.cmd == "discover":
        for c in discover(a.target, a.timeout):
            print(f"{c.ip:15s} {c.name:20s} {c.model:14s} {c.firmware}")
        return 0

    schema = Schema.load(a.schema) if a.schema else None
    if a.transport == "osc" and a.cmd in ("meters", "walk"):
        raise SystemExit(f"{a.cmd} needs the native transport")
    c = await connect(a.host, a.transport, schema=schema, read_only=not getattr(a, "write", False))
    try:
        if a.cmd == "get":
            for p in a.paths:
                print(f"{p} = {await c.get(p)!r}")
        elif a.cmd == "set":
            await c.set(a.path, _parse_value(a.value))
            print(f"{a.path} = {await c.get(a.path)!r}")
        elif a.cmd == "ls":
            for d in await c.children(a.path):
                print(_fmt(d))
        elif a.cmd == "watch":
            c.on_change(a.pattern, lambda ch: print(f"{ch.path} = {ch.value!r}", flush=True))
            print(f"watching {a.pattern} (Ctrl-C to stop)", file=sys.stderr)
            await asyncio.Event().wait()
        elif a.cmd == "meters":
            async with c.meters({a.group: _parse_range(a.indexes)}) as m:
                async for frame in m:
                    print("  ".join(f"{g}{i}:{v[0]:6.1f}" for (g, i), v in frame.values.items()), flush=True)
        elif a.cmd == "walk":
            ci = discover(a.host, 1.0)
            fw = ci[0].firmware.split("-g")[0] if ci else ""
            s = await c.walk(firmware=fw, progress=lambda n: print(f"\r{n} nodes", end="", file=sys.stderr))
            print(file=sys.stderr)
            out = a.out or f"schema-{fw or 'unknown'}.json.gz"
            s.save(out)
            print(f"saved {len(s)} nodes to {out}")
    finally:
        await c.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="wing", description="Behringer WING command line")
    ap.add_argument("--host", default=os.environ.get("WING_HOST"), help="console IP (default: $WING_HOST)")
    ap.add_argument("--transport", choices=("native", "osc"), default="native")
    ap.add_argument("--schema", help="schema file to use instead of the bundled one")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover", help="find consoles on the LAN")
    d.add_argument("--target", default="255.255.255.255")
    d.add_argument("--timeout", type=float, default=1.0)
    g = sub.add_parser("get", help="read parameters")
    g.add_argument("paths", nargs="+")
    s = sub.add_parser("set", help="write a parameter (needs --write)")
    s.add_argument("path")
    s.add_argument("value")
    s.add_argument("--write", action="store_true", help="allow writing to the console")
    ls = sub.add_parser("ls", help="list a node's children, live from the console")
    ls.add_argument("path", nargs="?", default="/")
    w = sub.add_parser("watch", help="print changes as they happen")
    w.add_argument("pattern", nargs="?", default="**")
    m = sub.add_parser("meters", help="print meter levels")
    m.add_argument("group", default="ch", nargs="?")
    m.add_argument("indexes", default="1-8", nargs="?")
    wk = sub.add_parser("walk", help="dump the console's full schema")
    wk.add_argument("-o", "--out")
    a = ap.parse_args(argv)
    if a.cmd != "discover" and not a.host:
        ap.error("no console address: use --host or set WING_HOST")
    try:
        return asyncio.run(_run(a))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
