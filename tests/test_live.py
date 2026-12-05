"""Integration tests against a real console. Skipped unless WING_HOST is set.

Write tests also need WING_WRITE=1; they restore every value they change.
"""
import asyncio
import os
import unittest

from wingapi import connect, discover

HOST = os.environ.get("WING_HOST")
WRITE = os.environ.get("WING_WRITE") == "1"


@unittest.skipUnless(HOST, "set WING_HOST to run live tests")
class Live(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.c = await connect(HOST, read_only=not WRITE, keepalive=3)

    async def asyncTearDown(self):
        await self.c.close()

    async def test_discover(self):
        info = discover(HOST)
        self.assertEqual(info[0].ip, HOST)
        self.assertTrue(self.c.schema.firmware)

    async def test_get(self):
        fdr = await self.c.get("/ch/1/fdr")
        self.assertIsInstance(fdr, float)
        self.assertIn(await self.c.get("/ch/1/mute"), (0, 1))
        self.assertIsInstance(await self.c.get("/ch/1/name"), str)
        results = await asyncio.gather(*(self.c.get(f"/ch/{i}/fdr") for i in range(1, 41)))
        self.assertEqual(len(results), 40)

    async def test_children_and_refresh(self):
        kids = {d.key: d for d in await self.c.children("/ch/1")}
        self.assertEqual(kids["fdr"].type, "fader")
        self.assertEqual(kids["fdr"].hash, self.c.schema["/ch/1/fdr"].hash)
        n = await self.c.refresh("/ch/1/dyn")
        self.assertGreater(n, 0)

    async def test_meters(self):
        async with self.c.meters({"ch": range(1, 9)}) as m:
            frame = await asyncio.wait_for(m.__anext__(), 3)
        self.assertEqual(len(frame.values), 8)
        self.assertEqual(len(frame.values[("ch", 1)]), 8)

    async def test_keepalive(self):
        await asyncio.sleep(12)  # console drops idle links after 10 s
        self.assertIsInstance(await self.c.get("/ch/1/fdr"), float)

    @unittest.skipUnless(WRITE, "set WING_WRITE=1 to run write tests")
    async def test_write_and_events(self):
        other = await connect(HOST, schema=self.c.schema)
        seen = []
        other.on_change("/ch/1/**", lambda ch: seen.append((ch.path, ch.value)))
        old_fdr, old_name = await self.c.get("/ch/1/fdr"), await self.c.get("/ch/1/name")
        try:
            await self.c.set("/ch/1/fdr", -20)
            await self.c.set("/ch/1/name", "wingapi")
            await asyncio.sleep(0.5)
            self.assertEqual(await self.c.get("/ch/1/fdr"), -20.0)
            self.assertEqual(await self.c.get("/ch/1/name"), "wingapi")
            self.assertIn(("/ch/1/fdr", -20.0), seen)
            self.assertIn(("/ch/1/name", "wingapi"), seen)
        finally:
            await self.c.set("/ch/1/fdr", old_fdr)
            await self.c.set("/ch/1/name", old_name)
            await asyncio.sleep(0.2)
            await other.close()
        self.assertEqual(await self.c.get("/ch/1/fdr"), old_fdr)

    @unittest.skipUnless(WRITE, "set WING_WRITE=1 to run write tests")
    async def test_read_only_guard(self):
        ro = await connect(HOST, schema=self.c.schema)
        try:
            from wingapi import ReadOnlyError
            with self.assertRaises(ReadOnlyError):
                await ro.set("/ch/1/fdr", 0)
            with self.assertRaises(ReadOnlyError):
                await self.c.set("/ch/1/$fdr", 0)  # read-only node
        finally:
            await ro.close()


if __name__ == "__main__":
    unittest.main()
