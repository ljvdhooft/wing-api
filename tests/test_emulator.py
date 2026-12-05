"""Runs the live client test suite against the emulator on localhost (always runs, writes included)."""
import asyncio
import unittest

from test_live import NativeExtras, OscExtras, Shared

from wingapi import Schema
from wingapi.emulator import Emulator, State
from wingapi.emulator.server import bundled_snapshot
from wingapi.native import NativeClient
from wingapi.wing_osc import OscClient

SCHEMA = Schema.bundled()


class EmuBase(Shared):
    WRITE = True
    ADDR = "127.0.0.1"

    async def asyncSetUp(self):
        self.emu = Emulator(host=self.ADDR, native_port=0, osc_port=0)
        await self.emu.start()
        self.DISCOVERY_PORT = self.emu.native.port
        await super().asyncSetUp()

    async def asyncTearDown(self):
        await super().asyncTearDown()
        await self.emu.stop()

    async def open(self, transport, schema=None, read_only=True, **kw):
        if transport == "osc":
            c = OscClient(self.ADDR, self.emu.osc.port, schema=schema or SCHEMA, read_only=read_only, **kw)
        else:
            c = NativeClient(self.ADDR, self.emu.native.port, schema=schema or SCHEMA, read_only=read_only, **kw)
        await c.connect()
        return c


class EmuNative(NativeExtras, EmuBase, unittest.IsolatedAsyncioTestCase):
    TRANSPORT = "native"

    async def test_desk_change_reaches_both_transports(self):
        n, o = await self.open("native"), await self.open("osc")
        seen = []
        n.on_change("/ch/2/fdr", lambda c: seen.append(("native", c.value)))
        o.on_change("/ch/2/fdr", lambda c: seen.append(("osc", c.value)))
        await asyncio.sleep(0.1)
        self.emu.desk_set("/ch/2/fdr", -3)
        await asyncio.sleep(0.2)
        self.assertEqual(sorted(seen), [("native", -3.0), ("osc", -3.0)])
        await n.close()
        await o.close()

    async def test_raw_click_step_and_invalid_writes(self):
        c = self.c
        from wingapi.native import tokens as T
        from wingapi.native.framing import CH_CONTROL
        h = SCHEMA["/ch/3/fdr"].hash
        c.send(CH_CONTROL, T.enc_hash(h) + T.enc_raw(0.5))
        self.assertEqual(await c.get("/ch/3/fdr"), -10.0)  # measured fader curve
        await c.click("/ch/3/mute")
        self.assertEqual(await c.get("/ch/3/mute"), 1)
        await c.step("/ch/3/col", 2)
        self.assertEqual(await c.get("/ch/3/col"), self.emu.state.get("/ch/3/col"))
        c.send(CH_CONTROL, T.enc_hash(SCHEMA["/ch/3/pan"].hash) + T.enc_float(500.0))  # out of range: ignored
        self.assertEqual(await c.get("/ch/3/pan"), self.emu.state.get("/ch/3/pan"))

    async def test_client_limit_and_drop(self):
        extra = [await self.open("native") for _ in range(15)]  # 16 with self.c
        with self.assertRaises(Exception):
            last = await self.open("native")
            await last.get("/ch/1/fdr", timeout=0.5)
        for e in extra:
            await e.close()


