"""Carry out command lines against any :class:`~wingapi.core.client.WingClient`.

``Engine(client).execute("ch 1 thru 8 fader at -10")`` resolves the line to parameter
writes, reads the old values (for relative values, filters and undo), writes the new
ones and returns the messages to show. It has no terminal code, so the hub can use it.
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..core.schema import NodeDef, Schema
from .syntax import ATTRS, BANKED, OBJECTS, Command, CommandError, Cond, Term, Value, parse

# WING colours 1..12 (WING Remote Protocols, appendix "WING Colors")
COLORS = ["gray blue", "medium blue", "dark blue", "turquoise", "green", "olive green", "yellow",
          "orange", "red", "coral", "pink", "mauve"]
COLOR_WORDS = {**{c.replace(" ", ""): i + 1 for i, c in enumerate(COLORS)},
               "gray": 1, "grey": 1, "blue": 2, "olive": 6, "purple": 12}
FADER_MIN, FADER_MAX = -144.0, 10.0
DEFAULT_WORKSPACE = Path.home() / ".config" / "wingapi" / "workspace.json"
_NUM = re.compile(r"^([+-]?(?:\d+\.?\d*|\.\d+))(k|%|db|hz|ms)?$", re.I)
# bank words besides the console's own names (lcl, a, usb, bus, ...)
BANKS = {"local": "LCL", "card": "CRD", "module": "MOD", "player": "PLAY", "user": "USR",
         "oscillator": "OSC", "matrix": "MTX", "fx": "SEND", "monitor": "MON"}
SOURCE_KEYS = ("vph", "g")    # live on the input source; a strip only has read-only copies
PATCH_ATTRS = {"source": False, "src": False, "altsource": True, "alt": True}   # word -> alt


@dataclass
class Workspace:
    """Groups, presets, macros and variables, saved as JSON."""
    path: Path | None = None
    groups: dict = field(default_factory=dict)      # name -> ["/ch/1", ...]
    presets: dict = field(default_factory=dict)     # family -> name -> {relpath: value}
    macros: dict = field(default_factory=dict)      # name -> [lines]
    vars: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path | None = DEFAULT_WORKSPACE) -> "Workspace":
        ws = cls(Path(path) if path else None)
        if ws.path and ws.path.exists():
            d = json.loads(ws.path.read_text())
            for k in ("groups", "presets", "macros", "vars"):
                setattr(ws, k, d.get(k, {}))
        return ws

    def save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({k: getattr(self, k) for k in ("groups", "presets", "macros", "vars")}, indent=1))


@dataclass
class Write:
    path: str
    old: Any
    new: Any


class Engine:
    def __init__(self, client, workspace: Workspace | None = None, *, confirm_limit: int = 64,
                 confirm: Callable[[str], Awaitable[bool]] | None = None) -> None:
        self.client = client
        self.schema: Schema = client.schema
        self.ws = workspace or Workspace()
        self.confirm_limit, self.confirm = confirm_limit, confirm
        self.pending: list[str] = []            # selection kept by a select-only line
        self.undo: list[list[Write]] = []
        self.redo: list[list[Write]] = []
        self.recording: str | None = None
        self.log: list[dict] | None = None      # set to a list to collect changes and info rows as data
        self._defaults: dict | None = None
        self._leaf_cache: dict[str, list[NodeDef]] = {}

    # ---- public ---------------------------------------------------------------
    def history(self) -> dict:
        """Undo and redo stacks as JSON-ready data, for :meth:`restore` in a later session."""
        return {k: [[vars(w) for w in tx] for tx in getattr(self, k)] for k in ("undo", "redo")}

    def restore(self, history: dict) -> None:
        for k in ("undo", "redo"):
            setattr(self, k, [[Write(**w) for w in tx] for tx in history.get(k, [])])

    def _record(self, **entry) -> None:
        if self.log is not None:
            self.log.append(entry)

    @property
    def prompt_selection(self) -> str:
        return describe_strips(self.pending)

    async def execute(self, line: str, *, yes: bool = False) -> list[str]:
        """Run one line; returns messages. Raises :class:`CommandError` with a readable message."""
        text = line.strip()
        if not re.match(r"(?i)s(etvar|v)\b", text):
            text = self._subst(text)
        if not text or text.startswith("#"):
            return []
        parsed = parse(text)
        if self.recording and not (parsed.commands and parsed.commands[0].func == "macro"):
            self.ws.macros[self.recording].append(text)
        out: list[str] = []
        tx: list[Write] = []
        for cmd in parsed.commands:
            writes = await self._plan(cmd, out)
            if writes is None:
                continue
            writes = [w for w in writes if not _same(w.old, w.new)]
            if parsed.dry_run:
                out += [f"  {w.path}: {_fmt(w.old)} -> {_fmt(w.new)}" for w in writes] or ["  nothing to change"]
                for w in writes:
                    self._record(type="change", path=w.path, old=w.old, new=w.new, applied=False)
                continue
            n = len(writes)
            if n > self.confirm_limit and not (yes or cmd.opts.get("y")):
                ok = await self.confirm(f"change {n} parameters?") if self.confirm else False
                if not ok:
                    raise CommandError(f"{n} changes not made; add /y to confirm")
            refused = await self._apply(writes)
            tx += writes
            out += _summary(writes)
            if refused:
                out.append(f"{len(refused)} not written: {refused[0]}" + (" ..." if len(refused) > 1 else ""))
        if tx:
            self.undo.append(tx)
            del self.undo[:-100]
            self.redo.clear()
        return out

    async def run_lines(self, lines, *, yes: bool = False, ask=None) -> list[str]:
        """Run several lines as one undo step (macros, script files)."""
        start = len(self.undo)
        out: list[str] = []
        for ln in lines:
            m = re.match(r"\s*wait\s+([\d.]+)\s*$", ln, re.I)
            if m:
                await asyncio.sleep(float(m.group(1)))
                continue
            if "{?}" in ln:
                if ask is None:
                    raise CommandError(f"macro line needs input: {ln}")
                ln = ln.replace("{?}", await ask(ln))
            out += await self.execute(ln, yes=yes)
        merged = [w for tx in self.undo[start:] for w in tx]
        del self.undo[start:]
        if merged:
            self.undo.append(merged)
        return out

    # ---- reading and writing -------------------------------------------------------
    async def get_many(self, paths: list[str]) -> dict[str, Any]:
        sem = asyncio.Semaphore(32)

        async def one(p):
            async with sem:
                return p, await self.client.get(p)
        return dict(await asyncio.gather(*(one(p) for p in dict.fromkeys(paths))))

    async def _apply(self, writes: list[Write]) -> list[str]:
        """Write in order (models first, so their parameters exist); returns refused writes."""
        if writes and self.client.read_only:
            raise CommandError(f"read-only: {len(writes)} changes not made (started with --read-only)")
        writes.sort(key=lambda w: not w.path.endswith("/mdl"))
        refused = []
        for w in list(writes):
            try:
                await self.client.set(w.path, w.new)
            except (ValueError, KeyError) as e:   # e.g. a plugin parameter the schema has for another model
                refused.append(str(e))
                writes.remove(w)
        if writes:  # a read after the writes returns once the console has handled them
            await self.client.get(writes[-1].path)
        for w in writes:
            self._record(type="change", path=w.path, old=w.old, new=w.new, applied=True)
        return refused

    async def _writes(self, pairs: list[tuple[str, Any]]) -> list[Write]:
        old = await self.get_many([p for p, _ in pairs])
        return [Write(p, old[p], v) for p, v in pairs]

    # ---- selection -------------------------------------------------------------------
    def strips(self, terms: list[Term] | None, *, use_pending: bool = True) -> list[str]:
        if not terms:
            if use_pending and self.pending:
                return list(self.pending)
            raise CommandError("nothing selected; start with something like 'ch 1 thru 8'")
        out: list[str] = []
        for t in terms:
            if t.group is not None:
                if t.group not in self.ws.groups:
                    raise CommandError(f"no group {t.group!r}")
                found = list(self.ws.groups[t.group])
            else:
                prefix = OBJECTS[t.obj][0]
                if t.obj in BANKED:
                    io = prefix.rsplit("/", 1)[1]
                    names = [d.name.lstrip("$") for d in self.schema.children(prefix)]
                    prefix = self._bank_dir(io, self._bank(t.bank, names))
                count = len(self.schema.children(prefix))
                found = []
                for a, b in t.ids:
                    b = count if b is None else b
                    if not 1 <= a <= count or not 1 <= b <= count:
                        raise CommandError(f"{t.obj} goes from 1 to {count}")
                    step = 1 if b >= a else -1
                    found += [f"{prefix}/{i}" for i in range(a, b + step, step)]
            if t.op == "-":
                out = [s for s in out if s not in found]
            else:
                out += [s for s in found if s not in out]
        if not out:
            raise CommandError("the selection is empty")
        return out

    async def _filter(self, strips: list[str], cond: Cond | None) -> list[str]:
        if cond is None:
            return strips
        pairs = []
        for s, base in await self._bases(strips, cond.attr):
            ds = self.resolve_attr(base, cond.attr, missing_ok=True)
            if ds:
                pairs.append((s, ds[0]))
        vals = await self.get_many([d.path for _, d in pairs])
        return [s for s, d in pairs if _compare(d, vals[d.path], cond.op, cond.value)]

    # ---- attributes ----------------------------------------------------------------------
    def resolve_attr(self, strip: str, comps: list, *, missing_ok: bool = False) -> list[NodeDef]:
        """Paths below ``strip`` named by ``comps`` (``["send", [1, 2], "lvl"]``)."""
        cur = [strip]
        for c in comps:
            if isinstance(c, list):
                cur = [f"{p}/{i}" for p in cur for i in c]
                continue
            nxt = []
            for p in cur:
                for part in ATTRS.get(c.lower(), c).split("/"):
                    child = self._child(p, part)
                    if child is None:
                        if missing_ok:
                            p = None
                            break
                        raise CommandError(f"{p} has no {part!r} (has: {', '.join(d.name for d in self.schema.children(p))})")
                    p = child
                if p:
                    nxt.append(p)
            cur = nxt
        out = []
        for p in cur:
            if p not in self.schema:
                if missing_ok:
                    continue
                raise CommandError(f"no parameter {p}")
            d = self.schema[p]
            if d.is_node and f"{p}/on" in self.schema:
                d = self.schema[f"{p}/on"]
            if d.is_node:
                if missing_ok:
                    continue
                kids = ", ".join(k.name for k in self.schema.children(p))
                raise CommandError(f"{p} is a group of parameters: {kids}")
            out.append(d)
        return out

    def _child(self, path: str, name: str) -> str | None:
        p = f"{path}/{name}"
        if p in self.schema:
            return p
        if re.fullmatch(r"\d+", name):
            return None
        kids = [d.name for d in self.schema.children(path)]
        lower = {k.lower(): k for k in kids}
        if name.lower() in lower:
            return f"{path}/{lower[name.lower()]}"
        hits = [k for k in kids if k.lower().startswith(name.lower())]
        if len(hits) > 1:
            raise CommandError(f"'{name}' is ambiguous under {path}: {', '.join(hits)}")
        return f"{path}/{hits[0]}" if hits else None

    def _bank(self, word: str, choices: list[str]) -> str:
        b = BANKS.get(word.lower(), word.upper())
        if b not in choices:
            raise CommandError(f"no bank {word!r}; use {', '.join(c.lower() for c in choices)}")
        return b

    def _bank_dir(self, io: str, bank: str) -> str:
        """``/io/in/LCL``; mixer signals (bus, main, ...) are under ``/io/in/$BUS``."""
        p = f"/io/{io}/{bank}"
        return p if p in self.schema else f"/io/{io}/${bank}"

    async def sources(self, strips: list[str]) -> dict[str, str | None]:
        """The input source each strip is patched to (``/io/in/A/1``), None when off."""
        need = [s for s in strips if f"{s}/in/conn/grp" in self.schema]
        v = await self.get_many([f"{s}/in/conn/{k}" for s in need for k in ("grp", "in")])
        out = {s: s for s in strips if s.startswith("/io/in/")}
        for s in need:
            grp, n = v[f"{s}/in/conn/grp"], v[f"{s}/in/conn/in"]
            src = f"{self._bank_dir('in', grp)}/{n}" if grp != "OFF" else None
            out[s] = src if src and src in self.schema else None
        return out

    async def _bases(self, strips: list[str], attr: list | None) -> list[tuple[str, str]]:
        """(strip, where to look ``attr`` up): phantom and gain go to the patched source."""
        if not attr or not isinstance(attr[0], str) or ATTRS.get(attr[0].lower(), attr[0]) not in SOURCE_KEYS:
            return [(s, s) for s in strips]
        src = await self.sources(strips)
        missing = [s for s in strips if not src.get(s)]
        if missing and len(strips) == 1:
            raise CommandError(f"{describe_strips(missing)} has no input source patched")
        return [(s, src[s]) for s in strips if src.get(s)]

    def _patch_paths(self, strip: str, alt: bool) -> tuple[str, str]:
        """The (bank, number) parameters that pick a strip's or output's source."""
        if strip.startswith("/io/out/"):
            if alt:
                raise CommandError("outputs have no alt source")
            g, n = f"{strip}/grp", f"{strip}/in"
        else:
            g, n = (f"{strip}/in/conn/altgrp", f"{strip}/in/conn/altin") if alt else (f"{strip}/in/conn/grp", f"{strip}/in/conn/in")
        if g not in self.schema:
            raise CommandError(f"{describe_strips([strip])} has no source to patch")
        return g, n

    def leaves(self, strip: str, only=None, not_=None) -> list[NodeDef]:
        """Writable settings below a strip (no read-only or ``$`` values)."""
        if strip not in self._leaf_cache:
            pre = strip + "/"
            self._leaf_cache[strip] = [d for p, d in self.schema.by_path.items()
                                       if p.startswith(pre) and not d.is_node and not d.read_only
                                       and not any(seg.startswith("$") for seg in p[len(pre):].split("/"))]
        out = self._leaf_cache[strip]
        n = len(strip) + 1
        if only:
            only = [ATTRS.get(o, o).split("/")[0] for o in only]
            out = [d for d in out if d.path[n:].split("/")[0] in only]
        if not_:
            not_ = [ATTRS.get(o, o).split("/")[0] for o in not_]
            out = [d for d in out if d.path[n:].split("/")[0] not in not_]
        return out

    # ---- planning ---------------------------------------------------------------------------
    async def _plan(self, cmd: Command, out: list[str]) -> list[Write] | None:
        f = cmd.func
        if f == "set":
            return await self._plan_set(cmd, out)
        if f in ("label", "color", "icon"):
            return await self._plan_identity(cmd)
        if f in ("copy", "move"):
            return await self._plan_copy(cmd)
        if f == "delete":
            return await self._plan_delete(cmd)
        if f in ("assign", "unassign"):
            return await self._plan_assign(cmd)
        if f == "store":
            return await self._store(cmd, out)
        if f in ("oops", "redo"):
            return await self._undo(cmd, out)
        if f == "info":
            await self._info(cmd, out)
            return None
        return await self._misc(cmd, out)

    async def _plan_set(self, cmd: Command, out: list[str]) -> list[Write] | None:
        strips = self.strips(cmd.sel)
        strips = await self._filter(strips, cmd.cond)
        if cmd.attr is None and cmd.value is None:
            self.pending = strips
            out.append(f"selected {describe_strips(strips)}")
            return None
        self.pending = []
        if not strips:
            out.append("nothing matches the filter")
            return []
        v = cmd.value
        if v is not None and v.kind == "preset":
            return await self._recall_preset(strips, v, cmd)
        attr = cmd.attr
        outputs = all(s.startswith("/io/out/") for s in strips)
        if (outputs and attr and len(attr) == 1 and isinstance(attr[0], str) and attr[0].lower() not in PATCH_ATTRS
                and v is not None and v.kind in ("abs", "spread") and str(v.a).isdigit() and str(v.b or 0).isdigit()):
            attr, v = None, Value("signal", int(v.a), v.b and int(v.b), name=attr[0])   # "output lcl 1 bus 1"
        if attr is None and v is not None and outputs:
            attr = ["source"]     # outputs only have a source: "output lcl 1 at bus 1"
        if attr is None:
            raise CommandError("what should change? e.g. 'fader at -10' or 'mute on'")
        if v is None and len(attr) > 1 and isinstance(attr[-1], str):
            try:                  # "color red", "eq.mdl STD": the last word is the value
                self.resolve_attr((await self._bases(strips[:1], attr))[0][1], attr)
            except CommandError:
                attr, v = attr[:-1], Value("abs", attr[-1])
        if isinstance(attr[0], str) and attr[0].lower() in PATCH_ATTRS:
            return await self._plan_patch(strips, attr, v)
        if v is not None and v.kind == "signal":
            raise CommandError(f"'at {v.name} {v.a}' patches a source: '... source at {v.name} {v.a}'")
        bases = await self._bases(strips, attr)
        targets = list({d.path: d for _, b in bases for d in self.resolve_attr(b, attr, missing_ok=len(strips) > 1)}.values())
        if not targets:
            raise CommandError("none of the selected strips have that parameter")
        if v is None:
            if targets[0].name in ("mute", "$solo", "on"):
                v = Value("abs", "on")
            else:
                raise CommandError("missing value: add 'at <value>', 'on' or 'off'")
        old = await self.get_many([d.path for d in targets])
        n = len(targets)
        writes = []
        for i, d in enumerate(targets):
            o = old[d.path]
            if v.kind == "abs" or v.kind == "text":
                new = parse_value(d, v.a)
            elif v.kind == "rel":
                new = _clamp(d, o + parse_value(d, v.a, relative=True))
            elif v.kind == "spread":
                a, b = parse_value(d, v.a), parse_value(d, v.b)
                new = a if n == 1 else a + (b - a) * i / (n - 1)
                new = round(new) if d.type == "int" else round(new, 2)
            elif v.kind == "toggle":
                new = 0 if o else 1
            else:
                raise CommandError(f"can't use {v.kind} here")
            writes.append(Write(d.path, o, new))
        return writes

    async def _plan_patch(self, strips: list[str], attr: list, v: Value | None) -> list[Write]:
        """``source at lcl 1``: consecutive signals from there, or one per strip for a range."""
        if len(attr) > 1:
            raise CommandError("nothing goes after 'source'; e.g. 'ch 1 thru 8 source at lcl 1'")
        paths = [self._patch_paths(s, PATCH_ATTRS[attr[0].lower()]) for s in strips]
        if v is not None and v.kind == "abs" and str(v.a).lower() == "off":
            return await self._writes([(g, "OFF") for g, _ in paths])
        if v is None or v.kind != "signal":
            raise CommandError("patch with 'source at lcl 1', 'source at a 1 thru 8' or 'source off'")
        bank = self._bank(v.name, [str(i[0]) for i in self.schema[paths[0][0]].items or [] if i[0] != "OFF"])
        count = len(self.schema.children(self._bank_dir("in", bank)))
        if v.b is None or v.b == v.a:
            ids = [v.a + k for k in range(len(strips))]
        else:
            step = 1 if v.b >= v.a else -1
            ids = list(range(v.a, v.b + step, step))
            if len(ids) != len(strips):
                raise CommandError(f"{len(strips)} to patch but {len(ids)} sources")
        if min(ids) < 1 or max(ids) > count:
            raise CommandError(f"{bank.lower()} goes from 1 to {count}")
        return await self._writes([pair for (g, n), i in zip(paths, ids) for pair in ((g, bank), (n, i))])

    async def _identity_path(self, strip: str, key: str, own: bool) -> str:
        """Where a strip's name/colour/icon lives: the linked source while ``clink`` is on."""
        if own or f"{strip}/clink" not in self.schema or f"{strip}/in/conn/grp" not in self.schema:
            return f"{strip}/{key}"
        v = await self.get_many([f"{strip}/clink", f"{strip}/in/conn/grp", f"{strip}/in/conn/in"])
        src = f"/io/in/{v[strip + '/in/conn/grp']}/{v[strip + '/in/conn/in']}"
        if v[f"{strip}/clink"] == 1 and f"{src}/{key}" in self.schema:
            return f"{src}/{key}"
        return f"{strip}/{key}"

    async def _plan_identity(self, cmd: Command) -> list[Write]:
        strips = await self._filter(self.strips(cmd.sel), cmd.cond)
        self.pending = []
        key = {"label": "name", "color": "col", "icon": "icon"}[cmd.func]
        text = str(cmd.value.a)
        m = re.match(r"^(.*?)(\d+)$", text) if cmd.func == "label" else None
        pairs = []
        for i, s in enumerate(strips):
            p = await self._identity_path(s, key, bool(cmd.opts.get("channel")))
            d = self.schema[p]
            if cmd.func == "label":
                val = f"{m.group(1)}{int(m.group(2)) + i}" if m and len(strips) > 1 else text
            else:
                val = parse_value(d, text)
            pairs.append((p, parse_value(d, val) if cmd.func == "label" else val))
        return await self._writes(pairs)

    async def _plan_copy(self, cmd: Command) -> list[Write]:
        src, dst = self.strips(cmd.sel, use_pending=False), self.strips(cmd.target, use_pending=False)
        only, not_ = cmd.opts.get("only"), cmd.opts.get("not")
        if cmd.func == "move":
            if len(src) != len(dst):
                raise CommandError("move swaps strips one to one; give as many targets as sources")
        elif len(src) not in (1, len(dst)):
            raise CommandError("copy needs one source, or as many sources as targets")
        pairs_src = list(zip(src * len(dst) if len(src) == 1 else src, dst))
        paths = []
        for s, t in pairs_src:
            paths += [d.path for d in self.leaves(s, only, not_)]
            paths += [t + d.path[len(s):] for d in self.leaves(s, only, not_)]
        vals = await self.get_many([p for p in paths if p in self.schema])
        writes = []
        for s, t in pairs_src:
            for d in self.leaves(s, only, not_):
                tp = t + d.path[len(s):]
                if tp not in vals or self.schema[tp].read_only:
                    continue
                writes.append(Write(tp, vals[tp], vals[d.path]))
                if cmd.func == "move":
                    writes.append(Write(d.path, vals[d.path], vals[tp]))
        return writes

    def defaults(self) -> dict:
        if self._defaults is None:
            from ..emulator.init import initialized
            from ..emulator.server import bundled_snapshot
            from ..emulator.state import State
            self._defaults = initialized(State.from_snapshot(bundled_snapshot())).values
        return self._defaults

    async def _plan_delete(self, cmd: Command) -> list[Write]:
        strips = await self._filter(self.strips(cmd.sel), cmd.cond)
        self.pending = []
        dflt = self.defaults()
        pairs = [(d.path, dflt[d.path]) for s in strips
                 for d in self.leaves(s, cmd.opts.get("only"), cmd.opts.get("not")) if d.path in dflt]
        return await self._writes(pairs)

    async def _plan_assign(self, cmd: Command) -> list[Write]:
        strips = self.strips(cmd.sel)
        self.pending = []
        t = cmd.target[0]
        letter = "D" if t.obj == "dca" else "M"   # #D1..#D16 are reserved for DCAs; #M for mute groups is unverified
        a, b = t.ids[0]
        tags = [f"#{letter}{i}" for i in range(a, (b or a) + 1)]
        paths = [f"{s}/tags" for s in strips if f"{s}/tags" in self.schema]
        old = await self.get_many(paths)
        writes = []
        for p in paths:
            cur = [x for x in str(old[p]).split(",") if x]
            if cmd.func == "assign":
                new = cur + [x for x in tags if x not in cur]
            else:
                new = [x for x in cur if x not in tags]
            writes.append(Write(p, old[p], ",".join(new)))
        return writes

    async def _recall_preset(self, strips, v: Value, cmd: Command) -> list[Write]:
        fam = self.ws.presets.get(str(v.a).lower(), {})
        if v.name not in fam:
            raise CommandError(f"no preset {v.a} {v.name!r}")
        pairs = [(s + rel, val) for s in strips for rel, val in fam[v.name].items()
                 if s + rel in self.schema and not self.schema[s + rel].read_only]
        return await self._writes(pairs)

    async def _store(self, cmd: Command, out: list[str]) -> None:
        kind = cmd.args[0]
        strips = self.strips(cmd.opts.get("from") or cmd.sel)
        self.pending = []
        if kind == "group":
            name = cmd.args[1]
            cur = self.ws.groups.get(name, []) if cmd.opts.get("merge") else []
            self.ws.groups[name] = cur + [s for s in strips if s not in cur]
            out.append(f"group {name} = {describe_strips(self.ws.groups[name])}")
        else:
            fam, name = cmd.args[1].lower(), cmd.args[2]
            s = strips[0]
            if fam == "strip":
                ds = self.leaves(s)
            else:
                node = ATTRS.get(fam, fam).split("/")[0]
                node = (self._child(s, node) or "")[len(s) + 1:]
                if not node:
                    raise CommandError(f"{s} has no {fam!r}")
                ds = self.leaves(s, only=[node])
            vals = await self.get_many([d.path for d in ds])
            self.ws.presets.setdefault(fam, {})[name] = {d.path[len(s):]: vals[d.path] for d in ds}
            out.append(f"preset {fam} {name!r}: {len(ds)} values from {s}")
        self.ws.save()
        return None

    async def _undo(self, cmd: Command, out: list[str]) -> None:
        n = int(cmd.args[0]) if cmd.args else 1
        src, dst = (self.undo, self.redo) if cmd.func == "oops" else (self.redo, self.undo)
        for _ in range(n):
            if not src:
                out.append(f"nothing to {'undo' if cmd.func == 'oops' else 'redo'}")
                break
            tx = src.pop()
            if cmd.func == "oops":
                cur = await self.get_many([w.path for w in tx])
                changed = [w.path for w in tx if not _same(cur[w.path], w.new)]
                if changed and not cmd.opts.get("force"):
                    src.append(tx)
                    raise CommandError(f"changed since: {', '.join(changed[:5])}; use 'oops /force'")
                back = [Write(w.path, w.new, w.old) for w in reversed(tx)]
            else:
                back = tx
            await self._apply(back)
            dst.append(tx)
            out.append(f"{'undid' if cmd.func == 'oops' else 'redid'} {len(tx)} changes")
        return None

    async def _info(self, cmd: Command, out: list[str]) -> None:
        strips = self.strips(cmd.sel)
        a = cmd.attr
        patch = bool(a) and isinstance(a[0], str) and a[0].lower() in PATCH_ATTRS
        alt = patch and PATCH_ATTRS[a[0].lower()]
        bases = dict(await self._bases(strips, a)) if a and not patch else {s: s for s in strips}
        rows = []
        for s in strips:
            if patch:
                attrs = []
            elif a:
                attrs = [a]
            elif s.startswith("/io/in/"):
                attrs = [["name"], ["vph"], ["g"], ["mute"]]
            else:
                attrs = [["$name"], ["fdr"], ["mute"]]
            base = bases.get(s)
            ds = [d for x in attrs for d in self.resolve_attr(base, x, missing_ok=True)] if base else []
            show_patch = patch or (not a and (s.startswith("/io/out/") or f"{s}/in/conn/grp" in self.schema))
            rows.append((s, ds, self._patch_paths(s, alt) if show_patch else None))
        vals = await self.get_many([d.path for _, ds, _ in rows for d in ds] + [p for *_, pp in rows if pp for p in pp])
        names = {pp: f"{self._bank_dir('in', vals[pp[0]])}/{vals[pp[1]]}/name" for *_, pp in rows if pp}
        vals |= await self.get_many([n for n in names.values() if n in self.schema])
        for s, ds, pp in rows:
            under = s if bases.get(s) == s else bases.get(s)
            cells = [f"{'' if under == s else describe_strips([under]) + ' '}{d.path[len(under) + 1:]}={_fmt(vals[d.path])}"
                     for d in ds]
            data = {d.path: vals[d.path] for d in ds}
            if pp:
                grp, n = vals[pp[0]], vals[pp[1]]
                label = vals.get(names[pp], "").strip()
                cells.append(f"{'altsource' if alt else 'source'}=" + ("off" if grp == "OFF" else f"{grp.lower()} {n}")
                             + (f" ({label})" if label and grp != "OFF" else ""))
                data[pp[0]], data[pp[1]] = grp, n
            out.append(f"{describe_strips([s]):<12} " + "  ".join(cells))
            self._record(type="info", strip=describe_strips([s]), path=s, values=data)

    async def _misc(self, cmd: Command, out: list[str]) -> None:
        f, a = cmd.func, cmd.args
        if f == "clear":
            self.pending = []
            out.append("selection cleared")
        elif f == "list":
            what = (a[0].lower() if a else "groups")
            if what.startswith("gr"):
                out += [f"group {k}: {describe_strips(v)}" for k, v in self.ws.groups.items()] or ["no groups"]
            elif what.startswith("pr"):
                out += [f"preset {f_} {n!r}" for f_, d in self.ws.presets.items() for n in d] or ["no presets"]
            elif what.startswith("ma"):
                out += [f"macro {k}: {len(v)} lines" for k, v in self.ws.macros.items()] or ["no macros"]
            elif what.startswith("va"):
                out += [f"${k} = {v}" for k, v in self.ws.vars.items()] or ["no variables"]
            else:
                raise CommandError("list groups | presets | macros | vars")
        elif f == "setvar":
            if len(a) < 2:
                raise CommandError("setvar $name value")
            self.ws.vars[a[0].lstrip("$")] = " ".join(a[1:])
            self.ws.save()
        elif f == "wait":
            await asyncio.sleep(float(a[0]))
        elif f == "macro":
            await self._macro(a, out)
        elif f == "help":
            out.append(HELP)
        return None

    async def _macro(self, a: list[str], out: list[str]) -> None:
        if not a:
            raise CommandError("macro <name> | macro record <name> | macro end | macro delete <name>")
        sub = a[0].lower()
        if sub == "record" and len(a) > 1:
            self.recording = a[1]
            self.ws.macros[a[1]] = []
            out.append(f"recording macro {a[1]}; 'macro end' stops")
        elif sub == "end":
            out.append(f"macro {self.recording}: {len(self.ws.macros.get(self.recording, []))} lines")
            self.recording = None
            self.ws.save()
        elif sub == "delete" and len(a) > 1:
            self.ws.macros.pop(a[1], None)
            self.ws.save()
        else:
            if a[0] not in self.ws.macros:
                raise CommandError(f"no macro {a[0]!r}")
            out += await self.run_lines(self.ws.macros[a[0]], yes=True)

    def _subst(self, line: str) -> str:
        return re.sub(r"\$(\w+)", lambda m: self.ws.vars.get(m.group(1), m.group(0)), line)


