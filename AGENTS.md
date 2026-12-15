# Agent guide

Instructions for LLM agents that operate a Behringer WING through this repo, or work on its code.

## Operating a console

Use the `wing` CLI from the shell; every call is one-shot (~0.3 s) and prints JSON with `--json`.

```sh
wing discover --json                                   # consoles on the LAN
wing cmd --json "ch 1 thru 8 fader -10 ?"              # dry run: what would change
wing cmd --json "ch 1 thru 8 fader -10"                # do it
wing cmd --json "oops"                                 # undo the last line (works across calls)
wing cmd --json "info ch 1 thru 8"                     # names, faders, mutes, sources
wing get --json /ch/1/fdr /ch/1/mute                   # raw parameters
wing ls --json /ch/1                                   # what's below a node: types, ranges, enum items
```

- **A real desk may be running a live show.** Unless the user says otherwise: dry-run first (end the line with
  `?`), show the user what will change, then run it. Use `--read-only` when you only need to look.
- Practise against the emulator, not a desk: `wing emulate --bind 127.0.0.1 &`, then `--host 127.0.0.1`.
- The console comes from `--host`, else `$WING_HOST`, else discovery (fails if zero or several answer).
- `wing cmd --json` returns `{"ok", "error", "output", "changes": [{path, old, new, applied}], "info": [...]}`;
  exit code 1 on error. More than 64 changes is refused without `--yes`.
- Undo history is kept per console. `oops` refuses when a value was changed since (e.g. on the desk);
  `oops /force` overrides. Prefer asking the user over forcing.
- Command syntax: `wing cmd help`, and the "Command line" section of README.md. Values are console units
  (dB, Hz, %); `-inf` mutes a fader.

## Working on the code

```sh
uv venv && uv pip install -e ".[cli]"
python -m unittest discover -s tests     # unit + emulator tests (live ones skip without WING_HOST)
uvx ruff check .
```

- `wingapi/` library is stdlib-only; prompt_toolkit is only used by `wingapi/command/shell.py` (the `[cli]` extra).
- `wingapi/command/`: `syntax.py` (lexer/parser, no console knowledge), `engine.py` (no terminal code),
  `shell.py` (interactive UI). `wingapi/cli.py` is the `wing` entry point.
- `wingapi/emulator/`: the emulator; `tests/test_cli.py` and `tests/test_command.py` run against it on free ports.
- New behaviour gets a test against the emulator. Never write to a real desk from tests unless `WING_WRITE=1`.
- Python 3.10+ (CI runs the latest, 3.15).
