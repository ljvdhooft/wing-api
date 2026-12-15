"""Command line: parser unit tests and engine tests against the emulator on localhost."""
import unittest

from wingapi import Schema
from wingapi.command import CommandError, Engine, Workspace, parse
from wingapi.command.engine import describe_strips
from wingapi.emulator import Emulator, State
from wingapi.emulator.init import initialized
from wingapi.emulator.server import bundled_snapshot
from wingapi.native import NativeClient

SCHEMA = Schema.bundled()
STATE = None


class Parser(unittest.TestCase):
    def test_long_and_short_forms_match(self):
        a = parse("channel 1 through 8 fader at -10").commands[0]
        b = parse("ch 1 t 8 f @ -10").commands[0]
        self.assertEqual(a.sel, b.sel)
        self.assertEqual(a.value, b.value)

    def test_selection_ops(self):
        c = parse("ch 1 thru 16 -5 + bus 2").commands[0]
        self.assertEqual([(t.op, t.obj, t.ids) for t in c.sel],
                         [("+", "channel", [(1, 16)]), ("-", "channel", [(5, 5)]), ("+", "bus", [(2, 2)])])

    def test_highlight_spans(self):
        from wingapi.command.syntax import spans
        line = 'label ch 1 -> 4 + bus 2 /only eq; ch 1 fader at -3 ?'
        got = [(c, t) for c, t in spans(line) if c]
        self.assertEqual(got, [
            ("function", "label"), ("object", "ch"), ("number", "1"), ("keyword", "->"), ("number", "4"),
            ("operator", "+"), ("object", "bus"), ("number", "2"), ("option", "/only"), ("word", "eq"),
            ("operator", ";"), ("object", "ch"), ("number", "1"), ("attribute", "fader"), ("keyword", "at"),
            ("number", "-3"), ("dryrun", "?")])
        self.assertEqual("".join(t for _, t in spans(line)), line)
        self.assertEqual(spans('label ch 1 "Vox')[-1], ("error", '"Vox'))

    def test_banked_objects_and_patch_values(self):
        c = parse("input lcl 1 thru 8 + 12 phantom on").commands[0]
        self.assertEqual([(t.obj, t.bank, t.ids) for t in c.sel], [("input", "lcl", [(1, 8)]), ("input", "lcl", [(12, 12)])])
        v = parse("ch 1 thru 8 source at a 1 thru 8").commands[0].value
        self.assertEqual((v.kind, v.name, v.a, v.b), ("signal", "a", 1, 8))
        with self.assertRaises(CommandError):
            parse("input 1 phantom on")

    def test_relative_vs_absolute(self):
        self.assertEqual(parse("fader at -3").commands[0].value.kind, "abs")
        self.assertEqual(parse("fader at - 3").commands[0].value.kind, "rel")
        self.assertEqual(parse("fader at + 3").commands[0].value.a, "3")

    def test_attr_words_are_not_objects(self):
        c = parse("ch 1 main 1 lvl at 0").commands[0]
        self.assertEqual(c.attr, ["main", [1], "lvl"])
        self.assertIsNone(parse("mute on").commands[0].sel)

    def test_errors(self):
        for bad in ("copy ch 1", 'label ch 1 "x', "co ch 1"):
            with self.assertRaises(CommandError):
                parse(bad)

    def test_at_is_optional(self):
        def same(a, b):
            x, y = parse(a).commands[0], parse(b).commands[0]
            self.assertEqual((x.sel, x.attr, x.value, x.target), (y.sel, y.attr, y.value, y.target), a)
        same("ch 1 thru 8 fader -10", "ch 1 thru 8 fader at -10")
        same("ch 1 fader 10", "ch 1 fader at 10")
        same("ch 1 thru 8 fader -20 thru 0", "ch 1 thru 8 fader at -20 thru 0")
        same("ch 1 fader + 3", "ch 1 fader at + 3")
        same("ch 1 send 3 lvl -10", "ch 1 send 3 lvl at -10")
        same("ch 1 send 3 10", "ch 1 send 3 at 10")
        same("ch 1 thru 8 source lcl 1", "ch 1 thru 8 source at lcl 1")
        same("ch 6 preset eq Vocal", "ch 6 at preset eq Vocal")
        same("copy ch 1 ch 2 thru 4", "copy ch 1 at ch 2 thru 4")
        same("ch 1 fader 10 /y", "ch 1 fader at 10 /y")
        self.assertEqual(parse("ch 1 send 3 on").commands[0].attr, ["send", [3]])

    def test_describe(self):
        self.assertEqual(describe_strips(["/ch/1", "/ch/2", "/ch/3", "/bus/2"]), "ch 1-3, bus 2")


class EngineTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        global STATE
        STATE = STATE or initialized(State.from_snapshot(bundled_snapshot()))
        self.emu = Emulator(State(STATE.schema, dict(STATE.values), STATE.info, STATE.curve),
                            host="127.0.0.1", native_port=0, osc_port=0)
        await self.emu.start()
        self.c = NativeClient("127.0.0.1", self.emu.native.port, schema=SCHEMA, read_only=False)
        await self.c.connect()
        self.e = Engine(self.c, Workspace())

    async def asyncTearDown(self):
        await self.c.close()
        await self.emu.stop()

    def v(self, path):
        return self.emu.state.values[path]

    async def run_(self, line):
        return await self.e.execute(line, yes=True)

    async def test_set_relative_spread_undo(self):
        await self.run_("ch 1 thru 8 fader at -10")
        self.assertEqual([self.v(f"/ch/{i}/fdr") for i in (1, 8)], [-10, -10])
        await self.run_("ch 1 thru 8 fader at - 3")
        self.assertAlmostEqual(self.v("/ch/4/fdr"), -13)
        await self.run_("ch 1 thru 5 fader at -20 thru 0")
        self.assertEqual([round(self.v(f"/ch/{i}/fdr")) for i in range(1, 6)], [-20, -15, -10, -5, 0])
        await self.run_("oops 2")
        self.assertAlmostEqual(self.v("/ch/4/fdr"), -10)
        await self.run_("redo")
        self.assertAlmostEqual(self.v("/ch/4/fdr"), -13)

    async def test_pending_selection_and_mute(self):
        out = await self.run_("ch 1 + 3")
        self.assertIn("ch 1, ch 3", out[0])
        await self.run_("mute on")
        self.assertEqual((self.v("/ch/1/mute"), self.v("/ch/2/mute"), self.v("/ch/3/mute")), (1, 0, 1))
        with self.assertRaises(CommandError):
            await self.run_("mute off")   # selection reset after a value command

    async def test_sends_eq_enum_and_dry_run(self):
        await self.run_("ch 2 send 1 thru 2 lvl at -5; ch 2 eq on; ch 2 dyn on")
        self.assertEqual((self.v("/ch/2/send/2/lvl"), self.v("/ch/2/eq/on"), self.v("/ch/2/dyn/on")), (-5, 1, 1))
        out = await self.run_("ch 3 fader at 0 ?")
        self.assertIn("/ch/3/fdr", out[0])
        self.assertNotEqual(self.v("/ch/3/fdr"), 0)

    async def test_label_color_filter(self):
        await self.run_('label ch 1 thru 3 "Tom 1" /channel')
        self.assertEqual([self.v(f"/ch/{i}/name") for i in (1, 2, 3)], ["Tom 1", "Tom 2", "Tom 3"])
        await self.run_("color ch 1 red /channel")
        self.assertEqual(self.v("/ch/1/col"), 9)
        await self.run_('ch 1 thru 8 if name "Tom*" mute on')
        self.assertEqual([self.v(f"/ch/{i}/mute") for i in (1, 3, 4)], [1, 1, 0])

    async def test_copy_move_delete(self):
        await self.run_("ch 1 eq 1g at 6; ch 1 fader at -7")
        await self.run_("copy ch 1 at ch 2 thru 3 /only eq")
        self.assertEqual((self.v("/ch/3/eq/1g"), self.v("/ch/3/fdr") == -7), (6, False))
        await self.run_("move ch 1 at ch 9")
        self.assertEqual((self.v("/ch/9/fdr"), self.v("/ch/1/fdr")), (-7, STATE.values["/ch/9/fdr"]))
        await self.run_("delete ch 9")
        self.assertEqual(self.v("/ch/9/eq/1g"), STATE.values["/ch/9/eq/1g"])

    async def test_groups_presets_assign_macro(self):
        await self.run_("store group drums ch 1 thru 4")
        await self.run_("group drums fader at -12")
        self.assertEqual(self.v("/ch/4/fdr"), -12)
        await self.run_("ch 5 eq 2g at 3")
        await self.run_('store preset eq Vocal /from ch 5')
        await self.run_("ch 6 thru 7 at preset eq Vocal")
        self.assertEqual(self.v("/ch/7/eq/2g"), 3)
        await self.run_("assign ch 1 thru 2 dca 2; assign ch 1 dca 3")
        self.assertEqual(self.v("/ch/1/tags"), "#D2,#D3")
        await self.run_("unassign ch 1 dca 2")
        self.assertEqual(self.v("/ch/1/tags"), "#D3")
        await self.run_("macro record m1")
        await self.run_("ch 10 mute on")
        await self.run_("ch 11 mute on")
        await self.run_("macro end")
        await self.run_("oops 2")
        await self.run_("macro m1")
        self.assertEqual((self.v("/ch/10/mute"), self.v("/ch/11/mute")), (1, 1))
        await self.run_("oops")    # a macro is one undo step
        self.assertEqual((self.v("/ch/10/mute"), self.v("/ch/11/mute")), (0, 0))

    async def test_patch_phantom_outputs(self):
        await self.run_("ch 1 thru 4 source at lcl 5; ch 5 thru 6 source at a 3 thru 2; ch 1 altsource at usb 2")
        self.assertEqual([(self.v(f"/ch/{i}/in/conn/grp"), self.v(f"/ch/{i}/in/conn/in")) for i in (1, 4, 5, 6)],
                         [("LCL", 5), ("LCL", 8), ("A", 3), ("A", 2)])
        self.assertEqual((self.v("/ch/1/in/conn/altgrp"), self.v("/ch/1/in/conn/altin")), ("USB", 2))
        await self.run_("ch 1 thru 2 phantom on; ch 1 gain at 30")   # written on the patched source
        self.assertEqual((self.v("/io/in/LCL/5/vph"), self.v("/io/in/LCL/6/vph"), self.v("/io/in/LCL/7/vph")), (1, 1, 0))
        self.assertEqual(self.v("/io/in/LCL/5/g"), 30)
        await self.run_("ch 1 thru 8 if phantom on mute on")
        self.assertEqual([self.v(f"/ch/{i}/mute") for i in (1, 2, 3)], [1, 1, 0])
        await self.run_("input a 3 phantom on; ch 6 source off")
        self.assertEqual((self.v("/io/in/A/3/vph"), self.v("/ch/6/in/conn/grp")), (1, "OFF"))
        with self.assertRaises(CommandError):
            await self.run_("ch 6 phantom on")
        await self.run_("output lcl 1 thru 4 at bus 3")
        self.assertEqual([(self.v(f"/io/out/LCL/{i}/grp"), self.v(f"/io/out/LCL/{i}/in")) for i in (1, 4)],
                         [("BUS", 3), ("BUS", 6)])
        out = await self.run_("info output lcl 1; info ch 1")
        self.assertIn("source=bus 3", out[0])
        self.assertIn("source=lcl 5", out[1])
        with self.assertRaises(CommandError):
            await self.run_("ch 1 thru 4 source at lcl 22")   # past lcl 24

    async def test_without_at(self):
        await self.run_("ch 1 thru 2 fader -12; ch 3 color red; output lcl 5 thru 6 bus 1; ch 4 source lcl 9")
        self.assertEqual((self.v("/ch/1/fdr"), self.v("/ch/2/fdr")), (-12, -12))
        await self.run_("ch 5 color at red")
        self.assertEqual(self.v("/ch/3/col"), self.v("/ch/5/col"))
        self.assertNotEqual(self.v("/ch/3/col"), self.v("/ch/4/col"))
        self.assertEqual([(self.v(f"/io/out/LCL/{i}/grp"), self.v(f"/io/out/LCL/{i}/in")) for i in (5, 6)],
                         [("BUS", 1), ("BUS", 2)])
        self.assertEqual((self.v("/ch/4/in/conn/grp"), self.v("/ch/4/in/conn/in")), ("LCL", 9))


if __name__ == "__main__":
    unittest.main()