# ---- values ------------------------------------------------------------------------------------
def parse_value(d: NodeDef, raw, *, relative: bool = False):
    """Turn typed text into the value ``d`` takes (dB, Hz with k, %, on/off, colours, enum names)."""
    if not isinstance(raw, str):
        return raw
    t = raw.strip().lower()
    if d.type == "string":
        return raw
    if d.type == "enum":
        items = [str(i[0]) for i in d.items or []]
        names = {str(i[0]).lower(): str(i[0]) for i in d.items or []}
        names.update({str(i[1]).lower(): str(i[0]) for i in d.items or [] if len(i) > 1})
        if t in names:
            return names[t]
        hits = {v for k, v in names.items() if k.startswith(t)}
        if len(hits) == 1:
            return hits.pop()
        raise CommandError(f"{d.path}: {raw!r} is not one of {', '.join(items)}")
    if t in ("on", "true", "yes") and d.type == "int":
        return 1
    if t in ("off", "false", "no") and d.type == "int":
        return 0
    if d.name == "col" and t.replace(" ", "") in COLOR_WORDS:
        return COLOR_WORDS[t.replace(" ", "")]
    if d.type == "fader" and t in ("-inf", "inf", "off", "-oo"):
        return FADER_MIN
    m = _NUM.match(t)
    if not m:
        raise CommandError(f"{d.path}: can't read {raw!r} as a {d.type} value")
    v, unit = float(m.group(1)), (m.group(2) or "").lower()
    if unit == "k":
        v *= 1000
    elif unit == "%":
        if d.min is None or d.max is None:
            raise CommandError(f"{d.path}: % only works for parameters with a fixed range")
        v = v / 100 * (d.max - d.min) + (0 if relative else d.min)
    if d.type == "int":
        v = round(v)
    if d.type == "fenum" and d.items and not relative:
        v = min((float(i[0]) for i in d.items), key=lambda x: abs(x - v))
    return v if relative else _clamp(d, v)


