"""Offline comparisons of visible report totals and resume behaviour."""
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import compare_umamoe_summaries as summaries
import run_umamoe_batches as runner
from umamoe_batches import encode, jobs


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.job = next(j for j in jobs(1000, False) if j["id"] == "long-shot")
        self.race = self.job["expectedBody"]["input"]
        self.names = {200302: "Long Shot ○", 200292: "Target in Sight ○"}
        self.site = dict(job="long-shot", input=copy.deepcopy(self.race), runs=1000,
                         build="rust-v1.0.101+resources." + "a"*64,
                         field=[f"Open long-shot runner {i:02d} details " +
                                ("1st in 1000 of 1000" if i == 1 else "4th or lower in 1000 of 1000")
                                for i in range(1, 10)],
                         details=[dict(counts="1/2", rows=["Target in Sight ○ 0.0% 0/1000 - 1000 /1000 -",
                                                          "Long Shot ○ 100.0% 1000/1000 - 0 0 m"])
                                  for _ in range(9)])
        self.local = dict(runs=1000, firstSeed=self.job["baseSeed"], wins={"0": 1000},
                          ranks=list(range(9, 0, -1)),
                          inputSha256=hashlib.sha256(encode(self.race)).hexdigest(),
                          skills=[{"200292": dict(runs=0, procs=0, sumM=0),
                                   "200302": dict(runs=998, procs=998, sumM=0)} for _ in range(9)])

    def test_rare_and_unequal_sample_rates(self):
        test = summaries.fisher_two_sided
        # With two positives split over two groups of two, the probability
        # of both positives falling in either one of the groups is 2/6.
        self.assertAlmostEqual(test(0, 2, 2, 2), 1/3)
        self.assertAlmostEqual(test(1, 10, 11, 14), 0.0027594561852200836)
        self.assertAlmostEqual(test(11, 14, 1, 10), test(1, 10, 11, 14))
        self.assertEqual(test(0, 1000, 1, 10000), 1.0)
        self.assertEqual(test(0, 1000, 0, 10000), 1.0)
        self.assertEqual(test(1000, 1000, 10000, 10000), 1.0)
        self.assertAlmostEqual(test(463, 1000, 4167, 10000), 0.0052829055764873085)
        with self.assertRaises(ValueError):
            test(11, 10, 1, 10)

    def test_visible_counts(self):
        self.assertEqual(summaries.parse_row("A 0.3% 3/1000 75 /1000 922 /1000 1,336 m", 1000),
                         ("A", 3, 75, 922, 1336))
        for bad in ["A 0.3% 3/1000 - 999 /1000 0 m", "A 0.3% 3/999 - 997 /1000 0 m",
                    "A 0.3% 3/1000 - 997 /999 0 m", "A 0.3% 3/1000 - 997 /1000 -",
                    "A 0.0% 0/1000 - 1000 /1000 0 m", "A 0.0% 3/1000 - 997 /1000 0 m"]:
            with self.subTest(row=bad), self.assertRaises(ValueError):
                summaries.parse_row(bad, 1000)

    def test_empty_runner_accepts_only_empty_placeholder(self):
        self.race["runners"][0]["skills"] = []
        self.site["input"]["runners"][0]["skills"] = []
        blank = self.site["details"][0]
        blank.update(counts="0/0", rows=["Skill Act. % Mean dist", "No skill activation data recorded for this Uma."])
        self.assertEqual(summaries.validate_summary(self.site, self.job)[0][2], [])
        blank["rows"] = self.site["details"][1]["rows"]
        with self.assertRaises(ValueError):
            summaries.validate_summary(self.site, self.job)

    def test_compare_by_id_even_when_site_order_changes(self):
        rows = summaries.compare_summary(self.site, self.job, self.local, self.names)
        self.assertEqual(len(rows), 18)
        self.assertEqual(rows[1]["skillId"], 200302)
        self.assertEqual(rows[1]["activationP"], summaries.fisher_two_sided(1000, 1000, 998, 1000))
        self.assertEqual(rows[1]["winP"], 1.0)
        self.assertEqual(rows[1]["deltaPercentagePoints"], -0.2)
        self.assertEqual(rows[1]["siteWins"], 1000)
        self.assertIsNone(rows[0]["siteMeanMetres"])
        self.assertEqual(rows[1]["siteMeanMetres"], 0)

    def test_resampled_panel_keeps_the_site_denominator(self):
        local = copy.deepcopy(self.local)
        local.update(runs=10000, wins={"0": 8800, "2": 1200}, firstSeed=107_000_000)
        for row in local["skills"]:
            row["200302"].update(runs=9980, procs=9980, sumM=9980, sumM2=19960)
        data = summaries.compare_summary(self.site, self.job, local, self.names, fresh_first=107_000_000)
        hit = data[1]
        self.assertEqual(hit["deltaPercentagePoints"], -0.2)
        self.assertEqual((hit["siteSamples"], hit["localSamples"]), (1000, 10000))
        self.assertEqual((hit["siteWins"], hit["localWins"]), (1000, 8800))
        self.assertNotIn("samplesPerSource", hit)
        self.assertEqual(hit["localMeanMetres"], 1.)
        self.assertAlmostEqual(hit["localStdMetres"], 1., places=2)
        self.assertIsNone(data[0]["localStdMetres"])
        self.assertAlmostEqual(hit["standardizedDifference"], -1.416, places=3)
        with self.assertRaises(ValueError):
            summaries.compare_summary(self.site, self.job, local, self.names)
        with self.assertRaises(ValueError):
            summaries.compare_summary(self.site, self.job, self.local, self.names, fresh_first=107_000_000)

    def test_resampled_panel_rejects_invalid_counts(self):
        for change in (lambda s: s.update(wins={"0": 999}),
                       lambda s: s["skills"][0]["200302"].update(runs=1001),
                       lambda s: s["skills"][0]["200302"].update(procs=12),
                       lambda s: s["skills"][0]["200302"].update(sumM2=-1)):
            local = copy.deepcopy(self.local)
            local.update(firstSeed=107_000_000)
            for row in local["skills"]:
                row["200302"].update(sumM2=0.)
            change(local)
            with self.subTest(change=change), self.assertRaises(ValueError):
                summaries.compare_summary(self.site, self.job, local, self.names, fresh_first=107_000_000)

    def test_reject_wrong_input_counts_duplicates_and_truncation(self):
        for change in (lambda s: s["input"].update(seed=1),
                       lambda s: s["field"].reverse(),
                       lambda s: s["details"].pop(),
                       lambda s: s["details"][0].update(counts="2/2"),
                       lambda s: s["details"][0].update(rows=[s["details"][0]["rows"][0]]*2)):
            other = copy.deepcopy(self.site)
            change(other)
            with self.assertRaises(ValueError):
                summaries.compare_summary(other, self.job, self.local, self.names)
        self.local["inputSha256"] = "0"*64
        with self.assertRaises(ValueError):
            summaries.compare_summary(self.site, self.job, self.local, self.names)

    def test_summary_prevents_double_submission_without_opening_a_browser(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            self.assertIsNone(runner.previous_result(out, self.job))
            (out / "visible").mkdir()
            receipt = out / "long-shot.started"
            receipt.write_text(json.dumps(dict(job="long-shot", source="visible", runs=1000,
                                               seed=self.job["baseSeed"])), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "may already have run"):
                runner.previous_result(out, self.job)
            dest = out / "visible" / "long-shot-1000.json"
            dest.write_bytes(encode(self.site))
            self.assertEqual(runner.collect_one(None, None, out, self.job), "verified summary only")
            self.site["input"]["course_id"] = 0
            dest.write_bytes(encode(self.site))
            with self.assertRaisesRegex(ValueError, "planned input"):
                runner.previous_result(out, self.job)
