"""Record which change events the real console sends for name and solo edits (values restored)."""
import asyncio, json, sys
from wingapi import connect

HOST = sys.argv[1] if len(sys.argv) > 1 else "10.0.0.129"

async def main():
    w = await connect(HOST, read_only=False)
    l = await connect(HOST, schema=w.schema)
    ev = []
    l.on_change("**", lambda c: ev.append((c.path, c.value)))
    grp, idx = await w.get("/ch/1/in/conn/grp"), await w.get("/ch/1/in/conn/in")
    src = f"/io/in/{grp}/{idx}"
    paths = [f"{src}/name", "/ch/1/name", "/ch/1/$name", "/ch/1/$solo", "/ch/2/$solo", "/ch/1/$sololed", "/ch/2/$sololed",
             "/$stat/solo", "/$ctl/cfg/soloexcl", "/cfg/solo/mode"]
    before = {p: await w.get(p) for p in paths}
    cases = []
    async def step(label, path, value, wait=0.6):
        ev.clear()
        await w.set(path, value)
        await asyncio.sleep(wait)
        cases.append({"case": label, "set": [path, value], "events": [e for e in ev if not e[0].startswith("/$stat/time")]})
    try:
        await step("source name", f"{src}/name", "SRCTEST")
        await step("channel name", "/ch/1/name", "CHTEST")
        await step("clear channel name", "/ch/1/name", "")
        await step("restore source name", f"{src}/name", before[f"{src}/name"])
        await step("solo ch1 on", "/ch/1/$solo", 1)
        await step("solo ch2 on", "/ch/2/$solo", 1)
        await step("solo ch1 off", "/ch/1/$solo", 0)
        await step("solo ch2 off", "/ch/2/$solo", 0)
    finally:
        for p in (f"{src}/name", "/ch/1/name", "/ch/1/$solo", "/ch/2/$solo"):
            await w.set(p, before[p])
        await asyncio.sleep(0.3)
        after = {p: await w.get(p) for p in paths}
        await w.close(); await l.close()
    print(json.dumps({"source": src, "before": before, "after": after, "cases": cases}, indent=1))

asyncio.run(main())