def _clamp(d: NodeDef, v):
    lo, hi = (FADER_MIN, FADER_MAX) if d.type == "fader" else (d.min, d.max)
    if d.type == "fenum" and d.items:
        return min((float(i[0]) for i in d.items), key=lambda x: abs(x - v))
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return round(v) if d.type == "int" else v


def _compare(d: NodeDef, cur, op: str, raw: str) -> bool:
    if d.type in ("string", "enum"):
        hit = fnmatch.fnmatch(str(cur).lower(), raw.lower())
        return hit if op == "==" else not hit if op == "!=" else False
    want = parse_value(d, raw)
    return {"==": cur == want, "!=": cur != want, ">": cur > want, "<": cur < want,
            ">=": cur >= want, "<=": cur <= want}[op]


def _same(a, b) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) < 1e-4
        except (TypeError, ValueError):
            return False
    return a == b


def _fmt(v) -> str:
    if isinstance(v, float):
        return "-inf" if v <= FADER_MIN else f"{v:g}"
    return repr(v) if isinstance(v, str) else str(v)


def _summary(writes: list[Write]) -> list[str]:
    if not writes:
        return ["nothing to change"]
    if len(writes) <= 4:
        return [f"{w.path} {_fmt(w.old)} -> {_fmt(w.new)}" for w in writes]
    return [f"{len(writes)} changes"]


