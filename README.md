# wingapi

Control a Behringer WING digital mixer from Python or the terminal.

- **`wing cmd`**: a grandMA2-style command line for the desk (`ch 1 thru 8 fader -10`, undo, macros, presets)
- **`wing get / set / ls / watch / meters`**: quick parameter access from the shell
- **`wing emulate`**: a WING emulator that WING Edit, WING-Q and Copilot connect to, for working without a desk
- **`wingapi`**: an asyncio library over the native TCP protocol (port 2222) and OSC (UDP 2223), with a blocking
  wrapper. The library itself needs only the standard library.

Tested against a WING Compact on firmware 3.1-0. Python 3.10+.

## Install

```sh
pipx install "wingapi[cli] @ git+ssh://git@github.com/ljvdhooft/wing-api.git"
# or
uv tool install "wingapi[cli] @ git+ssh://git@github.com/ljvdhooft/wing-api.git"
```

`[cli]` adds prompt_toolkit for tab completion, syntax colouring and the status bar in `wing cmd`; without it the
shell falls back to readline. As a library dependency, drop `[cli]`. Upgrade with `pipx upgrade wingapi` /
`uv tool upgrade wingapi`.

## Finding the console

Every command that talks to a desk takes `--host`. Without it, `$WING_HOST` is used, and without that the console
is found on the network: if exactly one WING answers it is used, otherwise the ones that answered are listed.

```sh
wing discover                 # list consoles on the LAN
export WING_HOST=10.0.0.129   # pin one
```

## Writing

`wing set` and `wing cmd` write to the console. `--read-only` (anywhere on the line) blocks every write; `wing cmd`
then still does dry runs. `get`, `ls`, `watch`, `meters` and `walk` always connect read-only. The Python library
is the other way round: `connect()` is read-only unless you pass `read_only=False`.

## Command line (grandMA2 style)

`wing cmd` opens an interactive shell; `wing cmd "ch 1 thru 8 fader -10"` runs one line and `wing cmd -f prep.wcl`
a script (one undo step).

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

- Keywords take the long form, a fixed short form or any unique start (`channel 1 through 8 fader at -10` =
  `ch 1 t 8 f @ -10`).
- `at` may be left out, as on grandMA: `ch 1 fader -10`, `ch 1 source lcl 1`, `copy ch 1 ch 2`,
  `output lcl 1 bus 1`.
- A line ending in `?` is a dry run; more than 64 changes asks first (`/y` or `--yes` skips).
- A select-only line (`ch 9 thru 12`) is kept for the next command, then cleared.
- Phantom and gain belong to the input source (`/io/in/<bank>/<n>`); on a channel they go to the source it is
  patched to. Patching from one signal counts up (`ch 1 thru 8 source at lcl 1` = lcl 1-8); a range patches one
  to one. Mixer signals in the output patch count left and right separately, as on the console: bus 1 is
  `bus 1` (L) and `bus 2` (R), bus 2 starts at `bus 3`.
- Groups, presets, macros and variables live in `~/.config/wingapi/workspace.json`, history in
  `~/.config/wingapi/history`. Undo history is kept per console in `~/.config/wingapi/undo/`, so `oops` works
  across runs; it refuses if a value was changed since (`oops /force` overrides).
- `wing cmd --json "..."` prints the output, every change (path, old, new, applied) and `info` rows as JSON.
  For scripts and LLM agents; see [AGENTS.md](AGENTS.md).

## Other commands

```sh
wing get /ch/1/fdr /ch/1/mute     # read
wing set /ch/1/fdr -10            # write
wing --host 10.0.0.129 --port 2222 get /ch/1/fdr   # explicit console and port
wing ls /ch/1                     # children of a node, with types and ranges
wing watch '/ch/**'               # print changes as they happen
wing meters ch 1-8                # live meter levels
wing walk -o schema.json.gz       # dump the console's full schema
```

`get`, `ls` and `discover` take `--json`. `python -m wingapi` works wherever `wing` isn't on the PATH.

