import tempfile
import unittest

from wingapi.core import Change, EventBus, NodeDef, ReadOnlyError, Schema, coerce, normalize


def sample_schema() -> Schema:
    s = Schema(firmware="test")
    for d in [
        NodeDef(1, 0, 0, "ch", type="node", path="/ch"),
        NodeDef(2, 1, 1, "", type="node", path="/ch/1"),
        NodeDef(3, 2, 0, "fdr", type="fader", unit="dB", path="/ch/1/fdr"),
        NodeDef(4, 2, 0, "mute", type="int", min=0, max=1, path="/ch/1/mute"),
        NodeDef(5, 2, 0, "mon", type="enum", items=[["A", ""], ["B", ""], ["A+B", ""]], path="/ch/1/mon"),
        NodeDef(6, 2, 0, "name", type="string", max_len=16, path="/ch/1/name"),
        NodeDef(7, 2, 0, "$fdr", type="fader", read_only=True, path="/ch/1/$fdr"),
        NodeDef(8, 2, 0, "pan", type="linf", min=-100.0, max=100.0, steps=201, path="/ch/1/pan"),
    ]:
        s.add(d)
    return s


class SchemaTests(unittest.TestCase):
    def test_lookup(self):
        s = sample_schema()
        self.assertEqual(normalize("ch.1.fdr"), "/ch/1/fdr")
        self.assertEqual(s["ch/1/fdr/"].hash, 3)
        self.assertEqual(s.path_of(4), "/ch/1/mute")
        self.assertEqual([d.key for d in s.children("/ch")], ["1"])
        self.assertEqual(len(s.children("/ch/1")), 6)

    def test_save_load(self):
        s = sample_schema()
        with tempfile.NamedTemporaryFile(suffix=".json.gz") as f:
            s.save(f.name)
            t = Schema.load(f.name)
        self.assertEqual(len(t), len(s))
        self.assertEqual(t["/ch/1/mon"].items, s["/ch/1/mon"].items)
        self.assertEqual(t.firmware, "test")


class ValueTests(unittest.TestCase):
    def test_coerce(self):
        s = sample_schema()
        self.assertEqual(coerce(s["/ch/1/fdr"], -10), -10.0)
        self.assertEqual(coerce(s["/ch/1/mute"], True), 1)
        self.assertEqual(coerce(s["/ch/1/mon"], 2), "A+B")
        self.assertEqual(coerce(s["/ch/1/mon"], "B"), "B")
        with self.assertRaises(ValueError):
            coerce(s["/ch/1/mute"], 2)
        with self.assertRaises(ValueError):
            coerce(s["/ch/1/pan"], 101)
        with self.assertRaises(ValueError):
            coerce(s["/ch/1/name"], "x" * 17)
        with self.assertRaises(ReadOnlyError):
            coerce(s["/ch/1/$fdr"], 0)


class EventTests(unittest.TestCase):
    def test_patterns(self):
        bus, got = EventBus(), []
        bus.subscribe("/ch/*/fdr", lambda c: got.append(("one", c.path)))
        unsub = bus.subscribe("/ch/**", lambda c: got.append(("all", c.path)))
        bus.emit(Change("/ch/1/fdr", 0.0))
        bus.emit(Change("/ch/1/eq/1g", 0.0))
        unsub()
        bus.emit(Change("/ch/2/fdr", 0.0))
        self.assertEqual(got, [("one", "/ch/1/fdr"), ("all", "/ch/1/fdr"), ("all", "/ch/1/eq/1g"), ("one", "/ch/2/fdr")])


if __name__ == "__main__":
    unittest.main()
