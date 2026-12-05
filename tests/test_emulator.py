"""Runs the live client test suite against the emulator on localhost (always runs, writes included)."""
import asyncio
import unittest

from test_live import NativeExtras, OscExtras, Shared

from wingapi import Schema
from wingapi.emulator import Emulator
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
