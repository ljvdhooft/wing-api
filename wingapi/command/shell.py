"""Interactive shell for the command line: ``wing cmd``.

Uses prompt_toolkit when installed (completion, status bar, history search),
otherwise readline. Up/down recall earlier lines in both; history is kept in
``~/.config/wingapi/history``.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from .engine import COLORS, PATCH_ATTRS, Engine
from .syntax import ATTRS, BANKED, FUNCTIONS, HELPERS, OBJECTS, CommandError, lex, match, spans

HISTORY = Path.home() / ".config" / "wingapi" / "history"
# prompt_toolkit styles for the classes syntax.spans() returns; ANSI names follow the terminal theme
STYLE = {
    "function": "bold ansiblue", "object": "ansigreen", "attribute": "ansiyellow",
    "keyword": "ansimagenta", "number": "ansicyan", "string": "ansibrightgreen",
    "operator": "bold", "option": "ansibrightcyan", "variable": "ansibrightmagenta",
    "dryrun": "bold ansiyellow", "error": "ansired underline",
    "bottom-toolbar": "noreverse bg:#262626 #808080", "toolbar.key": "bg:#262626 #6c6c6c",
    "toolbar.value": "bg:#262626 #bcbcbc",
    "prompt": "bold ansicyan", "prompt.sel": "ansiyellow", "prompt.arrow": "ansibrightblack",
    "out.path": "ansiblue", "out.old": "ansibrightblack", "out.arrow": "ansibrightblack",
    "out.new": "bold ansigreen", "out.strip": "ansigreen", "out.key": "ansibrightblack", "out.error": "ansired",
}


def _words(table) -> list[str]:
    out = []
    for k, v in table.items():
        out.append(k)
        out += v[1] if isinstance(v, tuple) else v
    return out


class Context:
    """What the text before the cursor refers to, for completion and the status bar."""

    def __init__(self, engine: Engine, text: str):
        self.e, self.strip, self.parts, self.prev = engine, None, [], None
        try:
            toks = lex(text.rsplit(";", 1)[-1])
        except CommandError:
            toks = []
        if not re.search(r"\s$", text) and toks:
            toks = toks[:-1]          # the word being typed
        self.prev = toks[-1].text.lower() if toks else None
        obj = bank = None
        after_at = False
        for i, t in enumerate(toks):
            low = t.text.lower()
            kw_obj = None if low in ATTRS else _try(match, t.text, OBJECTS)
            if t.kind == "WORD" and obj in BANKED and bank is None and self.strip is None:
                bank = _bank_dir(engine, obj, t.text)
            elif t.kind == "WORD" and kw_obj and self.strip is None:
                obj = kw_obj
            elif t.kind == "NUM" and obj and self.strip is None and (bank or obj not in BANKED):
                self.strip = f"{bank or OBJECTS[obj][0]}/{int(float(t.text.lstrip('+-')))}"
            elif low in ("at", "@", "if", "on", "off"):
                after_at = after_at or low in ("at", "@")
            elif self.strip and not self.parts and (t.kind == "NUM" or kw_obj and toks[i - 1].kind == "OP"
                                                     or _try(match, toks[i - 1].text, OBJECTS) in BANKED):
                continue          # more of the selection: "thru 8", "+ 3", "+ bus 2", "+ input a 2"
            elif self.strip and not after_at and t.kind in ("WORD", "NUM") and _try(match, t.text, HELPERS, False) is None:
                self.parts.append([int(t.text)] if t.kind == "NUM" and t.text.isdigit() else t.text)
        if self.strip is None and engine.pending:
            self.strip = engine.pending[0]

    def node(self):
        if not self.strip or not self.parts:
            return None
        try:
            ds = self.e.resolve_attr(self.strip, self.parts)
            return ds[0] if ds else None
        except CommandError:
            return None

    def children(self) -> list[str]:
        if not self.strip:
            return []
        base = self.strip
        for p in self.parts:
            for part in ([str(p[0])] if isinstance(p, list) else ATTRS.get(p.lower(), p).split("/")):
                base = _try(self.e._child, base, part)
                if base is None:
                    return []
        kids = [d.name for d in self.e.schema.children(base)]
        return kids + ([a for a in ATTRS if not self.parts] if kids else [])


def _banks(engine: Engine, obj: str) -> list[str]:
    return [d.name.lstrip("$").lower() for d in engine.schema.children(OBJECTS[obj][0])]


def _bank_dir(engine: Engine, obj: str, word: str) -> str | None:
    """``/io/in/LCL`` for 'input lcl', or None for a bank that doesn't exist."""
    io = OBJECTS[obj][0].rsplit("/", 1)[1]
    b = _try(engine._bank, word, [x.upper() for x in _banks(engine, obj)])
    return b and engine._bank_dir(io, b)


