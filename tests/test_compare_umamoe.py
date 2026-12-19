"""Synthetic report-v2 examples for the offline comparison."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import compare_umamoe as cmp
from umamoe_batches import jobs


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.remote = {
            "schema_version": 5, "engine_build": "test", "runs": 2, "seeds": [47, 38],
            "report": {"version": 2, "clock": "simulation_elapsed",
                       "telemetry": {"finish_seconds": [95, 97, 93, 96, 94, 99]}},
            "finish_times": [[111, 109, 110], [114, 113, 115]],
            "finish_order": [[1, 2, 0], [1, 0, 2]], "gates": [[2, 1, 3]]*2, "moods": [[3, 5, 1]]*2,
            "skill_procs": [{"activations": [[0, 210271, 0, 10, 0.666, 8, 3, 1, 0, 1]],
                             "effects": [[0, 31, 1, 0.4]]}, {"activations": [], "effects": []}]}
        identity = dict(horseIndex=0, skillId=210271, detailIndex=0, t=0.666)
        self.local = {"seed": 47, "results": [dict(finishOrder=i, finishTimeRaw=t)
                      for i, t in [(2, 95), (0, 93), (1, 94)]],
                      "skillDetailEvents": [identity],
                      "skillTargetEvents": [dict(identity, abilityTargets=[[0]])],
                      "skillEffectEvents": [dict(identity, abilityIndex=0, type=31, value=0.4, duration=3)]}

    def test_elapsed_clock_and_inverse_order(self):
        cmp.validate(self.remote, 3)
        stats = cmp.compare_one(self.remote, 0, self.local)
        self.assertTrue(stats["finishExact"])
        self.assertTrue(stats["orderExact"])
        self.assertTrue(stats["activationsExact"])
        self.assertTrue(stats["effectsExact"])
        self.assertTrue(stats["targetsExact"])
        self.local["skillTargetEvents"][0]["abilityTargets"] = [[2]]
        self.assertFalse(cmp.compare_one(self.remote, 0, self.local)["targetsExact"])
        self.local["skillEffectEvents"][0]["value"] += 0.01
        self.assertFalse(cmp.compare_one(self.remote, 0, self.local)["effectsExact"])
        self.local["skillDetailEvents"].clear()
        self.assertFalse(cmp.compare_one(self.remote, 0, self.local)["activationsExact"])

    def test_gate_and_mood_groups_share_one_stream_and_keep_sample_indices(self):
        race = next(iter(jobs(1000, True)))["expectedBody"]["input"]
        race = dict(race, runners=race["runners"][:3])
        remote = self.remote
        remote.update(runs=3, seeds=[47, 38, 51], gates=[[2, 1, 3], [1, 2, 3], [2, 1, 3]],
                      moods=[[3, 5, 1], [4, 2, 3], [3, 5, 1]])
        remote["report"]["telemetry"]["finish_seconds"] = [95, 97, 95, 93, 96, 93, 94, 99, 94]
        for key in ("finish_order", "skill_procs"):
            remote[key].append(remote[key][0])
        received = []

        def answers(engine, inputs, **options):
            for req in inputs:
                for seed in req.get("seeds", [req["seed"]]):
                    received.append((seed, req["horses"][0]["gateIndex"], req["horses"][0]["mood"]))
                    rows = [dict(r, popularity=i+1) for i, r in enumerate(self.local["results"])]
                    yield dict(self.local, seed=seed, results=rows)

        with tempfile.TemporaryDirectory() as folder, patch.object(cmp, "simulate", side_effect=answers) as call:
            saved = Path(folder) / "simulation-gates.json.gz"
            cmp.write_compact(saved, race, remote, inferred_moods=False)
            report = cmp.compare(saved, Path("engine"), 4)
        self.assertEqual(received, [(47, 1, 0), (51, 1, 0), (38, 0, 1)])
        self.assertEqual(report["counts"]["finishExact"], 2)
        self.assertEqual(report["differences"][0]["sampleIndex"], 1)
        self.assertEqual(call.call_count, 1)

    def test_comparison_archive_replays_without_visual_telemetry(self):
        race = {"runners": [{"motivation": 3}] * 3}
        self.remote["report"]["telemetry"]["frames"] = list(range(5000))
        original = copy.deepcopy(self.remote)
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "simulation-test.json.gz"
            cmp.write_compact(path, race, self.remote)
            self.assertEqual(self.remote, original)
            saved = cmp.read_export(path)
            self.assertEqual(saved["input"], race)
            self.assertNotIn("frames", saved["result"]["report"]["telemetry"])
            self.assertEqual(cmp.compare_one(saved["result"], 0, self.local),
                             cmp.compare_one(original, 0, self.local))
            self.assertEqual(saved["result"]["skill_procs"], original["skill_procs"])
            self.assertEqual(saved["result"]["gates"], original["gates"])
            self.assertEqual(saved["result"]["moods"], original["moods"])
            # Repeated saves are idempotent and never replace another panel.
            before = path.read_bytes()
            cmp.write_compact(path, race, self.remote)
            self.remote["seeds"][0] += 1
            with self.assertRaises(ValueError):
                cmp.write_compact(path, race, self.remote)
            self.assertEqual(path.read_bytes(), before)
            path.write_bytes(before[:-5])
            with self.assertRaises(ValueError):
                cmp.read_export(path)

    def test_ten_thousand_saved_races_keep_seeds_and_fixed_moods(self):
        race = next(jobs(1000, True))["expectedBody"]["input"]
        race = dict(race, runners=race["runners"][:3])
        result = self.remote
        result.update(runs=10_000, seeds=list(range(10_000)))
        result["moods"] = [[h["motivation"] for h in race["runners"]]] * result["runs"]
        for k in ("gates", "finish_order", "skill_procs"):
            result[k] *= 5_000
        # One contiguous time series per runner, unlike the per-race arrays.
        clock = result["report"]["telemetry"]
        times = clock["finish_seconds"]
        clock["finish_seconds"] = [t for i in range(0, len(times), 2) for t in times[i:i+2] * 5_000]

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "simulation-large.json.gz"
            cmp.write_compact(path, race, result, inferred_moods=True)
            self.assertNotIn("moods", cmp.read_export(path)["result"])
            received = []

            def answers(engine, inputs, **options):
                for req in inputs:
                    for seed in req["seeds"]:
                        received.append(seed)
                        rows = [dict(r, popularity=i+1) for i, r in enumerate(self.local["results"])]
                        yield dict(self.local, seed=seed, results=rows)

            with patch.object(cmp, "simulate", side_effect=answers):
                report = cmp.compare(path, Path("engine"), 4)
            self.assertEqual(report["runs"], 10_000)
            self.assertEqual(report["counts"]["finishExact"], 5_000)
            self.assertEqual(report["counts"]["runnerTimesExact"], 15_000)
            self.assertEqual(report["moodSource"], "fixed input")
            self.assertEqual(received, result["seeds"])
        for invalid in (0, True, 10_001):
            with self.assertRaisesRegex(ValueError, "Bad sample count"):
                cmp.validate(dict(result, runs=invalid), 3)

    def test_compact_rejects_invalid_input_before_saving(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "simulation-test.json.gz"
            bad = copy.deepcopy(self.remote)
            bad["finish_order"][0] = [1, 2, 2]
            with self.assertRaises(ValueError):
                cmp.write_compact(path, {"runners": [{}, {}, {}]}, bad)
            self.assertFalse(path.exists())

    def test_wrong_seed_or_clock_is_not_a_match(self):
        with self.assertRaises(ValueError):
            cmp.compare_one(self.remote, 1, self.local)
        for field, value in (("clock", "display"), ("version", 3)):
            bad = copy.deepcopy(self.remote)
            bad["report"][field] = value
            with self.assertRaises(ValueError):
                cmp.validate(bad, 3)
        self.remote["gates"][0][1] = 2
        with self.assertRaises(ValueError):
            cmp.validate(self.remote, 3)


if __name__ == "__main__":
    unittest.main()
