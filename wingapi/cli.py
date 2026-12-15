"""Command line: ``wing discover | info | get | set | ls | watch | meters | walk | cmd``.

The console address comes from ``--host``, the ``WING_HOST`` environment variable, or
discovery when exactly one console answers. ``set`` and ``cmd`` write unless ``--read-only``.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import signal
import sys
from pathlib import Path

from . import __version__, connect, discover
from .core import Schema

WRITERS = ("set", "cmd")    # the only commands that open a writable client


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


def _dump(data) -> None:
    print(json.dumps(data, indent=1))


def _node(d) -> dict:
    keep = ("path", "name", "long_name", "type", "unit", "read_only", "min", "max", "steps", "max_len", "items")
    return {k: getattr(d, k) for k in keep if getattr(d, k) not in (None, "", False)}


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
        found = discover(a.target, a.timeout, port=a.discovery_port)
        if a.json:
            _dump([vars(c) for c in found])
        else:
            for c in found:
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
    c = await connect(a.host, a.transport, schema=schema, port=a.port, read_only=a.read_only or a.cmd not in WRITERS)
    try:
        if a.cmd == "get" and a.json:
            _dump({p: await c.get(p) for p in a.paths})
        elif a.cmd == "get":
            for p in a.paths:
                print(f"{p} = {await c.get(p)!r}")
        elif a.cmd == "set":
            if a.read_only:
                raise SystemExit("not writing: started with --read-only")
            await c.set(a.path, _parse_value(a.value))
            print(f"{a.path} = {await c.get(a.path)!r}")
        elif a.cmd == "ls" and a.json:
            _dump([_node(d) for d in await c.children(a.path)])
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
            ci = discover(a.host, 1.0, port=a.discovery_port)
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
    if a.json and not (a.file or a.line):
        raise SystemExit("--json needs a command line or -f script")
    c = await connect(a.host, a.transport, schema=schema, port=a.port, read_only=a.read_only)
    e = Engine(c, Workspace.load(a.workspace))
    # undo history survives between runs, per console; 'oops' refuses if values changed since
    history = Path(a.workspace).parent / "undo" / f"{a.host}_{a.port or 2222}.json"
    if history.exists():
        e.restore(json.loads(history.read_text()))
    try:
        if a.file or a.line:
            with open(a.file) if a.file else contextlib.nullcontext() as f:
                lines = f.read().splitlines() if f else [" ".join(a.line)]
            e.log = [] if a.json else None
            out, error = [], None
            try:
                out = await e.run_lines(lines, yes=a.yes)
            except CommandError as ex:
                error = str(ex)
            if a.json:
                _dump({"ok": error is None, "error": error, "output": out,
                       "changes": [{k: v for k, v in x.items() if k != "type"} for x in e.log if x["type"] == "change"],
                       "info": [{k: v for k, v in x.items() if k != "type"} for x in e.log if x["type"] == "info"]})
            else:
                for ln in out:
                    print(ln)
                if error:
                    print(f"! {error}", file=sys.stderr)
            if error:
                return 1
        else:
            await run_shell(e)
    finally:
        await c.close()
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_text(json.dumps(e.history()))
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
    emu = Emulator(state, a.bind, a.native_port, a.osc_port, name=a.name, serial=a.serial, advertise_ip=a.advertise_ip)
    emu.meters.mode = a.meters
    await emu.start()
    print(f"emulating {state.info.get('name')} ({state.info.get('firmware')}), {len(state.schema)} nodes: "
          f"native tcp {emu.native.port}, osc udp {emu.osc.port}, discovery "
          f"{'udp ' + str(emu.native.port) if emu._discovery else 'off'} (Ctrl-C to stop)", file=sys.stderr)
    stop = asyncio.Event()
    try:   # SIGTERM (docker stop, Kubernetes) stops like Ctrl-C, so --save still runs
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    except NotImplementedError:   # Windows
        pass
    try:
        await stop.wait()
    finally:
        await emu.stop()
        if a.save:
            from .emulator import snapshot
            snapshot.save(state.to_snapshot(), a.save)
    return 0


async def _snapshot(a) -> int:
    from .emulator import snapshot
    ci = discover(a.host, 1.0, port=a.discovery_port)
    if not ci:
        raise SystemExit(f"no WING answered at {a.host}")
    info = {k: getattr(ci[0], k) for k in ("ip", "name", "model", "serial", "firmware")}
    c = await connect(a.host, port=a.port, read_only=a.read_only or not a.fader_curve)
    try:
        snap = await snapshot.take(c, info)
    finally:
        await c.close()
    out = a.out or f"snapshot-{info['firmware'].split('-g')[0]}.json.gz"
    snapshot.save(snap, out)
    print(f"saved {len(snap['values'])} values to {out}" + ("" if snap["fader_curve"] else " (no fader curve: use --fader-curve)"))
    return 0


def _find_host(port: int = 2222) -> str:
    """The one console that answers discovery."""
    found = discover("255.255.255.255", 1.0, port=port)
    if len(found) == 1:
        print(f"using {found[0].name} ({found[0].model}) at {found[0].ip}", file=sys.stderr)
        return found[0].ip
    if not found:
        raise SystemExit("no WING found on the network: use --host or set WING_HOST")
    raise SystemExit("several consoles answered, pick one with --host:\n"
                     + "\n".join(f"  {c.ip:15s} {c.name} ({c.model})" for c in found))


COMMON = {"host": None, "port": None, "transport": "native", "schema": None, "read_only": False}


def _common() -> argparse.ArgumentParser:
    # SUPPRESS so a subcommand's copy doesn't overwrite one given before the subcommand
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--host", default=argparse.SUPPRESS,
                   help="console IP (default: $WING_HOST, else the one console discovery finds)")
    p.add_argument("--port", type=int, default=argparse.SUPPRESS,
                   help="console port: native TCP (default 2222, also used for discovery) or OSC UDP (default 2223)")
    p.add_argument("--transport", choices=("native", "osc"), default=argparse.SUPPRESS)
    p.add_argument("--schema", default=argparse.SUPPRESS, help="schema file to use instead of the bundled one")
    p.add_argument("--read-only", action="store_true", default=argparse.SUPPRESS, help="never write to the console")
    return p


def main(argv=None) -> int:
    common = _common()
    ap = argparse.ArgumentParser(prog="wing", description="Behringer WING command line", parents=[common])
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, **kw):   # every subcommand also takes the common options
        return sub.add_parser(name, parents=[common], **kw)
    d = add("discover", help="find consoles on the LAN")
    d.add_argument("--json", action="store_true", help="print JSON")
    d.add_argument("--target", default="255.255.255.255")
    d.add_argument("--timeout", type=float, default=1.0)
    g = add("get", help="read parameters")
    g.add_argument("--json", action="store_true", help="print JSON")
    g.add_argument("paths", nargs="+")
    s = add("set", help="write a parameter")
    s.add_argument("path")
    s.add_argument("value")
    ls = add("ls", help="list a node's children, live from the console")
    ls.add_argument("--json", action="store_true", help="print JSON")
    ls.add_argument("path", nargs="?", default="/")
    w = add("watch", help="print changes as they happen")
    w.add_argument("pattern", nargs="?", default="**")
    m = add("meters", help="print meter levels")
    m.add_argument("group", default="ch", nargs="?")
    m.add_argument("indexes", default="1-8", nargs="?")
    wk = add("walk", help="dump the console's full schema")
    wk.add_argument("-o", "--out")
    em = add("emulate", help="run a WING emulator from a snapshot")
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
    em.add_argument("--advertise-ip", default=os.environ.get("WING_ADVERTISE_IP"),
                    help="IP discovery replies with (default: $WING_ADVERTISE_IP, else this host's); set it behind NAT")
    em.add_argument("--log-level", default="info")
    em.add_argument("--save", help="write the emulator's state to this snapshot file on exit")
    sn = add("snapshot", help="save a console's schema and values for the emulator")
    sn.add_argument("-o", "--out")
    sn.add_argument("--fader-curve", action="store_true", help="also measure the fader curve (writes to /ch/40/fdr, restored)")
    cm = add("cmd", help="grandMA2-style command line (interactive without arguments)")
    cm.add_argument("line", nargs="*", help='one command line, e.g. ch 1 thru 8 fader at -10')
    cm.add_argument("-f", "--file", help="run the lines of a script file as one undo step")
    cm.add_argument("--yes", action="store_true", help="don't ask before changing more than 64 parameters")
    cm.add_argument("--json", action="store_true", help="print output, changes and info rows as JSON")
    cm.add_argument("--workspace", default=str(Path.home() / ".config" / "wingapi" / "workspace.json"),
                    help="groups, presets, macros and variables file")
    a = ap.parse_args(argv)
    for k, v in COMMON.items():
        setattr(a, k, getattr(a, k, v))
    a.discovery_port = a.port if a.port and a.transport == "native" else 2222   # UDP, same number as native TCP
    try:
        if a.cmd not in ("discover", "emulate"):
            a.host = a.host or os.environ.get("WING_HOST") or _find_host(a.discovery_port)
        return asyncio.run(_run(a))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
