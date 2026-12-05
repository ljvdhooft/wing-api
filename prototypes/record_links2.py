import asyncio, json
from wingapi import connect
async def main():
    w = await connect("10.0.0.129", read_only=False); l = await connect("10.0.0.129", schema=w.schema)
    ev = []; l.on_change("**", lambda c: ev.append((c.path, c.value)))
    keep = ["/ch/1/clink", "/ch/1/name", "/ch/1/col", "/ch/1/icon", "/io/in/A/1/col", "/io/in/A/1/icon", "/$ctl/cfg/soloexcl", "/ch/1/$solo", "/ch/2/$solo"]
    before = {p: await w.get(p) for p in keep}
    out = []
    async def step(label, path, value):
        ev.clear(); await w.set(path, value); await asyncio.sleep(0.6)
        out.append({"case": label, "set": [path, value], "events": [e for e in ev if "/$stat/time" not in e[0]],
                    "read": {p: await w.get(p) for p in ("/ch/1/$name", "/ch/1/$col", "/ch/1/$icon")}})
    try:
        for clink in (0, 1):
            await step(f"clink={clink}", "/ch/1/clink", clink)
            await step(f"ch name clink={clink}", "/ch/1/name", "CHTEST")
            await step(f"ch col clink={clink}", "/ch/1/col", 7)
            await step(f"src col clink={clink}", "/io/in/A/1/col", 9)
            await step(f"src icon clink={clink}", "/io/in/A/1/icon", 5)
            for p in ("/ch/1/name", "/ch/1/col", "/io/in/A/1/col", "/io/in/A/1/icon"):
                await w.set(p, before[p])
            await asyncio.sleep(0.3)
        await step("excl on", "/$ctl/cfg/soloexcl", 1)
        await step("excl solo ch1", "/ch/1/$solo", 1)
        await step("excl solo ch2", "/ch/2/$solo", 1)
        await step("excl ch2 off", "/ch/2/$solo", 0)
    finally:
        for p in keep[::-1]:
            await w.set(p, before[p])
        await asyncio.sleep(0.3)
        after = {p: await w.get(p) for p in keep}
        await w.close(); await l.close()
    print(json.dumps({"before": before, "restored": before == after, "cases": out}, indent=1))
asyncio.run(main())
