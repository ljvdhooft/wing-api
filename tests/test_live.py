"""Integration tests against a real console. Skipped unless WING_HOST is set.

Write tests also need WING_WRITE=1; they restore every value they change.
The shared tests run once per transport (native TCP and OSC).
"""
import asyncio
import os
import unittest

from wingapi import ReadOnlyError, connect, discover_async

HOST = os.environ.get("WING_HOST")
WRITE = os.environ.get("WING_WRITE") == "1"


async def wait_for(cond, timeout=2.0):
    end = asyncio.get_running_loop().time() + timeout
    while not cond() and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.05)
    return cond()


class Shared:
    TRANSPORT = ""
    WRITE = WRITE

    async def open(self, transport, **kw):
        return await connect(HOST, transport, **kw)

    def need_write(self):
        if not self.WRITE:
            self.skipTest("set WING_WRITE=1 to run write tests")

    async def asyncSetUp(self):
        self.c = await self.open(self.TRANSPORT, read_only=not self.WRITE)

    async def asyncTearDown(self):
        await self.c.close()

    async def test_get(self):
        self.assertIsInstance(await self.c.get("/ch/1/fdr"), float)
        self.assertIn(await self.c.get("/ch/1/mute"), (0, 1))
        self.assertIsInstance(await self.c.get("/ch/1/name"), str)
        self.assertIsInstance(await self.c.get("/ch/1/mon"), str)  # enum
        results = await asyncio.gather(*(self.c.get(f"/ch/{i}/fdr") for i in range(1, 41)))
        self.assertTrue(all(isinstance(r, float) for r in results))

    async def test_same_values_on_both_transports(self):
        other = await self.open("osc" if self.TRANSPORT == "native" else "native", schema=self.c.schema)
        try:
            for p in ("/ch/1/fdr", "/ch/1/mute", "/ch/1/pan", "/ch/1/mon", "/ch/1/name", "/ch/1/col"):
                a, b = await self.c.get(p), await other.get(p)
                if isinstance(a, float):
                    self.assertAlmostEqual(a, b, places=3, msg=p)
                else:
                    self.assertEqual(a, b, p)
        finally:
            await other.close()

    async def test_children(self):
        kids = {d.key: d for d in await self.c.children("/ch/1")}
        self.assertEqual(kids["fdr"].type, "fader")
        self.assertEqual(kids["fdr"].hash, self.c.schema["/ch/1/fdr"].hash)

    async def test_write_seen_on_both_transports(self):
        self.need_write()
        listeners = [await self.open(t, schema=self.c.schema) for t in ("native", "osc")]
        seen = {t: [] for t in ("native", "osc")}
        for t, lc in zip(("native", "osc"), listeners):
            lc.on_change("/ch/1/**", lambda ch, t=t: seen[t].append((ch.path, ch.value)))
        await asyncio.sleep(0.3)  # let the OSC subscription start
        old_fdr, old_name = await self.c.get("/ch/1/fdr"), await self.c.get("/ch/1/name")
        try:
            await self.c.set("/ch/1/fdr", -20)
            await self.c.set("/ch/1/name", "wingapi")
            # the console doesn't send OSC-made changes to the OSC subscriber
            for t in [t for t in seen if not (t == "osc" and self.TRANSPORT == "osc")]:
                ok = await wait_for(lambda: ("/ch/1/fdr", -20.0) in seen[t] and ("/ch/1/name", "wingapi") in seen[t])
                self.assertTrue(ok, f"{t} listener saw {seen[t]}")
            self.assertEqual(await self.c.get("/ch/1/fdr"), -20.0)
        finally:
            await self.c.set("/ch/1/fdr", old_fdr)
            await self.c.set("/ch/1/name", old_name)
            await asyncio.sleep(0.3)
            for lc in listeners:
                await lc.close()
        self.assertAlmostEqual(await self.c.get("/ch/1/fdr"), old_fdr, places=3)
        self.assertEqual(await self.c.get("/ch/1/name"), old_name)

    async def test_read_only_guard(self):
        self.need_write()
        ro = await self.open(self.TRANSPORT, schema=self.c.schema)
        try:
            with self.assertRaises(ReadOnlyError):
                await ro.set("/ch/1/fdr", 0)
            with self.assertRaises(ReadOnlyError):
                await self.c.set("/ch/1/$fdr", 0)  # read-only node
        finally:
            await ro.close()


class NativeExtras:
    async def test_discover(self):
        addr = getattr(self, "ADDR", HOST)
        info = await discover_async(addr, 1.0, self.DISCOVERY_PORT, first=True)
        self.assertEqual(info[0].ip, addr)
        self.assertTrue(self.c.schema.firmware)

    async def test_refresh(self):
        self.assertGreater(await self.c.refresh("/ch/1/dyn"), 0)

    async def test_meters(self):
        async with self.c.meters({"ch": range(1, 9)}) as m:
            frame = await asyncio.wait_for(m.__anext__(), 3)
        self.assertEqual(len(frame.values), 8)
        self.assertEqual(len(frame.values[("ch", 1)]), 8)

    async def test_keepalive(self):
        self.c.keepalive = 3
        await asyncio.sleep(12)  # the console drops idle links after 10 s
        self.assertIsInstance(await self.c.get("/ch/1/fdr"), float)


class OscExtras:
    async def test_info(self):
        info = await self.c.info()
        self.assertEqual(info[0], "WING")


@unittest.skipUnless(HOST, "set WING_HOST to run live tests")
class LiveNative(NativeExtras, Shared, unittest.IsolatedAsyncioTestCase):
    TRANSPORT = "native"
    DISCOVERY_PORT = 2222


@unittest.skipUnless(HOST, "set WING_HOST to run live tests")
class LiveOsc(OscExtras, Shared, unittest.IsolatedAsyncioTestCase):
    TRANSPORT = "osc"


if __name__ == "__main__":
    unittest.main()
