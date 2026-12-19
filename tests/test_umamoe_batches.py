"""Offline build-code and queue contract checks. No browser or account required."""
import base64
import gzip
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import umamoe_batches as batches


class QueueTests(unittest.TestCase):
    def test_every_job_roundtrips(self):
        jobs = list(batches.jobs(1000, True))
        self.assertGreater(len(jobs), 20)
        self.assertEqual(len({j["id"] for j in jobs}), len(jobs))
        self.assertEqual(len({j["baseSeed"] for j in jobs}), len(jobs))
        skills = set()
        counts = {}
        for job in jobs:
            decoded = json.loads(gzip.decompress(base64.b64decode(job["code"], validate=True)))
            expected = job["expectedBody"]["input"]
            page = decoded["page"]
            self.assertEqual(int(page["seed"]), job["baseSeed"])
            self.assertEqual(int(page["runs"]), job["runs"])
            self.assertEqual(decoded["courseId"], expected["course_id"])
            self.assertEqual(page["gateOrder"], "sent")
            self.assertEqual(len(page["field"]), job["runners"])
            for horse, raw in zip(page["field"], expected["runners"], strict=True):
                ids = [v["skillId"] for v in horse["skills"]]
                self.assertEqual(ids, [v["skill_id"] for v in raw["skills"]])
                self.assertEqual(sorted(set(ids)), ids)
                self.assertEqual(horse["frameOrder"], raw["frame_order"])
                self.assertEqual(horse["teamId"], raw["team_id"])
                self.assertEqual(horse["trainee"]["runningStyle"], raw["running_style"])
                for k, v in raw["stats"].items():
                    self.assertEqual(int(horse["trainee"][k]), v)
                skills.update(ids)
                for skill in set(batches.GODDESSES).intersection(ids):
                    counts.setdefault(skill, set()).add(len(ids) - 1)
        self.assertTrue({200302, 200292, 200321, 104901211}.issubset(skills))
        for skill in batches.GODDESSES:
            self.assertTrue({0, 1, 19, 20, 21}.issubset(counts[skill]))
        data = json.loads((ROOT / "data/skill_data.json").read_bytes())
        self.assertTrue(all("popularity" in data[str(i)] for i in skills))
        self.assertTrue({int(k) for k, v in data.items()
                         if "popularity" in v and v["rarity"] == 6}.issubset(skills))

    def test_reproducible_campaign(self):
        first = list(batches.jobs(50, False))
        self.assertEqual(first, list(batches.jobs(50, False)))
        self.assertTrue(all(x["runs"] == 50 and x["expectedBody"]["runs"] == 50 for x in first))
        with self.assertRaises(ValueError):
            list(batches.jobs(1001, False))
        with self.assertRaises(ValueError):
            list(batches.jobs(0, False))


if __name__ == "__main__":
    unittest.main()
