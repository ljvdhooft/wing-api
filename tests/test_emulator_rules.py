"""Replays change sequences recorded on a real WING Compact (reference/console-links*.json)
and checks that the emulator produces exactly the same change events."""
import json
import unittest
from pathlib import Path

from wingapi.emulator import State
from wingapi.emulator.server import bundled_snapshot

REF = Path(__file__).resolve().parent.parent / "reference"
IGNORED = ("/cfg/mon/", "/$stat/time")  # monitor dim level on solo: not modelled


def relevant(events):
    return sorted((p, v) for p, v in events if not p.startswith(IGNORED))


class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = State.from_snapshot(bundled_snapshot())

    def fresh(self, before: dict) -> tuple[State, list]:
        st = State(self.base.schema, self.base.values, self.base.info, self.base.curve)
        st.values.update({"/ch/1/in/conn/grp": "A", "/ch/1/in/conn/in": 1})
        st.values.update(before)
        events = []
        st.listeners.append(lambda d, v, src: events.append((d.path, v)))
        return st, events

    def replay(self, st, events, case):
        events.clear()
        path, value = case["set"]
        st.set(path, value, source="client")
        self.assertEqual(relevant(events), relevant(map(tuple, case["events"])), case["case"])

    def test_names_and_solo(self):
        rec = json.loads((REF / "console-links-3.1-0.json").read_text())
        st, events = self.fresh(rec["before"])
        for case in rec["cases"]:
            with self.subTest(case["case"]):
                self.replay(st, events, case)
        self.assertEqual(st.get("/$stat/solo"), 0)
        self.assertEqual((st.get("/ch/1/$sololed"), st.get("/ch/2/$sololed")), (0, 0))

    def test_custom_link_and_exclusive_solo(self):
        rec = json.loads((REF / "console-links2-3.1-0.json").read_text())
        before = rec["before"]
        st, events = self.fresh(before)
        st.values.update({"/ch/1/$name": " Kick", "/io/in/A/1/name": " Kick"})
        restore = ("/ch/1/name", "/ch/1/col", "/io/in/A/1/col", "/io/in/A/1/icon")
        for i, case in enumerate(rec["cases"]):
            with self.subTest(case["case"]):
                self.replay(st, events, case)
                for p, v in case["read"].items():
                    self.assertEqual(st.get(p), v, f"{case['case']}: {p}")
            if case["case"].startswith("src icon"):  # the recording script restored these here
                for p in restore:
                    st.set(p, before[p], source="client")

    def test_connection_change_follows_new_source(self):
        st, events = self.fresh({"/ch/1/clink": 1, "/io/in/A/1/name": "Kick", "/io/in/A/2/name": "Snare"})
        st.set("/ch/1/in/conn/in", 2, source="client")
        self.assertEqual(st.get("/ch/1/$name"), "Snare")
        self.assertIn(("/ch/1/$name", "Snare"), events)

    def test_strip_without_link_mirrors_own_name(self):
        st, events = self.fresh({})
        st.set("/bus/1/name", "MON 1", source="client")
        self.assertEqual(st.get("/bus/1/$name"), "MON 1")


if __name__ == "__main__":
    unittest.main()
