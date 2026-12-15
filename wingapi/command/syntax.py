"""Lexer, keyword tables and parser for the WING command line (grandMA2 style).

Keywords ignore case and accept the long form, the fixed short form, or any unique
start of the long form. The parser only builds :class:`Command` objects; it knows
nothing about the console, so it is testable without one.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


class CommandError(ValueError):
    """A line that can't be parsed or carried out; the message is shown to the user."""


# long form -> fixed short forms
FUNCTIONS = {
    "label": ["lb"], "color": ["col", "colour"], "icon": ["ic"], "copy": ["cp"], "move": ["mv"],
    "delete": ["del"], "store": ["st"], "assign": ["as"], "unassign": ["ua"], "oops": ["u", "undo"],
    "redo": [], "info": ["i"], "list": ["ls"], "macro": ["mc"], "clear": ["cl"], "help": ["h"],
    "setvar": ["sv"], "wait": [],
}
OBJECTS = {  # long form -> (path prefix, short forms)
    "channel": ("/ch", ["ch"]), "aux": ("/aux", ["ax"]), "bus": ("/bus", ["b"]),
    "main": ("/main", ["mn"]), "matrix": ("/mtx", ["mtx"]), "dca": ("/dca", ["d"]),
    "mutegroup": ("/mgrp", ["mg", "mgrp"]), "effect": ("/fx", ["fx"]),
    "input": ("/io/in", ["inp"]), "output": ("/io/out", ["out"]),   # followed by a bank: input lcl 1
}
BANKED = ("input", "output")
HELPERS = {
    "thru": ["t", "through", "->"], "at": ["@"], "if": [], "on": [], "off": [], "toggle": ["tg"],
    "inc": [], "dec": [], "preset": ["pr"], "group": ["gr"],
}
# attribute words -> path below a strip (schema child names work too)
ATTRS = {
    "fader": "fdr", "f": "fdr", "mute": "mute", "m": "mute", "solo": "$solo", "s": "$solo",
    "width": "wid", "color": "col", "colour": "col", "level": "lvl", "threshold": "thr",
    "trim": "in/set/trim", "delay": "in/set/dly", "sends": "send", "label": "name",
    "phantom": "vph", "48v": "vph", "gain": "g",          # on the input source, also via a strip's patch
    "source": "in/conn", "src": "in/conn", "altsource": "in/conn", "alt": "in/conn",   # patch
}
PATCH_WORDS = {"source", "src", "altsource", "alt"}
OPTIONS_WITH_LIST = {"only", "not"}


def _table(d) -> dict[str, list[str]]:
    return {k: (v[1] if isinstance(v, tuple) else v) for k, v in d.items()}


def match(word: str, table: dict, prefix: bool = True) -> str | None:
    """Return the long keyword ``word`` stands for in ``table``, or None."""
    w = word.lower()
    t = _table(table)
    for long, shorts in t.items():
        if w == long or w in shorts:
            return long
    if not prefix or len(w) < 2:
        return None
    hits = [long for long in t if long.startswith(w)]
    if len(hits) > 1:
        raise CommandError(f"'{word}' is ambiguous: {', '.join(hits)}")
    return hits[0] if hits else None


def is_attr_word(tok) -> bool:
    return tok is not None and tok.kind == "WORD" and tok.text.lower() in ATTRS


def is_kw(tok, table, prefix=True) -> str | None:
    if tok is None or tok.kind != "WORD":
        return None
    try:
        return match(tok.text, table, prefix)
    except CommandError:
        return None


# ---- lexer ------------------------------------------------------------------
@dataclass
class Tok:
    kind: str   # WORD NUM STR OP SLASH SEMI Q CMP
    text: str


_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<STR>"[^"]*"?)
  | (?P<NUM>[+-]?(?:inf\b|(?:\d+\.?\d*|\.\d+)(?:k|%|db|hz|ms)?(?![\w.])))
  | (?P<ARROW>->)
  | (?P<CMP>==|!=|>=|<=|>|<)
  | (?P<OP>[+-])
  | (?P<SLASH>/[\w]+)
  | (?P<SEMI>;)
  | (?P<AT>@)
  | (?P<Q>\?\s*$)
  | (?P<WORD>[^\s";@/+?]+(?:/[^\s";@?]+)*)
