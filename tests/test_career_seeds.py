"""Check seed inference against the independent .NET fixture, without any private replays."""

import json
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from career_seeds import recover_seed


def single(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def saved_starts(seed):
    rows = json.loads((ROOT / "tests/fixtures/retail_rng_dotnet.json").read_bytes())
    draws = next(row["integers"] for row in rows if row["seed"] == seed)
    return [single(single(x / 2147483647) * single(.1)) for x in draws[2:]]


class CareerSeedTests(unittest.TestCase):
    def setUp(self):
        self.starts = saved_starts(953795537)
        self.race = dict(seed=7, singleMode=True, horses=[
            dict(gateIndex=i, skills=[]) for i in range(len(self.starts))])

    def test_four_gates_are_sufficient_and_other_starts_are_held_out(self):
        result = recover_seed(self.race, self.starts)
        self.assertEqual(result.seed, 953795537)
        self.assertEqual(result.first_draw, 2)
        self.assertEqual(result.anchor_gates, (0, 1, 2, 3))
        self.assertEqual(recover_seed(self.race, self.starts[:4] + [0.] * (len(self.starts) - 4)), result)
        self.assertEqual(self.race["seed"], 7)

    def test_gate_order_and_modified_start_skills(self):
        self.race["horses"][0]["skills"] = [{"skillId": "200431"}]
        self.starts[0] = 0.0
        self.race["horses"].reverse()
        result = recover_seed(self.race, self.starts[::-1])
        self.assertEqual(result.seed, 953795537)
        self.assertEqual(result.anchor_gates, (1, 2, 3, 4))

    def test_rejects_inconsistent_or_insufficient_evidence(self):
        bad = self.starts.copy()
        bad[2] = saved_starts(1)[2]
        self.assertIsNone(recover_seed(self.race, bad))
        self.assertIsNone(recover_seed(self.race, [0.] * len(self.starts)))
        self.assertIsNone(recover_seed(dict(self.race, singleMode=False), self.starts))
        self.assertIsNone(recover_seed(dict(self.race, horses=self.race["horses"][:4]), self.starts[:4]))
        self.race["horses"][0]["gateIndex"] = 1
        self.assertIsNone(recover_seed(self.race, self.starts))

    def test_unchanged_or_equivalent_seed_is_not_a_recovery(self):
        self.race["seed"] = -953795537
        self.assertIsNone(recover_seed(self.race, self.starts))

    def test_audit_keeps_the_exported_and_recovered_results_separate(self):
        import hashlib
        import tempfile
        from unittest.mock import patch

        import check_favourite_replays as checker

        race = self.race
        for i, horse in enumerate(race["horses"]):
            horse.update(popularity=i + 1, strategy="Senkou")
        race["courseId"] = 10504
        case = dict(starts=self.starts, build="unknown", raceType="Single", digest="example",
                    finish=[(90 + i, i) for i in range(len(self.starts))], events=[])

        def worker(_, inputs):
            for request in inputs:
                fixed = request["seed"] == 953795537
                yield dict(seed=request["seed"], skillDetailEvents=[], results=[
                    dict(popularity=i + 1, estimatedMarkRanks=[i + 1] * 3, startDelayTime=x if fixed else 0,
                         finishOrder=i, finishTimeRaw=90 + i if fixed else 120 + i)
                    for i, x in enumerate(self.starts)])

        with tempfile.TemporaryDirectory() as folder, patch.object(checker, "simulate", worker), \
                patch.object(checker, "read_capture", return_value=(race, case)):
            path = Path(folder) / "source.json"
            path.write_bytes(b"{}")
            records = [dict(path=path, sha256=hashlib.sha256(b"{}").hexdigest())]
            recovered = Path(folder) / "requests.jsonl"
            with self.assertRaises(ValueError):
                checker.audit(path, records, None, recover_career_seeds=True)
            result = checker.audit(path, records, None, unverified=True, recover_career_seeds=True,
                                   recovered_inputs=recovered)
            extra = result["careerSeedRecovery"]
            self.assertEqual(extra["attempted"], 1)
            self.assertEqual(extra["identified"], 1)
            for mode in ("supplied", "estimated"):
                self.assertEqual(result["modes"][mode]["totals"]["allChecked"], 0)
                fixed = extra["modes"][mode]["totals"]
                self.assertEqual(fixed["allChecked"], 1)
                self.assertEqual(fixed["heldOutStarts"], len(self.starts) - 4)
            self.assertEqual(json.loads(recovered.read_bytes())["seed"], 953795537)
            self.assertEqual(race["seed"], 7)
            self.assertEqual(path.read_bytes(), b"{}")

            # A separate archive can carry marks stripped from the reference.
            marks = [[i + 1] * 3 for i in range(len(self.starts))]
            entry = dict(records[0], replaySha256="wrong", paddockMarks=marks)
            with self.assertRaises(ValueError):
                checker.audit(path, [entry], None, career_archive=True)
            entry["replaySha256"] = case["digest"]
            bad = dict(entry, paddockMarks=[marks[0]] * len(marks))
            with self.assertRaises(ValueError):
                checker.audit(path, [bad], None, career_archive=True)
            report = checker.audit(path, [entry], None, career_archive=True, recover_career_seeds=True)
            self.assertEqual(report["source"], "career_archive")
            self.assertEqual(report["modes"]["estimated"]["totals"]["marksCorrect"], 3 * len(marks))
            self.assertEqual(report["careerSeedRecovery"]["identified"], 1)
            self.assertEqual(records[0].keys(), {"sha256", "path"})