def describe_strips(strips: list[str]) -> str:
    """'/ch/1'..'/ch/8', '/bus/2' -> 'ch 1-8, bus 2'."""
    parts, prev = [], None
    for s in strips:
        m = re.fullmatch(r"/io/(in|out)/\$?(\w+)/(\d+)", s)
        if m:
            kind, n = f"{'input' if m.group(1) == 'in' else 'output'} {m.group(2).lower()}", int(m.group(3))
        else:
            _, kind, n = s.split("/")
            n = int(n)
        if prev and prev[0] == kind and n == prev[2] + 1:
            prev[2] = n
        else:
            prev = [kind, n, n]
            parts.append(prev)
    return ", ".join(f"{k} {a}" if a == b else f"{k} {a}-{b}" for k, a, b in parts)


HELP = """\
Select:   ch 1 thru 8 | ch 1 + 3 | ch 1 thru 16 - 5 | bus 1 thru 4 + main 1 | group drums
Set:      ch 1 thru 8 fader at -10 | fader at - 3 (relative) | fader at -20 thru 0 (spread)
          ch 1 + 3 mute on | ch 5 eq on | ch 1 send 1 thru 4 lvl at -inf | ch 2 dyn thr at -24
Filter:   ch 1 thru 40 if name "Vox*" mute off | if fader > -20
Identity: label ch 1 thru 4 "Tom 1" | color ch 5 red | icon ch 5 at 12   (/channel = channel's own)
Copy:     copy ch 1 at ch 2 thru 4 /only eq,dyn | move ch 1 at ch 5 (swap) | delete ch 3 (init)
Store:    store group drums ch 1 thru 8 | store preset eq "Vocal" /from ch 5 | ch 6 at preset eq "Vocal"
DCA:      assign ch 1 thru 8 dca 2 | unassign ch 3 dca 2
Patch:    ch 1 thru 8 source at lcl 1 | ch 9 thru 12 source at a 1 thru 4 | ch 1 altsource at usb 1 | ch 5 source off
          output lcl 1 thru 8 at bus 1 | output a 1 thru 2 at main 1   (bus/main/mtx count L,R: bus 2 L = 3)
Sources:  ch 1 thru 8 phantom on | ch 1 gain at 30 (on the patched source) | input lcl 1 thru 8 phantom on
          input a 1 mute on | label input lcl 3 "Kick" | info output lcl 1 thru 8 | info ch 1 thru 8 source
Other:    oops [n] | redo | info ch 1 thru 4 [fader] | list groups|presets|macros|vars | clear
Macros:   macro record soundcheck ... macro end | macro soundcheck | setvar $band ch 1 thru 8
End a line with ? for a dry run; /y skips the confirmation for more than 64 changes."""
