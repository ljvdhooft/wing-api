# wingapi

Python API hub core for the Behringer WING: native TCP (port 2222) and OSC (UDP 2223) clients
behind one interface, a generic OSC library, and later an emulator and MIDI/GPIO. Stdlib-only.

Plan: https://claude.ai/artifact/JiP1s5JHfUTpfqu1LtK47p

## Quick start

```python
import asyncio
from wingapi import connect

async def main():
    c = await connect("10.0.0.129", read_only=False)   # transport="osc" for OSC; read_only=True by default
    print(await c.get("/ch/1/fdr"))
    c.on_change("/ch/*/fdr", lambda ch: print(ch.path, ch.value))
    await c.set("/ch/1/mute", 1)
    async with c.meters({"ch": range(1, 9)}) as m:
        async for frame in m:
            print(frame.values[("ch", 1)]); break
    await c.close()

asyncio.run(main())
```

Blocking use: `from wingapi.sync import Wing; w = Wing("10.0.0.129"); w.get("/ch/1/fdr")`.

CLI (`pip install -e .` or `python -m wingapi.cli`, host from `--host` or `$WING_HOST`):
`wing discover`, `wing get /ch/1/fdr`, `wing set /ch/1/fdr -10 --write`, `wing ls /ch/1`,
`wing watch '/ch/**'`, `wing meters ch 1-8`, `wing walk -o schema.json.gz`.

## Command line (grandMA2 style)

`wing cmd --write` opens an interactive shell; `wing cmd --write "ch 1 thru 8 fader at -10"` runs one line and
`wing cmd --write -f prep.wcl` a script (one undo step). Plan: https://claude.ai/artifact/Nbu6iQt6DDXkMmGtCY4MAg

```
ch 1 thru 8 fader at -10          ch 1 thru 8 fader at - 3 (relative)   ch 1 thru 5 fader at -20 thru 0 (spread)
ch 1 + 3 mute on                  ch 1 thru 16 - 5 send 1 thru 4 lvl at -inf
label ch 1 thru 4 "Tom 1"         color ch 5 red        ch 1 thru 40 if name "Vox*" dyn thr at -24
copy ch 1 at ch 2 thru 4 /only eq,dyn     move ch 1 at ch 5 (swap)     delete ch 3 (initialize)
store group drums ch 1 thru 8     group drums mute off  store preset eq Vocal /from ch 5   ch 6 at preset eq Vocal
assign ch 1 thru 8 dca 2          oops / redo           info ch 1 thru 4      macro record x ... macro end
ch 1 thru 8 source at lcl 1       ch 1 altsource at usb 1   ch 5 source off     info ch 1 thru 8 source
ch 1 thru 8 phantom on            ch 1 gain at 30       input a 1 thru 16 phantom on    input lcl 3 mute on
output lcl 1 thru 8 at bus 1      output a 1 thru 2 at main 1                    info output lcl 1 thru 8
```

Phantom and gain belong to the input source (`/io/in/<bank>/<n>`); on a channel they go to the source it is
patched to. Patching from one signal counts up (`ch 1 thru 8 source at lcl 1` = lcl 1-8); a range patches one
to one. Mixer signals in the output patch count left and right separately, as on the console: bus 1 is
`bus 1` (L) and `bus 2` (R), bus 2 starts at `bus 3`.

Keywords take the long form, a fixed short form or any unique start (`channel 1 through 8 fader at -10` =
`ch 1 t 8 f @ -10`).
`at` may be left out, as on grandMA: `ch 1 fader -10`, `ch 1 source lcl 1`, `copy ch 1 ch 2`, `output lcl 1 bus 1`. A line ending in `?` is a dry run; more than 64 changes asks first (`/y` skips).
A select-only line (`ch 9 thru 12`) is kept for the next command, then cleared. `pip install -e .[cli]` adds
prompt_toolkit for tab completion and a status bar; without it the shell uses readline. Groups, presets, macros
and variables live in `~/.config/wingapi/workspace.json`, history in `~/.config/wingapi/history`.
The engine (`wingapi.command.Engine(client).execute(line)`) has no terminal code, for use from the hub.

