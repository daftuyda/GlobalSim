"""Behaviour checks against the JSON worker. Run with --engine path/to/worker."""
import argparse
import copy
import hashlib
import json
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

from compare_umamoe import request, simulate
from umamoe_batches import FILLERS as INACTIVE
from umamoe_batches import GODDESSES, encode, jobs, resample_seed

ROOT = Path(__file__).resolve().parents[1]


class GlobalSkills(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker = subprocess.Popen([ENGINE], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, text=True)
        cls.base = json.loads((ROOT / "examples/v77-race.jsonl").read_bytes())
        cls.base.pop("skillData")
        cls.base.pop("dataSignature", None)
        cls.table = json.loads((ROOT / "data/skill_data.json").read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.worker.stdin.close()
        cls.worker.wait(timeout=20)
        cls.worker.stdout.close()

    def run_race(self, skills, *, seed=12345, table=None, setup=None, full=False, **extra):
        race = copy.deepcopy(self.base)
        race.update(seed=seed, omitFrames=not full)
        race.update(extra)
        race["horses"][0]["skills"] = skills
        if table is not None:
            race["skillData"] = table
        if setup:
            setup(race["horses"])
        self.worker.stdin.write(json.dumps(race) + "\n")
        self.worker.stdin.flush()
        result = json.loads(self.worker.stdout.readline())
        self.assertNotIn("error", result, str(result.get("error")))
        return result

    def ids(self, result):
        return [e["skillId"] for e in result["skillDetailEvents"] if e["horseIndex"] == 0]

    def test_examples_keep_diagnostics_independent_of_race_outcomes(self):
        for name in ("global-race", "favourites"):
            with self.subTest(name=name):
                race = json.loads((ROOT / f"examples/{name}.jsonl").read_bytes())
                plain = dict(race, includePopularity=False, includeSkillEffects=False)
                output, baseline = simulate(ENGINE, [race, plain])
                if name == "favourites":
                    self.assertEqual([h["popularity"] for h in output["results"]], list(range(9, 0, -1)))
                    for skill, expected in [(200301, [1, 2, 3, 4, 5, 6]), (200291, [3, 6, 9]), (200321, [9])]:
                        holders = [e["horseIndex"] + 1 for e in output["skillDetailEvents"] if e["skillId"] == skill]
                        self.assertCountEqual(holders, expected)
                else:
                    boosts = {e["horseIndex"]: round(e["value"], 6) for e in output["skillEffectEvents"]
                              if e["skillId"] == 210271}
                    self.assertEqual(boosts, {0: 0.4, 1: 0.404, 2: 0.404})
                output.pop("skillEffectEvents")
                for h in output["results"]:
                    for key in ("popularity", "popularityEstimated", "estimatedMarkRanks"):
                        h.pop(key)
                self.assertEqual(output, baseline)

    def test_acquired_skills(self):
        for skill, seed, amount in [(210261, 6, 3500), (210262, 6, 1500),
                                    (210271, 12345, 4000), (210272, 12345, 2000),
                                    (210281, 12345, 3500), (210282, 12345, 1500)]:
            with self.subTest(skill=skill):
                low = self.run_race([skill], seed=seed, full=True)
                capped = self.run_race([skill] + INACTIVE[:20], seed=seed, full=True)
                self.assertEqual(self.ids(low), [skill])
                self.assertEqual(self.ids(capped), [skill])
                self.assertTrue(low["frames"] != capped["frames"])
                self.assertTrue(capped == self.run_race([skill] + INACTIVE, seed=seed, full=True))
                direct = copy.deepcopy(self.table[str(skill)])
                effect = direct["alternatives"][0]["effects"][0]
                effect.update(modifier=amount, valueUsage=1)
                self.assertTrue(low == self.run_race([skill], seed=seed, full=True,
                                                     table={str(skill): direct}))

    def assert_replay(self, race, seed, places, elapsed):
        gates = [h["frame_order"] for h in race["runners"]]
        moods = [h["motivation"] for h in race["runners"]]
        result, = simulate(ENGINE, [request(race, gates, moods, [seed], 1)])
        rows = result["results"]
        self.assertEqual("".join(str(r["finishOrder"]+1) for r in rows), places)
        self.assertEqual(round(min(r["finishTimeRaw"] for r in rows), 3), elapsed)
        return result

    def test_reference_replays(self):
        # uma.moe rust-v1.0.101, Run one race. Each seed was selected before
        # checking the site. For the six count fields, caps of both 19 and 21
        # changed placements. The other fields isolate alternative effects.
        # Digits are 1-based placings in source order, times are replay seconds.
        examples = {
            "count-210261": (1010003, "124359768", 96.035),
            "count-210262": (1020008, "146325789", 96.139),
            "count-210271": (1030002, "128435967", 96.053),
            "count-210272": (1040014, "172894563", 96.049),
            "count-210281": (1050350, "164392785", 96.057),
            "count-210282": (1061909, "135264789", 96.184),
            "count-types": (8461298, "173425698", 96.148),
            "lottery": (8464361, "986754321", 95.553),
            "lottery-base": (8465335, "987546321", 95.866),
            "evo-10504-01": (8474451, "632987415", 95.587),  # Fully Focused
            "evo-10504-13": (8486486, "512364978", 96.141),  # Mummy's Sweet Whispers
            "evo-10504-17": (8491665, "456173892", 96.040),  # Cynical Charm
        }
        fields = {j["id"]: j["expectedBody"]["input"] for j in jobs(1000, True)}
        for field, (seed, places, elapsed) in examples.items():
            with self.subTest(field=field):
                self.assert_replay(fields[field], seed, places, elapsed)

    def test_reference_skill_starts(self):
        # The site shows one effect in the replay tooltip. Compare only that
        # type at its displayed precision, plus the full order and race clock.
        # Inputs: field, seed, runner, skill, metres, type, amount, seconds,
        #         places in source order, winning elapsed time.
        examples = [
            ("evo-long", 118001492, 1, 100103111, 2635, 27, 0.35, 9.6, "124839657", 163.928),
            ("evo-10504-19", 208038084, 2, 107101211, 1691, 27, 0.45, 6.0, "435168729", 95.643),
            ("gap-1", 208012084, 7, 100571, 637, 27, 0.27, 8.4, "329145786", 65.484),
            ("evo-10811-01", 208039037, 7, 101302111, 997, 27, 0.15, 9.6, "869415372", 163.963),
            ("evo-10811-02", 208040076, 6, 102501211, 627, 27, 0.15, 9.6, "987214356", 162.916),
            ("evo-10504-09", 208028078, 5, 102702111, 692, 31, 0.40, 6.0, "316724859", 95.660),
            ("evo-10504-01", 208020066, 2, 100101211, 1670, 27, 0.45, 4.8, "619847235", 95.710),
        ]
        fields = {j["id"]: j["expectedBody"]["input"] for j in jobs(1000, True)}
        for field, seed, runner, skill, metres, kind, amount, seconds, places, elapsed in examples:
            with self.subTest(field=field, seed=seed, skill=skill):
                result = self.assert_replay(fields[field], seed, places, elapsed)
                shown = [(round(e["distance"]), round(e["value"], 2), round(e["duration"], 1))
                         for e in result["skillEffectEvents"]
                         if (e["horseIndex"], e["skillId"], e["type"]) == (runner-1, skill, kind)]
                self.assertEqual(shown, [(metres, amount, seconds)])

    def test_reference_leader_gap(self):
        # One runner on either side of the 20 m threshold per race. Both
        # constant-value alternatives change the order in both site replays.
        race = next(j["expectedBody"]["input"] for j in jobs(1000, True) if j["id"] == "gap-3")
        cases = [
            (100571, 291400070, "961274385", 95.654, [(4, 902, 0.37, 12.0), (7, 995, 0.27, 12.0)]),
            (900571, 291400031, "549867123", 95.844, [(5, 1076, 0.15, 7.2), (8, 1213, 0.05, 7.2)]),
        ]
        for skill, seed, places, elapsed, expected in cases:
            with self.subTest(skill=skill, seed=seed):
                result = self.assert_replay(race, seed, places, elapsed)
                shown = [(e["horseIndex"]+1, round(e["distance"]), round(e["value"], 2), round(e["duration"], 1))
                         for e in result["skillEffectEvents"] if e["skillId"] == skill and e["type"] == 27]
                self.assertCountEqual(shown, expected)

    def test_favourites(self):
        def setup(horses):
            for i, h in enumerate(horses):
                h.update(speed=800+i*45, stamina=550+i*55, power=650+i*65,
                         guts=450+i*80, wisdom=650+i*60)
        self.assertCountEqual(self.ids(self.run_race([200302, 200292], setup=setup)), [200292, 200302])

        def override(horses):
            setup(horses)
            horses[0]["popularity"] = 3
            horses[2].update(popularity=1, strategy="Nige")
        self.assertEqual(self.ids(self.run_race([200302, 200292], setup=override)), [])
        result = self.run_race([200302, 200292], setup=override, includePopularity=True)
        rows = result["results"]
        self.assertEqual(sorted(r["popularity"] for r in rows), list(range(1, len(rows)+1)))
        self.assertEqual([r["popularity"] for r in rows[:3:2]], [3, 1])
        self.assertEqual([i for i, r in enumerate(rows) if not r["popularityEstimated"]], [0, 2])
        result = self.run_race([], includePopularity=True)
        self.assertEqual([r["popularity"] for r in result["results"]], list(range(1, len(rows)+1)))
        self.assertNotIn("popularity", self.run_race([])["results"][0])

    def test_post_bonus_uses_gate_for_paddock_and_bracket_for_race(self):
        def at_gate(gate):
            def setup(horses):
                horses.extend(copy.deepcopy(horses))
                for i, horse in enumerate(horses):
                    horse.update(gateIndex=i, skills=[200262] if i == gate-1 else [])
                horses.reverse()
            return self.run_race([], setup=setup, includePopularity=True)

        inside = at_gate(5)
        self.assertEqual(inside["results"][-5]["popularity"], 5)
        self.assertEqual(inside["results"][-5]["estimatedMarkRanks"], [5, 5, 5])
        middle = at_gate(6)
        self.assertEqual(middle["results"][-6]["estimatedMarkRanks"], [1, 6, 6])
        self.assertFalse(any(e["skillId"] == 200262 for e in middle["skillDetailEvents"]))
        outside = at_gate(11)
        self.assertTrue(any(e["skillId"] == 200262 for e in outside["skillDetailEvents"]))
        self.assertEqual(outside["results"][-11]["estimatedMarkRanks"], [1, 11, 11])

    def test_unknown_paddock_going_still_applies_on_race_day(self):
        def entrant(horses):
            horses[-1]["skills"] = [200152, 200162, 202343]

        for ground, active, known in (("good", 200152, [9, 9, 1]),
                                      ("soft", 200162, [1, 9, 1])):
            with self.subTest(ground=ground):
                args = dict(courseId=10504, groundCondition=ground, setup=entrant, includePopularity=True)
                normal = self.run_race([], **args)
                drawn = self.run_race([], **args, paddockGroundKnown=False)
                self.assertEqual(normal, self.run_race([], **args, paddockGroundKnown=True))
                self.assertEqual(normal["results"][-1]["estimatedMarkRanks"], known)
                self.assertEqual(drawn["results"][-1]["estimatedMarkRanks"], [9, 9, 9])
                self.assertEqual([e["skillId"] for e in drawn["skillDetailEvents"]
                                  if e["horseIndex"] == 8], [active])
                self.assertEqual(normal["skillDetailEvents"], drawn["skillDetailEvents"])
                for race in (normal, drawn):
                    for row in race["results"]:
                        row.pop("popularity")
                        row.pop("estimatedMarkRanks")
                self.assertEqual(normal, drawn)

    def test_paddock_mark_excludes_wrong_grade(self):
        g2 = self.run_race([200311], grade="g2", includePopularity=True)
        g1 = self.run_race([200311], grade="g1", includePopularity=True)
        self.assertEqual(g2["results"][0]["estimatedMarkRanks"], [1, 1, 1])
        self.assertEqual(g1["results"][0]["estimatedMarkRanks"], [9, 1, 1])

    def test_dirt_grade_controls_activation_but_not_the_paddock_bonus(self):
        for flag in (False, True):
            race = self.run_race([], isDirtGrade=flag, includePopularity=True,
                                 setup=lambda h: h[-1].update(skills=[202252]))
            self.assertEqual(race["results"][-1]["estimatedMarkRanks"], [1, 9, 9])
            self.assertEqual(any(e["skillId"] == 202252 for e in race["skillDetailEvents"]), flag)

    def test_power_threshold_affects_dirt_skill_activation_only(self):
        for skill, low, high in [(202331, 60, 80), (202332, 20, 40), (109801211, 80, 100)]:
            for course, power, mood, expected in [
                (10504, 1200, 0, []), (10611, 999, 0, []), (10611, 1000, 0, [low]),
                (10611, 1199, 0, [low]), (10611, 1200, 0, [high]),
                (10611, 999, 2, [low]), (10611, 1200, -2, [low]),
            ]:
                with self.subTest(skill=skill, course=course, power=power, mood=mood):
                    def setup(horses):
                        for horse in horses:
                            horse["mood"] = mood
                        horses[-1].update(power=power, skills=[skill])
                    result = self.run_race([], setup=setup, courseId=course,
                                           includePopularity=True, includeSkillEffects=True)
                    mark = result["results"][-1]["estimatedMarkRanks"][0]
                    self.assertEqual(mark, 1 if course == 10611 else 9)
                    values = [e["value"] for e in result["skillEffectEvents"] if e["skillId"] == skill]
                    self.assertEqual(values, expected)

    def test_scaled_values(self):
        for extra, expected in [([], 0.4), ([100011], 0.404), ([200042], 0.404),
                                ([200032, 200032], 0.404), ([100101111, 210281], 0.408),
                                (INACTIVE[:18], 0.472), (INACTIVE[:19], 0.476),
                                (INACTIVE[:20], 0.48), (INACTIVE, 0.48)]:
            with self.subTest(other=extra):
                result = self.run_race([210271] + extra, includeSkillEffects=True)
                effects = [e for e in result["skillEffectEvents"] if e["skillId"] == 210271]
                self.assertEqual(len(effects), 1)
                self.assertEqual(effects[0]["type"], 31)
                self.assertAlmostEqual(effects[0]["value"], expected, places=6)
                self.assertGreaterEqual(effects[0]["distance"], 0)
                self.assertLessEqual(effects[0]["distance"], 2000/12)
        self.assertNotIn("skillEffectEvents", self.run_race([210271]))

    def test_rank_cutoff_and_style(self):
        def rank(roster):
            for i, h in enumerate(roster):
                h["popularity"] = i+1
            roster[0].update(popularity=4, strategy="Oonige")
            roster[3].update(popularity=1, strategy="Nige")
        self.assertCountEqual(self.ids(self.run_race([200302, 200292], setup=rank)), [200302, 200292])

        def third(roster):
            rank(roster)
            roster[0]["popularity"] = 3
            roster[2]["popularity"] = 4
        self.assertEqual(self.ids(self.run_race([200302, 200292], setup=third)), [200292])

        def uncertain(roster):
            rank(roster)
            roster[2]["popularity"] = 1
        self.assertEqual(self.ids(self.run_race([200302, 200292], setup=uncertain)), [200302])

    def test_gate_order_and_diagnostics(self):
        def swap(horses):
            horses[0]["gateIndex"], horses[5]["gateIndex"] = 5, 0
        tied = self.run_race([], setup=swap, includePopularity=True)
        self.assertEqual([r["popularity"] for r in tied["results"]], [6, 2, 3, 4, 5, 1, 7, 8, 9])
        def favorite(horses):
            swap(horses)
            horses[0].update(popularity=1)
        race = self.run_race([200321], setup=favorite,
                             includePopularity=True, includeSkillEffects=True)
        self.assertEqual(race["results"][0]["popularity"], 1)
        self.assertFalse(race["results"][0]["popularityEstimated"])
        self.assertEqual([(e["horseIndex"], e["value"]) for e in race["skillEffectEvents"]], [(0, -40)])

    def test_connect_requires_another_holder_on_eligible_course(self):
        def recipient(horses):
            horses[1]["skills"] = [201631]
        for source, course, active in ((201632, 10504, True), (201632, 10611, False),
                                       (110502211, 10504, True), (110502211, 10502, False)):
            with self.subTest(source=source, course=course):
                result = self.run_race([source], setup=recipient, courseId=course)
                self.assertCountEqual([(e["horseIndex"], e["skillId"]) for e in result["skillDetailEvents"]],
                                      [(0, source), (1, 201631)] if active else [])
        self.assertEqual(self.ids(self.run_race([201631, 201632])), [])
        self.assertEqual(self.ids(self.run_race([201631], setup=lambda h: h[1].update(skills=[201632]))),
                         [201631])

    def test_evolution(self):
        self.assertEqual(self.ids(self.run_race([100101111])), [100101111])
        self.assertEqual(self.ids(self.run_race([105901211], courseId=10807)), [105901211])
        self.assertEqual(self.ids(self.run_race([105901211], courseId=10504)), [])
        a = self.run_race([102602211])
        # Retain the same activation lottery and neutralise just the gate effect.
        control = copy.deepcopy(self.table["102602211"])
        control["alternatives"][0]["effects"][0]["modifier"] = 10000
        b = self.run_race([102602211], table={"102602211": control})
        self.assertEqual(self.ids(a), [102602211])
        self.assertAlmostEqual(a["results"][0]["startDelayTime"],
                               0.4 * b["results"][0]["startDelayTime"], places=6)

    def test_catalogue(self):
        ids = [int(k) for k, d in self.table.items() if d["rarity"] == 6]
        self.assertGreaterEqual(len(ids), 238)
        for skill in ids:
            with self.subTest(skill=skill):
                self.run_race([skill])

    def test_planned_fields(self):
        if not SWEEP:
            self.skipTest("Use --sweep for the local field comparisons")
        # These are local probes. Only saved reports yield actual uma.moe seeds.
        expected = {int(k) for k, v in self.table.items() if "popularity" in v and v["rarity"] == 6}
        amounts = dict(zip(GODDESSES, (0.35, 0.15, 0.4, 0.2, 0.35, 0.15), strict=True))
        observed = set()
        report = {}
        for index, job in enumerate(jobs(1000, True)):
            # Keep the same input digest across panels. Only the local seeds change.
            first = resample_seed(index) if RESAMPLE else job["baseSeed"]
            samples = RESAMPLE or job["runs"]
            race = job["expectedBody"]["input"]
            horses = race["runners"]
            counts = Counter()
            tested = set()
            winners = Counter()
            runners = [{str(s["skill_id"]): dict(runs=0, procs=0, sumM=0.0, values={})
                        for s in h["skills"]} for h in horses]
            gates = [h["frame_order"] for h in horses]
            moods = [h["motivation"] for h in horses]
            # Keep one worker and its prepared roster for the whole field.
            # Limit each seed array so very large resamples stay bounded.
            batches = (request(race, gates, moods, list(range(start, min(start + 250, first + samples))), THREADS)
                       for start in range(first, first + samples, 250))
            for seed, row in zip(range(first, first + samples), simulate(ENGINE, batches), strict=True):
                self.assertEqual(row["seed"], seed)
                ranks = [h["popularity"] for h in row["results"]]
                self.assertEqual(sorted(ranks), gates)
                favorite = horses[ranks.index(1)]["running_style"]
                counts["races"] += 1
                winners.update(i for i, h in enumerate(row["results"]) if h["finishOrder"] == 0)
                seen = set()
                for event in row["skillDetailEvents"]:
                    sid = event["skillId"]
                    i = event["horseIndex"]
                    observed.add(sid)
                    counts[str(sid)] += 1
                    if (i, sid) not in seen:
                        runners[i][str(sid)]["runs"] += 1
                        seen.add((i, sid))
                    if sid in (200301, 200302):
                        self.assertGreaterEqual(ranks[i], 4)
                    if sid == 200321:
                        self.assertEqual(ranks[i], 1)
                    if sid in (200291, 200292):
                        self.assertEqual(horses[i]["running_style"], favorite)
                    if sid in (104901211, 202441):
                        self.assertEqual(event["detailIndex"], int(ranks[i] >= 4))
                for effect in row["skillEffectEvents"]:
                    sid, i = effect["skillId"], effect["horseIndex"]
                    summary = runners[i][str(sid)]
                    if effect["abilityIndex"] == 0:
                        summary["procs"] += 1
                        summary["sumM"] += effect["distance"]
                        if RESAMPLE:
                            summary["sumM2"] = summary.get("sumM2", 0.) + effect["distance"]**2
                    if sid in amounts:
                        summary["values"].setdefault(str(effect["type"]), Counter())[effect["value"]] += 1
                        n = len(horses[i]["skills"]) - 1
                        self.assertAlmostEqual(effect["value"], amounts[sid] * (1 + min(n, 20)/100), places=6)
                        tested.add(i)
            if job["id"].startswith("count-"):
                self.assertEqual(tested, set(range(9)), job["id"])
            if job["id"] in ("long-shot", "favourite"):
                for sid in horses[0]["skills"]:
                    key = sid["skill_id"]
                    per_race = {200301: 6, 200302: 6, 200291: 3, 200292: 3, 200321: 1}[key]
                    self.assertEqual(counts[str(key)], per_race * samples)
            self.assertEqual(sum(winners.values()), samples)
            report[job["id"]] = dict(ranks=ranks, counts=counts, wins=winners, skills=runners,
                                     inputSha256=hashlib.sha256(encode(race)).hexdigest(),
                                     firstSeed=first, runs=samples)
            if RESAMPLE:
                print(f"{index+1} fields completed, {samples} races per field", file=sys.stderr, flush=True)
        self.assertEqual(expected - observed, set())
        if REPORT:
            REPORT.parent.mkdir(parents=True, exist_ok=True)
            REPORT.write_text(json.dumps(dict(fields=report, globalEvolutions=len(expected)), indent=2) + "\n",
                              encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", required=True, type=Path)
    parser.add_argument("--sweep", action="store_true", help="Run every planned field on local seeds")
    parser.add_argument("--threads", type=int, default=6, help="Seed workers for the sweep, 0 uses available CPUs")
    parser.add_argument("--resample", type=int, metavar="N", help="Use N fresh local seeds per field")
    parser.add_argument("--report", type=Path, help="Save the local sweep counts")
    args, rest = parser.parse_known_args()
    ENGINE = args.engine.resolve()
    if not 0 <= args.threads <= 256:
        parser.error("--threads must be between 0 and 256")
    THREADS = args.threads
    if args.resample is not None and not (args.sweep and 1000 <= args.resample <= 1_000_000):
        parser.error("--resample requires --sweep and 1000 to 1000000 local samples per field")
    SWEEP, REPORT, RESAMPLE = args.sweep, args.report, args.resample
    unittest.main(argv=[__file__, *rest])
