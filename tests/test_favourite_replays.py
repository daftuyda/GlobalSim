"""Check the paired replay audit without any private game captures."""
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from check_favourite_replays import audit, compare_replay, rank_metrics, read_capture, requests_for


class FavouriteReplayTest(unittest.TestCase):
    def setUp(self):
        self.race = dict(seed=981, horses=[
            dict(popularity=4, skills=[dict(skillId="200302")]),
            dict(popularity=1, skills=[dict(skillId="200301")]),
        ])
        self.capture = dict(finish=[(94., 1), (93., 0)], events=[(0, 200302, 0, 0.)])
        self.answer = dict(seed=981, results=[
            dict(popularity=4, finishTimeRaw=94., finishOrder=1),
            dict(popularity=1, finishTimeRaw=93., finishOrder=0),
        ], skillDetailEvents=[dict(horseIndex=0, skillId=200302, detailIndex=0, t=0.)])

    def test_only_change_the_rank(self):
        original = copy.deepcopy(self.race)
        supplied, hidden = requests_for(self.race)
        self.assertEqual(supplied, original)
        self.assertEqual(hidden, dict(seed=981, horses=[dict(skills=h["skills"]) for h in original["horses"]]))
        self.assertEqual(self.race, original)

    def test_inactive_holders_and_changes_to_the_first_skill(self):
        totals, skills, issues = compare_replay(self.race, self.capture, self.answer)
        self.assertEqual(totals["skillEventsExact"], 1)
        self.assertEqual(skills["Long Shot"]["matchingHolders"], 2)
        self.assertEqual(issues, [])
        self.answer["skillDetailEvents"][0]["t"] = 0.000001
        totals, skills, issues = compare_replay(self.race, self.capture, self.answer)
        self.assertEqual(totals["skillEventsExact"], 0)
        self.assertEqual(skills["Long Shot"]["matchingHolders"], 1)
        self.assertEqual(skills["Long Shot"]["missed"], 0)
        self.assertEqual(issues[0]["skillId"], 200302)

    def test_repeated_event_and_missing_activation(self):
        self.answer["skillDetailEvents"] *= 2
        totals, skills, issues = compare_replay(self.race, self.capture, self.answer)
        self.assertEqual(totals["localEvents"], 2)
        self.assertEqual(totals["matchedEvents"], 1)
        self.assertEqual(totals["skillEventsExact"], 0)
        self.answer["skillDetailEvents"] = []
        _, skills, _ = compare_replay(self.race, self.capture, self.answer)
        self.assertEqual(skills["Long Shot"]["missed"], 1)

    def test_rank_metrics_keep_style_and_skill_eligibility_separate(self):
        source = [dict(popularity=i+1, strategy=style) for i, style in
                  enumerate(["Nige", "Sasi", "Oikomi", "Oonige"])]
        result = [dict(popularity=i) for i in (4, 3, 2, 1)]
        metrics = rank_metrics(source, result)
        self.assertEqual(metrics["favoriteCorrect"], 0)
        self.assertEqual(metrics["favoriteStyleCorrect"], 1)
        self.assertEqual(metrics["longShotCorrect"], 2)
        self.assertEqual(metrics["topThreeSetCorrect"], 0)
        source[-1]["strategy"] = "Senkou"
        self.assertEqual(rank_metrics(source, result)["favoriteStyleCorrect"], 0)
        self.assertEqual(rank_metrics(source, source)["topThreeSetCorrect"], 1)
        self.assertEqual(rank_metrics(source, source)["longShotCorrect"], 4)
        result[0]["popularity"] = 1
        with self.assertRaises(ValueError):
            rank_metrics(source, result)

    def test_report_includes_new_skills_and_checks_delays_separately(self):
        for sid, label in ((210271, "Grand Masters"), (100101111, "Global evolution")):
            with self.subTest(skill=sid):
                self.race["horses"][0]["skills"] = [dict(skillId=sid)]
                self.capture["events"] = [(0, sid, 0, 0.)]
                self.capture["starts"] = [0.05, 0.01]
                self.answer["skillDetailEvents"][0]["skillId"] = sid
                for runner in self.answer["results"]:
                    runner["startDelayTime"] = 0.05
                totals, skills, issues = compare_replay(self.race, self.capture, self.answer)
                self.assertEqual(skills[label]["gameActive"], 1)
                self.assertEqual(totals["starts"], 1)
                self.assertEqual(totals["allStarts"], 0)
                self.assertEqual(totals["finishAndSkills"], 1)
                self.assertEqual(totals["allChecked"], 0)
                self.answer["results"][1]["startDelayTime"] = 0.01
                exact, _, _ = compare_replay(self.race, self.capture, self.answer)
                self.assertEqual(exact["allChecked"], 1)
                self.assertEqual(issues, [])

    def test_unlabelled_exports_are_kept_separate_from_observed_practice(self):
        adapter = SimpleNamespace(
            build_input=lambda game, _: (
                dict(skillData={}, dataSignature="x", horses=[dict(popularity=1)]),
                [dict(finishTimeRaw=80., finishOrder=0)], None, []),
            read_replay=lambda data: (dict(results=[
                SimpleNamespace(finish_time_raw=80., finish_order=0, start_delay_time=0.01)]), []))
        saved = dict(horseACT_version="1.1.7", raceType="Single", simDataBase64="AQ==")
        observed = dict(saved, sourceMode="observed_practice", gameBuild="1.35.2", raceType="Practice")
        encode = lambda game: json.dumps(game).encode()
        with self.assertRaises(ValueError):
            read_capture(encode(saved), adapter)
        with self.assertRaises(ValueError):
            read_capture(encode(observed), adapter, unverified=True)
        self.assertEqual(read_capture(encode(saved), adapter, unverified=True)[1]["build"], "unknown")
        self.assertEqual(read_capture(encode(observed), adapter)[1]["build"], "1.35.2")

    def test_paddock_ground_hypothesis_is_separate_and_practice_only(self):
        def build(game, _):
            horses = [dict(popularity=i+1, skills=[], strategy="Sasi") for i in range(2)]
            spec = dict(seed=10, horses=horses, skillData={}, dataSignature="x",
                        singleMode=game["raceType"] == "Single", groundCondition="soft")
            return spec, [dict(finishTimeRaw=80.+i, finishOrder=i) for i in range(2)], None, []

        def decode(_):
            return dict(results=[SimpleNamespace(finish_time_raw=80.+i, finish_order=i,
                                                  start_delay_time=0.01) for i in range(2)]), []

        def worker(engine, inputs):
            for spec in inputs:
                self.assertEqual(spec["groundCondition"], "soft")
                supplied = "popularity" in spec["horses"][0]
                late_draw = spec.get("paddockGroundKnown") is False
                if late_draw:
                    self.assertFalse(spec["singleMode"])
                order = [1, 2] if supplied or late_draw else [2, 1]
                yield dict(seed=10, results=[dict(popularity=p, startDelayTime=0.01,
                           finishTimeRaw=80.+i, finishOrder=i) for i, p in enumerate(order)],
                           skillDetailEvents=[])

        with tempfile.TemporaryDirectory() as folder:
            records = []
            for name, raw in (("Practice", "YQ=="), ("Single", "Yg==")):
                path = Path(folder) / (name + ".json")
                path.write_bytes(json.dumps(dict(horseACT_version="1.1.7", raceType=name,
                                                  simDataBase64=raw)).encode())
                records.append(dict(path=path, sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
            with patch("check_favourite_replays.simulate", side_effect=worker):
                result = audit(Path(__file__), records, SimpleNamespace(build_input=build, read_replay=decode),
                               unverified=True, check_paddock_ground=True)

        self.assertEqual(result["modes"]["estimated"]["totals"]["races"], 2)
        self.assertEqual(result["modes"]["estimated"]["totals"]["ranks"], 0)
        self.assertEqual(result["modes"]["supplied"]["totals"]["ranks"], 4)
        alternate = result["unknownPracticeGround"]["estimated"]
        self.assertEqual(set(alternate["byType"]), {"Practice"})
        self.assertEqual(alternate["totals"]["races"], 1)
        self.assertEqual(alternate["totals"]["ranks"], 2)

    def test_archive_requires_build_provenance_and_a_career_field(self):
        adapter = SimpleNamespace(
            build_input=lambda game, _: (
                dict(skillData={}, dataSignature="x", singleMode=True, horses=[dict(popularity=1)]),
                [dict(finishTimeRaw=80., finishOrder=0)], None, []),
            read_replay=lambda data: (dict(results=[
                SimpleNamespace(finish_time_raw=80., finish_order=0, start_delay_time=.04)]), []))
        game = dict(raceType="Single", gameBuild="1.35.2", resourceVersion="10008200",
                    masterSha256="a" * 64, simDataBase64="YQ==")

        def load(**changes):
            return read_capture(json.dumps(dict(game, **changes)).encode(), adapter, career_archive=True)

        self.assertEqual(load()[1]["build"], "1.35.2")
        for field, value in (("gameBuild", ""), ("raceType", "Practice"), ("masterSha256", "x" * 64),
                             ("sourceMode", "observed_practice"), ("resourceVersion", ""),
                             ("horseACT_version", "1.1.7")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                load(**{field: value})
        with self.assertRaises(ValueError):
            read_capture(json.dumps(game).encode(), adapter)

    def test_paddock_marks_are_scored_separately_from_race_results(self):
        self.capture["marks"] = [[1, 1, 2], [2, 2, 1]]
        self.answer["results"][0]["estimatedMarkRanks"] = [2, 1, 2]
        self.answer["results"][1]["estimatedMarkRanks"] = [1, 2, 1]
        totals, _, _ = compare_replay(self.race, self.capture, self.answer)
        self.assertEqual(totals["allChecked"], 1)
        self.assertEqual(totals["markCount"], 6)
        self.assertEqual(totals["marksCorrect"], 4)

    def test_wrong_seed_or_dropped_runner_fails(self):
        for field, value in [("seed", 1), ("results", self.answer["results"][:1])]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                compare_replay(self.race, self.capture, dict(self.answer, **{field: value}))