class EmuNodeRead(unittest.IsolatedAsyncioTestCase):
    async def test_node_read_returns_all_values_below(self):
        # WING Copilot starts by reading /$syscfg; the console answers with all 26 values (recorded)
        from wingapi.native import tokens as T
        from wingapi.native.framing import Decoder, Encoder
        from wingapi.emulator.init import initialized
        emu = Emulator(initialized(State.from_snapshot(bundled_snapshot())), host="127.0.0.1", native_port=0, osc_port=0)
        await emu.start()
        try:
            r, w = await asyncio.open_connection("127.0.0.1", emu.native.port)
            enc, dec, sd = Encoder(), Decoder(), T.StreamDecoder()
            for path, expected in (("/$syscfg", 26), ("/ch/1", 288), ("/ch/1/eq", 25), ("/", 29972)):
                w.write(enc.encode(1, T.get_request(SCHEMA[path].hash) if path != "/" else b"\xda\xdc"))
                toks = []
                while not toks or toks[-1][0] != T.END:
                    data = await asyncio.wait_for(r.read(65536), 2)
                    toks += sd.feed(b"".join(x for _, x in dec.feed(data)))
                hashes = [v for k, v in toks if k == "hash"]
                self.assertEqual(len(hashes), expected, path)
                self.assertEqual(toks[1], ("str", "WING-EMULATOR") if path == "/$syscfg" else toks[1])
            w.close()
        finally:
            await emu.stop()


class EmuWebSocket(unittest.IsolatedAsyncioTestCase):
    """Apps like WING-Q and WING Copilot speak the native protocol over a WebSocket on port 2222."""

    async def test_upgrade_get_and_events(self):
        import base64, os, struct
        from wingapi.emulator.websocket import FrameDecoder
        emu = Emulator(host="127.0.0.1", native_port=0, osc_port=0)
        await emu.start()
        try:
            r, w = await asyncio.open_connection("127.0.0.1", emu.native.port)
            key = base64.b64encode(os.urandom(16)).decode()
            w.write(f"GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 2)
            self.assertIn(b"101 Switching Protocols", head)

            def masked(payload):
                m = os.urandom(4)
                return bytes([0x82, 0x80 | len(payload)]) + m + bytes(b ^ m[i % 4] for i, b in enumerate(payload))

            w.write(masked(bytes.fromhex("dfd1d738ae75c2dc")))  # same bytes sent to the real console
            dec = FrameDecoder()
            frames = dec.feed(await asyncio.wait_for(r.read(4096), 2))
            self.assertEqual(frames[0][0], 0x2)
            w.write(masked(bytes.fromhex("dadc")))  # full read: sent in frames of at most 1400 bytes
            big = []
            while sum(len(p) for _, p in big) < 200000:
                big += dec.feed(await asyncio.wait_for(r.read(1 << 20), 2))
            self.assertLessEqual(max(len(p) for _, p in big), 1400)
            self.assertGreater(len(big), 100)
            while not big[-1][1].endswith(b"\xde") or sum(len(p) for _, p in big) < 220000:
                big += dec.feed(await asyncio.wait_for(r.read(1 << 20), 2))
            self.assertTrue(frames[0][1].startswith(bytes.fromhex("dfd1d738ae75c2d5")))
            self.assertTrue(frames[0][1].endswith(b"\xde"))
            emu.desk_set("/ch/1/mute", 1)  # pushed as an event inside a frame
            ev = dec.feed(await asyncio.wait_for(r.read(4096), 2))
            self.assertIn(bytes.fromhex("d7f50f69f801"), b"".join(p for _, p in ev))
            w.close()
        finally:
            await emu.stop()


class EmuOsc(OscExtras, EmuBase, unittest.IsolatedAsyncioTestCase):
    TRANSPORT = "osc"

    async def test_osc_reply_format(self):
        m = await self.c.ep.query("/ch/1/fdr")
        self.assertEqual((m.tags, m.args[0]), ("sff", "-12.7"))
        self.assertAlmostEqual(m.args[1], 0.46625, places=4)  # console replied 0.46625
        m = await self.c.ep.query("/ch/1/col")
        self.assertEqual((m.tags, m.args), ("sfi", ["1", 0.0, 0]))
        m = await self.c.ep.query("/ch/1/flt/lcf")
        self.assertEqual(m.args[0], "100.2")
        self.assertAlmostEqual(m.args[1], 0.35, places=3)


if __name__ == "__main__":
    unittest.main()