""", re.X | re.I)


def lex(line: str) -> list[Tok]:
    out, pos = [], 0
    while pos < len(line):
        m = _TOKEN.match(line, pos)
        if not m:
            raise CommandError(f"can't read {line[pos:]!r}")
        pos = m.end()
        k = m.lastgroup
        t = m.group()
        if k == "ws":
            continue
        if k == "STR":
            if len(t) < 2 or not t.endswith('"'):
                raise CommandError("missing closing quote")
            out.append(Tok("STR", t[1:-1]))
        elif k == "ARROW":
            out.append(Tok("WORD", "thru"))
        elif k == "AT":
            out.append(Tok("WORD", "at"))
        elif k == "SLASH":
            out.append(Tok("SLASH", t[1:].lower()))
        elif k == "Q":
            out.append(Tok("Q", "?"))
        else:
            out.append(Tok(k, t))
    return out


# ---- highlighting -------------------------------------------------------------
_SPAN_CLASS = {"ws": "", "STR": "string", "NUM": "number", "ARROW": "keyword", "CMP": "operator",
               "OP": "operator", "AT": "keyword", "SLASH": "option", "SEMI": "operator", "Q": "dryrun"}


def _word_class(word: str, first: bool) -> str:
    if word.startswith("$"):
        return "variable"
    try:
        if first and (match(word, FUNCTIONS, prefix=False)
                      or (word.lower() not in ATTRS and match(word, FUNCTIONS))):
            return "function"
        if word.lower() in ATTRS:
            return "attribute"
        if match(word, HELPERS, prefix=False):
            return "keyword"
        if match(word, OBJECTS):
            return "object"
    except CommandError:      # ambiguous prefix, still being typed
        pass
    return "word"


def _try_match(word: str, table: dict) -> str | None:
    try:
        return match(word, table)
    except CommandError:
        return None


def spans(line: str) -> list[tuple[str, str]]:
    """Split ``line`` into (class, text) pieces for syntax colouring. Never raises:
    text the lexer can't read, or an unclosed string, comes back as class "error"."""
    out, pos, first, banked = [], 0, True, False
    while pos < len(line):
        m = _TOKEN.match(line, pos)
        if not m:
            out.append(("error", line[pos:]))
            break
        pos = m.end()
        k, t = m.lastgroup, m.group()
        if k == "WORD" and banked:
            cls = "object"        # the bank in "input lcl 1"
        elif k == "WORD":
            cls = _word_class(t, first)
        elif k == "STR" and (len(t) < 2 or not t.endswith('"')):
            cls = "error"
        else:
            cls = _SPAN_CLASS[k]
        out.append((cls, t))
        if k != "ws":
            first = k == "SEMI"
            banked = cls == "object" and not banked and _try_match(t, OBJECTS) in BANKED
    return out


# ---- AST----------------------------------------------------------------------
@dataclass
class Term:
    op: str                       # "+" add, "-" remove
    obj: str | None = None        # long object name
    ids: list = field(default_factory=list)   # [(a, b)], b None = open range, a == b single
    group: str | None = None
    bank: str | None = None       # input/output bank as typed: "lcl", "a", ...


@dataclass
class Value:
    kind: str                     # abs rel spread toggle preset text signal
    a: object = None
    b: object = None
    name: str | None = None       # preset name


@dataclass
class Cond:
    attr: list
    op: str
    value: str


@dataclass
class Command:
    func: str                                   # set label color icon copy ...
    sel: list[Term] | None = None
    attr: list | None = None                    # ["send", [1, 2], "lvl"]
    value: Value | None = None
    cond: Cond | None = None
    target: list[Term] | None = None            # copy/move destination, assign dca ids
    opts: dict = field(default_factory=dict)
    args: list[str] = field(default_factory=list)


@dataclass
class Line:
    commands: list[Command]
    dry_run: bool = False