## Tests

```
python3 -m unittest discover -s tests                     # unit tests only
WING_HOST=10.0.0.129 python3 -m unittest discover -s tests              # + live reads
WING_HOST=10.0.0.129 WING_WRITE=1 python3 -m unittest discover -s tests # + writes (restored)
```

## Notes

- The schema (`wingapi/data/schema-<fw>.json.gz`) is the console's own tree, walked in ~4 s.
  Plugin parameters are named after the selected model, so call `client.refresh("/ch/1/dyn")`
  after changing a model.
- The console pushes change events only to connections that have selected the control channel;
  the client does this on connect. Writes are not echoed to the writer, so the client emits them
  locally with `Change.source == "self"`.

- OSC quirks (firmware 3.1-0): ints are reported relative to their minimum (`/ch/1/col` = 1 arrives
  as 0) and enums as an index in events; the OSC client corrects both. The OSC event subscriber is
  not sent changes made over OSC. Only one OSC subscriber per console; meters are native-only.
- `wingapi.osc` is a generic OSC 1.0 library (messages, bundles, patterns, async UDP client/server)
  with no WING code, for talking to other OSC applications.

## Emulator

`wing emulate` serves the native TCP protocol (2222), OSC (2223), UDP discovery and synthetic meters
from a snapshot of a real console (`wingapi/data/snapshot-3.1-0.json.gz`, taken from the Compact).
Writes are validated like the console does and fanned out as events to the other clients.
`wing snapshot --write -o file.json.gz` takes a new snapshot (`--write` also measures the fader curve on
`/ch/40/fdr` and restores it). In code: `Emulator(...).desk_set(path, value)` simulates a change on the
desk; `drop_clients()` and `set_delay()` inject faults.

Fidelity, checked against the console on 400 random parameters: every value matches; 375/392 OSC replies
are byte-identical. Known gaps: the OSC text form of some floats (`1k50` vs `1499.8`, decimals), the raw
0..1 position of some non-linear parameters (EQ gain), linked parameters beyond the `$fdr/$mute/$name/$col/$icon`
linked values in `wingapi/emulator/rules.py` (recorded on the console and replayed by tests: source-linked
names/colours/icons, solo LEDs and `/$stat/solo`), DCA and mute-group offsets, stereo links, scene recall and other actions with side effects.

### Connecting apps (verified)

- WING Edit: native protocol over plain TCP 2222.
- WING-Q / WING Copilot: native protocol over a WebSocket on port 2222 (HTTP upgrade, then binary
  frames). The emulator matches the console's behaviour measured on the Compact: frames of at most
  1400 bytes, node reads answered with every value below the node, idle clients dropped after ~15 s.
- `wing emulate` starts from an initialized show (`--state snapshot` for the captured show); run with
  `--log-level debug` to see every discovery request and WebSocket frame.

## Layout (so far)

- `prototypes/` – throwaway scripts that proved the protocol against a WING Compact (fw 3.1-0)
  - `proto.py` – native framing, token decoder, node-definition parser, gets
  - `proto_meters.py` – channel-3 meter subscription over UDP
  - `osc_probe.py` – OSC gets on UDP 2223
  - `write_test.py` – OSC set -> TCP event, TCP set -> OSC readback, values restored afterwards
- `reference/wapi-3.0.5-tokens.tsv` – index, path, hash, type of all 38,516 nodes, dumped from
  pmaillot/wapi 3.0.5 (GPL-2.0); used only to cross-check the schema the console reports
- `reference/wapi-tools/` – C programs used to run wapi on Alpine (musl shim, wire tap, token dump)

## Discovery

Send `WING?` to UDP port 2222 (unicast or broadcast). Reply:
`WING,<ip>,<name>,<model>,<serial>,<firmware>`
