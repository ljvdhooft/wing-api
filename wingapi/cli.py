"""Command line: ``wing discover | info | get | set | ls | watch | meters | walk | cmd``.

The console address comes from ``--host`` or the ``WING_HOST`` environment variable.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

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

    if a.cmd == "emulate":
        return await _emulate(a)
    if a.cmd == "snapshot":
        return await _snapshot(a)
    if a.cmd == "cmd":
        return await _cmd(a)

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


async def _cmd(a) -> int:
    from .command import CommandError, Engine, Workspace
    from .command.shell import run_shell
    schema = Schema.load(a.schema) if a.schema else None
    c = await connect(a.host, a.transport, schema=schema, read_only=not a.write)
    e = Engine(c, Workspace.load(a.workspace))
    try:
        if a.file or a.line:
            lines = open(a.file).read().splitlines() if a.file else [" ".join(a.line)]
            try:
                for ln in await e.run_lines(lines, yes=a.yes):
                    print(ln)
            except CommandError as ex:
                print(f"! {ex}", file=sys.stderr)
                return 1
        else:
            await run_shell(e)
    finally:
        await c.close()
    return 0


async def _emulate(a) -> int:
    from .emulator import Emulator, State
    from .emulator.server import bundled_snapshot
    import logging
    logging.basicConfig(level=a.log_level.upper(), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    state = State.from_snapshot(a.snapshot or bundled_snapshot())
    if a.state == "init":
        from .emulator.init import initialized
        state = initialized(state)
    if a.show:
        from .emulator.init import apply_show_file
        print(f"loaded {apply_show_file(state, a.show)} values from {a.show}", file=sys.stderr)
    emu = Emulator(state, a.bind, a.native_port, a.osc_port, name=a.name, serial=a.serial)
    emu.meters.mode = a.meters
    await emu.start()
    print(f"emulating {state.info.get('name')} ({state.info.get('firmware')}), {len(state.schema)} nodes: "
          f"native tcp {emu.native.port}, osc udp {emu.osc.port}, discovery "
          f"{'udp ' + str(emu.native.port) if emu._discovery else 'off'} (Ctrl-C to stop)", file=sys.stderr)
    try:
        await asyncio.Event().wait()
    finally:
        await emu.stop()
        if a.save:
            from .emulator import snapshot
            snapshot.save(state.to_snapshot(), a.save)
    return 0


async def _snapshot(a) -> int:
    from .emulator import snapshot
    ci = discover(a.host, 1.0)
    if not ci:
        raise SystemExit(f"no WING answered at {a.host}")
    info = {k: getattr(ci[0], k) for k in ("ip", "name", "model", "serial", "firmware")}
    c = await connect(a.host, read_only=not a.write)
    try:
        snap = await snapshot.take(c, info)
    finally:
        await c.close()
    out = a.out or f"snapshot-{info['firmware'].split('-g')[0]}.json.gz"
    snapshot.save(snap, out)
    print(f"saved {len(snap['values'])} values to {out}" + ("" if snap["fader_curve"] else " (no fader curve: use --write)"))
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
    em = sub.add_parser("emulate", help="run a WING emulator from a snapshot")
    em.add_argument("--snapshot", help="snapshot file (default: the bundled one)")
    em.add_argument("--state", choices=("init", "snapshot"), default="init",
                    help="init: an initialized show derived from the snapshot (default); snapshot: the console's show as captured")
    em.add_argument("--show", help="WING show/snapshot JSON to load on top (e.g. one saved from an initialized console)")
    em.add_argument("--bind", default="0.0.0.0")
    em.add_argument("--native-port", type=int, default=2222)
    em.add_argument("--osc-port", type=int, default=2223)
    em.add_argument("--meters", choices=("silence", "level", "sine"), default="sine")
    em.add_argument("--name", default="WING-EMULATOR", help="console name it announces")
    em.add_argument("--serial", default="EMULATOR0001")
    em.add_argument("--log-level", default="info")
    em.add_argument("--save", help="write the emulator's state to this snapshot file on exit")
    sn = sub.add_parser("snapshot", help="save a console's schema and values for the emulator")
    sn.add_argument("-o", "--out")
    sn.add_argument("--write", action="store_true", help="also measure the fader curve (writes to /ch/40/fdr, restored)")
    cm = sub.add_parser("cmd", help="grandMA2-style command line (interactive without arguments)")
    cm.add_argument("line", nargs="*", help='one command line, e.g. ch 1 thru 8 fader at -10')
    cm.add_argument("-f", "--file", help="run the lines of a script file as one undo step")
    cm.add_argument("--write", action="store_true", help="allow writing to the console")
    cm.add_argument("--yes", action="store_true", help="don't ask before changing more than 64 parameters")
    cm.add_argument("--workspace", default=str(Path.home() / ".config" / "wingapi" / "workspace.json"),
                    help="groups, presets, macros and variables file")
    a = ap.parse_args(argv)
    if a.cmd not in ("discover", "emulate") and not a.host:
        ap.error("no console address: use --host or set WING_HOST")
    try:
        return asyncio.run(_run(a))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
