"""The ``wing`` command line, run in a thread against the emulator on free ports."""
import asyncio
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wingapi import cli
from wingapi.discovery import ConsoleInfo
from wingapi.emulator import Emulator, State
from wingapi.emulator.init import initialized
from wingapi.emulator.server import bundled_snapshot

STATE = None


def wing(*argv: str, env: dict | None = None) -> tuple[int, str, str]:
    """Run ``wing argv``; returns (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(os.environ, env or {}):
        if env is None:
            os.environ.pop("WING_HOST", None)   # the developer's own console must not leak in
        try:
            code = cli.main(list(argv))
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
            if isinstance(e.code, str):
                err.write(e.code)
    return code, out.getvalue(), err.getvalue()


def ci(ip: str, name: str) -> ConsoleInfo:
    return ConsoleInfo(ip=ip, name=name, model="wing-compact", serial="S", firmware="3.1-0")


class Cli(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        global STATE
        STATE = STATE or initialized(State.from_snapshot(bundled_snapshot()))
        self.emu = Emulator(State(STATE.schema, dict(STATE.values), STATE.info, STATE.curve),
                            host="127.0.0.1", native_port=0, osc_port=0)
        await self.emu.start()
        self.home = tempfile.TemporaryDirectory()
        self.conn = ["--host", "127.0.0.1", "--port", str(self.emu.native.port)]

    async def asyncTearDown(self):
        await self.emu.stop()
        self.home.cleanup()

    def v(self, path):
        return self.emu.state.values[path]

    async def run_(self, *argv, env=None):
        return await asyncio.to_thread(wing, *argv, env=env)

    async def cmd(self, *argv):
        ws = str(Path(self.home.name) / "workspace.json")
        return await self.run_("cmd", *self.conn, "--workspace", ws, *argv)

    async def test_cmd_writes_without_a_flag(self):
        code, out, _ = await self.cmd("ch 1 thru 2 fader -10")
        self.assertEqual(code, 0)
        self.assertEqual((self.v("/ch/1/fdr"), self.v("/ch/2/fdr")), (-10, -10))
        self.assertIn("/ch/1/fdr -inf -> -10", out)

    async def test_read_only_anywhere_on_the_line(self):
        ws = str(Path(self.home.name) / "workspace.json")
        for argv in (["--read-only", "cmd", *self.conn], ["cmd", *self.conn, "--read-only"]):
            code, out, _ = await self.run_(*argv, "--workspace", ws, "ch 1 fader -5")
            self.assertEqual(code, 1, argv)
            self.assertIn("read-only", out + _)
        self.assertNotEqual(self.v("/ch/1/fdr"), -5)
        code, out, _ = await self.cmd("--read-only", "ch 1 fader -5 ?")   # dry runs still work
        self.assertEqual(code, 0)
        self.assertIn("/ch/1/fdr: -inf -> -5", out)

    async def test_cmd_errors_and_scripts(self):
        code, _, err = await self.cmd("ch 1 frobnicate 3")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("! "))
        script = Path(self.home.name) / "prep.wcl"
        script.write_text("ch 3 mute on\nch 4 fader -20\n")
        code, _, _ = await self.cmd("-f", str(script))
        self.assertEqual((code, self.v("/ch/3/mute"), self.v("/ch/4/fdr")), (0, 1, -20))

    async def test_cmd_json(self):
        code, out, _ = await self.cmd("--json", "ch 1 thru 2 mute on; info ch 1")
        d = json.loads(out)
        self.assertEqual((code, d["ok"], d["error"]), (0, True, None))
        self.assertEqual(d["changes"], [{"path": "/ch/1/mute", "old": 0, "new": 1, "applied": True},
                                        {"path": "/ch/2/mute", "old": 0, "new": 1, "applied": True}])
        self.assertEqual(d["info"][0]["strip"], "ch 1")
        self.assertEqual(d["info"][0]["values"]["/ch/1/mute"], 1)
        code, out, _ = await self.cmd("--json", "ch 1 bogus 3")
        d = json.loads(out)
        self.assertEqual((code, d["ok"]), (1, False))
        self.assertIn("bogus", d["error"])
        _, out, _ = await self.cmd("--json", "ch 3 fader -6 ?")      # a dry run lists, doesn't apply
        self.assertEqual(json.loads(out)["changes"], [{"path": "/ch/3/fdr", "old": -144.0, "new": -6.0, "applied": False}])
        self.assertEqual(self.v("/ch/3/fdr"), -144)

    async def test_undo_across_runs(self):
        await self.cmd("ch 7 fader -10")
        code, out, _ = await self.cmd("oops")
        self.assertEqual((code, out.strip(), self.v("/ch/7/fdr")), (0, "undid 1 changes", -144))
        await self.cmd("redo")
        self.assertEqual(self.v("/ch/7/fdr"), -10)
        await self.cmd("ch 8 fader -20")
        self.emu.desk_set("/ch/8/fdr", -5)            # someone moved it on the desk since
        code, _, err = await self.cmd("oops")
        self.assertEqual((code, self.v("/ch/8/fdr")), (1, -5))
        self.assertIn("changed since", err)
        other = ["cmd", "--host", "localhost", "--port", str(self.emu.native.port),
                 "--workspace", str(Path(self.home.name) / "workspace.json"), "oops"]
        _, out, _ = await self.run_(*other)            # history is per console address
        self.assertEqual(out.strip(), "nothing to undo")

    async def test_get_ls_discover_json(self):
        _, out, _ = await self.run_("get", *self.conn, "--json", "/ch/1/mute", "/ch/1/fdr")
        self.assertEqual(json.loads(out), {"/ch/1/mute": 0, "/ch/1/fdr": -144.0})
        _, out, _ = await self.run_("ls", *self.conn, "--json", "/ch/1")
        pan = next(n for n in json.loads(out) if n["name"] == "pan")
        self.assertEqual((pan["path"], pan["min"], pan["max"]), ("/ch/1/pan", -100, 100))
        _, out, _ = await self.run_("discover", "--json", "--target", "127.0.0.1", "--port", str(self.emu.native.port))
        self.assertEqual(json.loads(out)[0]["name"], "WING-EMULATOR")

    async def test_get_set_ls(self):
        code, out, _ = await self.run_("set", *self.conn, "/ch/5/fdr", "-3")
        self.assertEqual((code, self.v("/ch/5/fdr")), (0, -3))
        self.assertIn("/ch/5/fdr = -3.0", out)
        code, out, _ = await self.run_(*self.conn, "get", "/ch/5/fdr", "/ch/5/mute")
        self.assertEqual(out.splitlines(), ["/ch/5/fdr = -3.0", "/ch/5/mute = 0"])
        code, out, _ = await self.run_("ls", *self.conn, "/ch/5")
        self.assertIn("/ch/5/fdr", out)

    async def test_set_read_only(self):
        code, _, err = await self.run_("set", *self.conn, "--read-only", "/ch/5/fdr", "-3")
        self.assertEqual(code, 1)
        self.assertIn("--read-only", err)
        self.assertNotEqual(self.v("/ch/5/fdr"), -3)

    async def test_host_from_environment(self):
        code, out, _ = await self.run_("get", "--port", str(self.emu.native.port), "/ch/1/mute",
                                       env={"WING_HOST": "127.0.0.1"})
        self.assertEqual((code, out.strip()), (0, "/ch/1/mute = 0"))

    async def test_advertised_ip(self):
        emu = Emulator(State(STATE.schema, dict(STATE.values), dict(STATE.info), STATE.curve), host="127.0.0.1",
                       native_port=0, osc_port=0, advertise_ip="192.0.2.10")
        await emu.start()
        try:
            _, out, _ = await self.run_("discover", "--target", "127.0.0.1", "--port", str(emu.native.port))
        finally:
            await emu.stop()
        self.assertTrue(out.startswith("192.0.2.10 "))

    async def test_discover_on_a_port(self):
        code, out, _ = await self.run_("discover", "--target", "127.0.0.1", "--port", str(self.emu.native.port))
        self.assertEqual(code, 0)
        self.assertIn("WING-EMULATOR", out)


class FindHost(unittest.TestCase):
    def test_one_console_is_used(self):
        with mock.patch.object(cli, "discover", return_value=[ci("10.0.0.5", "FOH")]), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli._find_host(), "10.0.0.5")

    def test_none_or_several_exit_with_a_message(self):
        with mock.patch.object(cli, "discover", return_value=[]), self.assertRaises(SystemExit) as e:
            cli._find_host()
        self.assertIn("no WING found", str(e.exception))
        found = [ci("10.0.0.5", "FOH"), ci("10.0.0.6", "MON")]
        with mock.patch.object(cli, "discover", return_value=found), self.assertRaises(SystemExit) as e:
            cli._find_host()
        self.assertIn("10.0.0.6", str(e.exception))

    def test_discovery_used_without_host(self):
        with mock.patch.object(cli, "_find_host", side_effect=SystemExit("no WING found")) as fh:
            code, _, err = wing("get", "--port", "3000", "/ch/1/fdr")
        fh.assert_called_once_with(3000)
        self.assertEqual(code, 1)
        self.assertIn("no WING found", err)

    def test_version(self):
        code, out, _ = wing("--version")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("wing "))


if __name__ == "__main__":
    unittest.main()
