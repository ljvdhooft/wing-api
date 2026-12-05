# wingapi

Python API hub core for the Behringer WING: native TCP (port 2222), OSC (UDP 2223),
an emulator, and later MIDI/GPIO. Stdlib-only.

Plan: https://claude.ai/artifact/JiP1s5JHfUTpfqu1LtK47p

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
