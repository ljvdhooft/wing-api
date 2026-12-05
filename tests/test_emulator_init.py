import json
import tempfile
import unittest

from wingapi.emulator import State
from wingapi.emulator.init import apply_show_file, initialized
from wingapi.emulator.server import bundled_snapshot


class Init(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = State.from_snapshot(bundled_snapshot())
        cls.st = initialized(cls.base)

    def test_no_names_left(self):
        strings = [d.path for d in self.st.schema.by_path.values() if d.type == "string" and d.key in ("name", "tags", "$name")]
        self.assertTrue(strings)
        self.assertEqual([p for p in strings if self.st.values[p] != ""], [])

    def test_cleared_states(self):
        v = self.st.values
        self.assertEqual(v["/$stat/solo"], 0)
        for n in range(1, 41):
            self.assertEqual((v[f"/ch/{n}/$solo"], v[f"/ch/{n}/$sololed"], v[f"/ch/{n}/mute"]), (0, 0, 0))
            self.assertEqual((v[f"/ch/{n}/fdr"], v[f"/ch/{n}/$fdr"]), (-144.0, -144.0))
            self.assertEqual(v[f"/ch/{n}/$name"], "")

    def test_shared_defaults_are_uniform(self):
        v = self.st.values
        self.assertEqual(len({v[f"/ch/{n}/eq/on"] for n in range(1, 41)}), 1)
        self.assertEqual(len({v[f"/ch/{n}/col"] for n in range(1, 41)}), 1)

    def test_values_match_their_types(self):
        from wingapi.core.schema import FLOAT_TYPES
        for d in self.st.schema.by_path.values():
            if d.is_node:
                continue
            v = self.st.values[d.path]
            if d.type in FLOAT_TYPES:
                self.assertIsInstance(v, (int, float), d.path)
            elif d.type in ("string", "enum"):
                self.assertIsInstance(v, str, d.path)
            elif d.type == "int":
                self.assertIsInstance(v, int, d.path)

    def test_base_snapshot_untouched(self):
        self.assertEqual(self.base.values["/ch/1/$name"], " Kick")

    def test_show_file_overlay(self):
        st = initialized(self.base)
        with tempfile.NamedTemporaryFile("w", suffix=".snap", delete=False) as f:
            json.dump({"ae_data": {"ch": {"1": {"name": "Vox", "fdr": -5.0}}, "bogus": {"x": 1}}}, f)
        self.assertEqual(apply_show_file(st, f.name), 2)
        self.assertEqual((st.values["/ch/1/name"], st.values["/ch/1/fdr"]), ("Vox", -5.0))


if __name__ == "__main__":
    unittest.main()