## Library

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
The command-line engine has no terminal code: `wingapi.command.Engine(client).execute(line)`.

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
- Discovery: send `WING?` to UDP port 2222 (unicast or broadcast). Reply:
  `WING,<ip>,<name>,<model>,<serial>,<firmware>`.

## Emulator

`wing emulate` serves the native TCP protocol (2222), OSC (2223), UDP discovery and synthetic meters
from a snapshot of a real console (`wingapi/data/snapshot-3.1-0.json.gz`, taken from the Compact).
Writes are validated like the console does and fanned out as events to the other clients.
`wing snapshot -o file.json.gz` takes a new snapshot; `--fader-curve` also measures the fader curve on
`/ch/40/fdr` and restores it. In code: `Emulator(...).desk_set(path, value)` simulates a change on the
desk; `drop_clients()` and `set_delay()` inject faults.

Fidelity, checked against the console on 400 random parameters: every value matches; 375/392 OSC replies
are byte-identical. Known gaps: the OSC text form of some floats (`1k50` vs `1499.8`, decimals), the raw
0..1 position of some non-linear parameters (EQ gain), linked parameters beyond the `$fdr/$mute/$name/$col/$icon`
linked values in `wingapi/emulator/rules.py` (recorded on the console and replayed by tests: source-linked
names/colours/icons, solo LEDs and `/$stat/solo`), DCA and mute-group offsets, stereo links, scene recall and
other actions with side effects.

Connecting apps (verified):

- WING Edit: native protocol over plain TCP 2222.
- WING-Q / WING Copilot: native protocol over a WebSocket on port 2222 (HTTP upgrade, then binary
  frames). The emulator matches the console's behaviour measured on the Compact: frames of at most
  1400 bytes, node reads answered with every value below the node, idle clients dropped after ~15 s.
- `wing emulate` starts from an initialized show (`--state snapshot` for the captured show); run with
  `--log-level debug` to see every discovery request and WebSocket frame.

## Docker and Kubernetes

The image runs `wing`, by default as an emulator:

```sh
docker build -t wingapi .
docker run --rm -p 2222:2222/tcp -p 2222:2222/udp -p 2223:2223/udp -e WING_ADVERTISE_IP=<host ip> wingapi
docker run --rm -it wingapi cmd --host 10.0.0.129      # the CLI against a real desk
```

`deploy/k8s` runs one emulator behind a LoadBalancer (k3s ServiceLB or MetalLB): `kubectl apply -k deploy/k8s`.
Pushes to `main` publish `ghcr.io/ljvdhooft/wingapi` for amd64 and arm64.

- Meters are UDP sent to the IP the TCP client connected from, so the Service uses `externalTrafficPolicy: Local`.
- Broadcast discovery doesn't cross NAT or a load balancer: enter the IP in WING Edit. The discovery reply carries
  `--advertise-ip` / `$WING_ADVERTISE_IP` (set it to the address clients reach) instead of the container's own IP.
- SIGTERM stops the emulator like Ctrl-C, so `--save` still writes its state.

## Development

```sh
git clone git@github.com:ljvdhooft/wing-api.git && cd wing-api
uv venv && uv pip install -e ".[cli]"
python -m unittest discover -s tests                                      # unit + emulator tests
WING_HOST=10.0.0.129 python -m unittest discover -s tests                 # + live reads
WING_HOST=10.0.0.129 WING_WRITE=1 python -m unittest discover -s tests    # + live writes (restored)
uvx ruff check .
```

CI runs ruff and the tests on Python 3.10–3.14 (Linux) plus macOS and Windows.

- `prototypes/`: throwaway scripts that proved the protocol against a WING Compact (fw 3.1-0)
- `reference/console-links*.json`: linked-parameter changes recorded on the console, replayed by
  `tests/test_emulator_rules.py`
- Design notes: [library plan](https://claude.ai/artifact/JiP1s5JHfUTpfqu1LtK47p),
  [command line plan](https://claude.ai/artifact/Nbu6iQt6DDXkMmGtCY4MAg)

## License

MIT, see [LICENSE](LICENSE).