def _try(fn, *a):
    try:
        return fn(*a)
    except CommandError:
        return None


def candidates(engine: Engine, text: str) -> list[str]:
    ctx = Context(engine, text)
    prev = ctx.prev
    ws = engine.ws
    if prev in (None, ";"):
        return _words(FUNCTIONS) + _words(OBJECTS) + list(ATTRS) + ["group"]
    if prev in ("group", "gr"):
        return list(ws.groups)
    if prev in ("macro", "mc"):
        return list(ws.macros) + ["record", "end", "delete"]
    if prev in ("preset", "pr"):
        return list(ws.presets) + ["eq", "gate", "dyn", "sends", "strip"]
    if prev in ("list", "ls"):
        return ["groups", "presets", "macros", "vars"]
    if prev in ws.presets and text.rstrip().split()[-2:-1] in (["preset"], ["pr"]):
        return list(ws.presets[prev])
    if prev in ("color", "col", "colour"):
        return _words(OBJECTS)
    if prev in ("input", "inp", "output", "out"):
        return _banks(engine, match(prev, OBJECTS))
    if prev in ("at", "@") and (any(str(p).lower() in PATCH_ATTRS for p in ctx.parts)
                                or (ctx.strip or "").startswith("/io/out/") and not ctx.parts):
        return _banks(engine, "input") + ["off"]
    if prev in ("at", "@"):
        d = ctx.node()
        if d is None:
            return ["preset"]
        if d.type == "enum":
            return [str(i[0]) for i in d.items or []]
        if d.name == "col":
            return [c.replace(" ", "") for c in COLORS]
        if d.type == "int" and d.min == 0 and d.max == 1:
            return ["on", "off"]
        return ["-inf", "0"] if d.type == "fader" else ["+", "-"]
    words = ["thru", "at", "if", "+", "-", "on", "off", "toggle"]
    return ctx.children() + words + _words(OBJECTS)


def toolbar(engine: Engine, text: str) -> list[tuple[str, str]]:
    bits = []
    if engine.client.read_only:
        bits.append(("read-only", "dry runs only"))
    if engine.pending:
        bits.append(("selected", engine.prompt_selection))
    if engine.recording:
        bits.append(("recording macro", engine.recording))
    d = Context(engine, text).node()
    if d is not None:
        rng = ""
        if d.type == "fader":
            rng = "-inf..+10 dB"
        elif d.items:
            rng = " | ".join(str(i[0]) for i in d.items[:8]) + (" ..." if len(d.items) > 8 else "")
        elif d.min is not None:
            rng = f"{d.min:g}..{d.max:g} {d.unit}".strip()
        bits.append((d.path, f"{d.long_name or d.name}  {rng}"))
    bits = bits or [("help", "list of commands"), ("↑/↓", "history"), ("?", "at the end: dry run")]
    return [x for k, v in bits for x in (("class:toolbar.key", f" {k} "), ("class:toolbar.value", f"{v}  "))]


def decorate(line: str) -> list[tuple[str, str]]:
    """prompt_toolkit fragments for one output line."""
    if line.startswith("! "):
        return [("class:out.error", line)]
    m = re.fullmatch(r"(\s*)(/\S+?)(:? )(.*) -> (.*)", line)
    if m:   # a change: "/ch/1/fdr -10 -> -3"
        return [("", m[1]), ("class:out.path", m[2]), ("", m[3]), ("class:out.old", m[4]),
                ("class:out.arrow", " -> "), ("class:out.new", m[5])]
    m = re.fullmatch(r"(\S.*?)(\s{2,})(\S+=.*)", line)
    if m:   # an info row: "ch 1         fdr=-10  mute=0"
        out = [("class:out.strip", m[1]), ("", m[2])]
        for part in re.split(r"(\S+=)", m[3]):
            out.append(("class:out.key" if part.endswith("=") else "", part))
        return out
    return [("", line)]


