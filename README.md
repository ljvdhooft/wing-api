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