# ---- parser -------------------------------------------------------------------
class _P:
    def __init__(self, toks: list[Tok]):
        self.t, self.i = toks, 0

    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else None

    def take(self):
        tok = self.peek()
        if tok is None:
            raise CommandError("line ends too early")
        self.i += 1
        return tok

    def helper(self, name, k=0) -> bool:
        return is_kw(self.peek(k), HELPERS, prefix=False) == name

    def done(self) -> bool:
        return self.i >= len(self.t)

    # ids: 1 | 1 thru 8 | 5 thru
    def int_(self) -> int:
        tok = self.take()
        if tok.kind != "NUM" or not re.fullmatch(r"\+?\d+", tok.text):
            raise CommandError(f"expected a number, got {tok.text!r}")
        return int(tok.text)

    def idrange(self) -> tuple:
        a = self.int_()
        if self.helper("thru"):
            self.i += 1
            nxt = self.peek()
            if nxt is not None and nxt.kind == "NUM" and re.fullmatch(r"\+?\d+", nxt.text):
                return (a, self.int_())
            return (a, None)
        return (a, a)

    def selection(self) -> list[Term]:
        terms: list[Term] = []
        op = "+"
        while not self.done():
            tok = self.peek()
            obj = None if is_attr_word(tok) else is_kw(tok, OBJECTS)
            if obj and (not terms or op is not None):
                self.i += 1
                bank = None
                if obj in BANKED:
                    if self.peek() is None or self.peek().kind != "WORD":
                        raise CommandError(f"{obj} needs a bank, like '{obj} lcl 1'")
                    bank = self.take().text
                terms.append(Term(op, obj, [self.idrange()], bank=bank))
            elif self.helper("group") and (not terms or op is not None):
                self.i += 1
                g = self.take()
                terms.append(Term(op, group=g.text))
            elif tok.kind == "NUM" and terms and re.fullmatch(r"[+-]?\d+", tok.text):
                # "1 + 3", "1+3", "1 thru 16 -5": glued signs act as operators here
                if tok.text[0] in "+-":
                    op = tok.text[0]
                    tok.text = tok.text[1:]
                elif op is None:
                    break
                last = next((t for t in reversed(terms) if t.obj), None)
                if last is None:
                    raise CommandError("a number needs an object first, like 'ch 3'")
                terms.append(Term(op, last.obj, [self.idrange()], bank=last.bank))
            elif tok.kind == "OP" and terms:
                self.i += 1
                op = tok.text
                continue
            else:
                break
            op = None
        return terms

    def attr(self) -> list:
        parts: list = []
        stop = {"at", "inc", "dec", "on", "off", "toggle", "if", "preset"}
        while not self.done():
            tok = self.peek()
            if tok.kind == "WORD" and is_kw(tok, HELPERS, prefix=False) not in stop | {"thru"}:
                parts.extend(p for p in tok.text.split(".") if p)
                self.i += 1
                if tok.text.lower() in PATCH_WORDS:
                    break             # a signal follows: "source lcl 1"
            elif tok.kind == "NUM" and parts and re.fullmatch(r"\d+", tok.text):
                start = self.i
                a, b = self.idrange()
                nxt = self.peek()
                if nxt is None or nxt.kind == "SLASH" or self.helper("if"):
                    self.i = start    # nothing follows, so it's the value: "fader 10"
                    break
                if b is None:
                    raise CommandError("open 'thru' isn't allowed inside a parameter")
                parts.append(list(range(a, b + 1)))
            else:
                break
        return parts

    def value(self) -> Value | None:
        tok = self.peek()
        if tok is None:
            return None
        h = is_kw(tok, HELPERS, prefix=False)
        if h in ("on", "off"):
            self.i += 1
            return Value("abs", h)
        if h == "toggle":
            self.i += 1
            return Value("toggle")
        if h in ("inc", "dec"):
            self.i += 1
            n = self.take().text
            return Value("rel", n.lstrip("+") if h == "inc" else "-" + n.lstrip("+"))
        if tok.kind == "STR":
            self.i += 1
            return Value("text", tok.text)
        if h == "at":                 # optional, as on grandMA: "fader -10" = "fader at -10"
            self.i += 1
        elif tok.kind == "SLASH" or h == "if":
            return None
        tok = self.take()
        if tok.kind == "OP":
            n = self.take()
            return Value("rel", n.text if tok.text == "+" else "-" + n.text)
        if is_kw(tok, HELPERS, prefix=False) == "preset":
            fam = self.take().text
            return Value("preset", fam, name=self.take().text)
        if is_kw(tok, HELPERS, prefix=False) in ("on", "off"):
            return Value("abs", tok.text.lower())
        if tok.kind == "STR":
            return Value("text", tok.text)
        if self.helper("thru"):
            self.i += 1
            return Value("spread", tok.text, self.take().text)
        nxt = self.peek()
        if tok.kind == "WORD" and nxt is not None and nxt.kind == "NUM" and re.fullmatch(r"\+?\d+", nxt.text):
            a, b = self.idrange()       # a signal to patch: "at lcl 1", "at a 1 thru 8"
            return Value("signal", a, b, name=tok.text)
        return Value("abs", tok.text)

    def cond(self) -> Cond | None:
        if not self.helper("if"):
            return None
        self.i += 1
        attr = self.attr()
        op = "=="
        if self.peek() is not None and self.peek().kind == "CMP":
            op = self.take().text
        tok = self.take()
        return Cond(attr, op, tok.text)

    def options(self, cmd: Command) -> None:
        while not self.done() and self.peek().kind == "SLASH":
            name = self.take().text
            if name in OPTIONS_WITH_LIST:
                cmd.opts[name] = [s for s in self.take().text.lower().split(",") if s]
            elif name == "from":
                cmd.opts[name] = self.selection()
            else:
                cmd.opts[name] = True

    def rest_text(self) -> list[str]:
        out = []
        while not self.done() and self.peek().kind != "SLASH":
            out.append(self.take().text)
        return out