def _print(lines, show=print):
    """Last line first, so the first result ends up right above the prompt."""
    for ln in reversed(lines):
        show(ln)


async def run_shell(engine: Engine) -> None:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    try:
        from prompt_toolkit import PromptSession, print_formatted_text
        from prompt_toolkit.formatted_text import FormattedText
        from prompt_toolkit.completion import Completer, Completion
        from prompt_toolkit.history import FileHistory
        from prompt_toolkit.lexers import Lexer
        from prompt_toolkit.styles import Style
    except ImportError:
        return await _readline_shell(engine)

    class C(Completer):
        def get_completions(self, document, complete_event):
            word = document.get_word_before_cursor(WORD=True)
            for c in candidates(engine, document.text_before_cursor):
                if c.lower().startswith(word.lower()):
                    yield Completion(c, -len(word))

    class L(Lexer):
        def lex_document(self, document):
            lines = [[(f"class:{c}" if c else "", t) for c, t in spans(ln)] for ln in document.lines]
            return lambda i: lines[i]

    style = Style.from_dict(STYLE)
    session = PromptSession(history=FileHistory(str(HISTORY)), completer=C(), complete_while_typing=False,
                            lexer=L(), style=style,
                            bottom_toolbar=lambda: toolbar(engine, session.default_buffer.text))

    async def ask(q: str) -> str:
        return await session.prompt_async(f"{q} ")

    async def confirm(q: str) -> bool:
        return (await ask(f"{q} [y/N]")).strip().lower() in ("y", "yes")

    engine.confirm = confirm
    while True:
        sel = engine.prompt_selection
        try:
            line = await session.prompt_async([("class:prompt", "wing"), ("class:prompt.sel", f"[{sel}]" if sel else ""),
                                               ("class:prompt.arrow", "> ")])
        except (EOFError, KeyboardInterrupt):
            return
        if line.strip() in ("exit", "quit"):
            return
        await _one(engine, line, ask, lambda ln: print_formatted_text(FormattedText(decorate(ln)), style=style))


async def _one(engine: Engine, line: str, ask, show=print) -> None:
    try:
        m = re.match(r"\s*(macro|mc)\s+(\S+)\s*$", line, re.I)
        if m and m.group(2).lower() not in ("end",) and m.group(2) in engine.ws.macros:
            _print(await engine.run_lines(engine.ws.macros[m.group(2)], yes=True, ask=ask), show)
        else:
            _print(await engine.execute(line), show)
    except CommandError as ex:
        show(f"! {ex}")
    except (ValueError, KeyError, PermissionError) as ex:
        show(f"! {ex}")


async def _readline_shell(engine: Engine) -> None:
    try:
        import readline
        try:
            readline.read_history_file(HISTORY)
        except OSError:
            pass
        readline.set_completer(lambda text, state: (
            [c + " " for c in candidates(engine, readline.get_line_buffer()) if c.startswith(text)] + [None])[state])
        readline.set_completer_delims(" ;")
        readline.parse_and_bind("tab: complete")
    except ImportError:
        readline = None
    loop = asyncio.get_running_loop()

    async def ask(q: str) -> str:
        return await loop.run_in_executor(None, input, f"{q} ")

    async def confirm(q: str) -> bool:
        return (await ask(f"{q} [y/N]")).strip().lower() in ("y", "yes")

    engine.confirm = confirm
    try:
        while True:
            sel = engine.prompt_selection
            try:
                line = await ask(f"wing[{sel}]>" if sel else "wing>")
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if line.strip() in ("exit", "quit"):
                return
            await _one(engine, line, ask)
    finally:
        if readline:
            readline.write_history_file(HISTORY)
