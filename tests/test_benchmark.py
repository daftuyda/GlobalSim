"""Check the single-worker benchmark with fresh seeds and warmups."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from benchmark import make_wires


class BenchmarkTests(unittest.TestCase):
    def test_reseed_only_after_each_pass_over_all_fields(self):
        specs = [{"courseId": 1, "seed": 10}, {"courseId": 2, "seed": 2147483647}]
        rows = list(map(json.loads, make_wires(specs, 5, False)))
        self.assertEqual([(r["courseId"], r["seed"]) for r in rows],
                         [(1, 10), (2, 2147483647), (1, 11), (2, 0), (1, 12)])
        self.assertEqual(specs[0], {"courseId": 1, "seed": 10})

    def test_reject_empty_or_non_object_races_before_launch(self):
        for invalid in ([], [None], [["seed", 1]], ["123"]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                make_wires(invalid, None, False)

    def test_frame_settings_and_single_reply_contract(self):
        spec = {"seed": 1, "omitFrames": True}
        self.assertTrue(json.loads(make_wires([spec], None, False)[0])["omitFrames"])
        full = json.loads(make_wires([spec], None, True)[0])
        self.assertFalse(full.get("omitFrames"))
        self.assertTrue(full["retainAllFrames"])
        with self.assertRaises(ValueError):
            make_wires([{"seeds": [1, 2], "threads": 0}], None, False)
        with self.assertRaises(ValueError):
            make_wires([{"seed": "x"}], 10, False)