def _parse_command(toks: list[Tok]) -> Command:
    p = _P(toks)
    first = p.peek()
    func = None
    if first and first.kind == "WORD":
        func = match(first.text, FUNCTIONS, prefix=False) or (None if is_attr_word(first) else match(first.text, FUNCTIONS))
    # "color" and "label" double as attribute words after a selection; only a leading word is a function
    if func:
        p.i += 1
    else:
        func = "set"
    cmd = Command(func)
    if func == "set":
        cmd.sel = p.selection() or None
        cmd.cond = p.cond()
        cmd.attr = p.attr() or None
        cmd.value = p.value()
        if cmd.cond is None:
            cmd.cond = p.cond()
    elif func in ("label", "color", "icon"):
        cmd.sel = p.selection() or None
        cmd.cond = p.cond()
        if p.helper("at"):
            p.i += 1
        tok = p.take()
        cmd.value = Value("text", tok.text)
    elif func in ("copy", "move"):
        cmd.sel = p.selection()
        if p.helper("at"):
            p.i += 1
        cmd.target = p.selection()
        if not cmd.target:
            raise CommandError(f"{func} needs a destination: {func} ch 1 at ch 2")
    elif func == "delete":
        cmd.sel = p.selection() or None
        cmd.cond = p.cond()
    elif func == "store":
        what = p.take()
        kind = is_kw(what, HELPERS)
        if kind == "group":
            cmd.args = ["group", p.take().text]
        elif kind == "preset":
            cmd.args = ["preset", p.take().text, p.take().text]
        else:
            raise CommandError("store what? 'store group 1' or 'store preset eq \"Vocal\"'")
        cmd.sel = p.selection() or None
    elif func in ("assign", "unassign"):
        cmd.sel = p.selection() or None
        obj = is_kw(p.peek(), OBJECTS)
        if obj not in ("dca", "mutegroup"):
            raise CommandError(f"{func} needs 'dca N' or 'mutegroup N'")
        p.i += 1
        cmd.target = [Term("+", obj, [p.idrange()])]
    elif func == "info":
        cmd.sel = p.selection() or None
        cmd.attr = p.attr() or None
    else:  # oops redo list macro clear help setvar wait
        cmd.args = p.rest_text()
    p.options(cmd)
    if not p.done():
        raise CommandError(f"don't know what to do with {p.peek().text!r}")
    return cmd


def parse(line: str) -> Line:
    toks = lex(line)
    dry = bool(toks) and toks[-1].kind == "Q"
    if dry:
        toks = toks[:-1]
    cmds, cur = [], []
    for t in toks + [Tok("SEMI", ";")]:
        if t.kind == "SEMI":
            if cur:
                cmds.append(_parse_command(cur))
            cur = []
        else:
            cur.append(t)
    return Line(cmds, dry)
