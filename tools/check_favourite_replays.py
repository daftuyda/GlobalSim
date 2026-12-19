"""Replay private captures twice, with recorded popularity ranks supplied and withheld."""
import argparse
import base64
import copy
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from career_seeds import recover_seed
from compare_umamoe import SETTINGS, require, simulate
from umamoe_batches import GODDESSES, ROOT


def evolution_ids():
    table = json.loads((ROOT / "data/skill_data.json").read_bytes())
    return {int(sid) for sid, skill in table.items() if skill["rarity"] == 6 and "popularity" in skill}


GROUPS = {
    "Grand Masters": set(GODDESSES),
    "Global evolution": evolution_ids(),
    "Long Shot": {200301, 200302},
    "Target in Sight": {200291, 200292},
    "Paddock Fright": {200321},
    "Rank-dependent unique": {100471, 900471, 100491, 900491},
    "Rank-dependent lottery": {104901211, 202441},
    "Outer Post": {200261, 200262, 200263},
    "Dirt Grade": {202251, 202252, 202253},
}


def requests_for(race):
    hidden = copy.deepcopy(race)
    for horse in hidden["horses"]:
        horse.pop("popularity")
    return race, hidden


def rank_metrics(horses, results):
    def ranks(rows):
        order = [h["popularity"] for h in rows]
        require(sorted(order) == list(range(1, len(horses)+1)), "Invalid rank order")
        return order

    def style(index):
        value = horses[index]["strategy"]
        return "Nige" if value == "Oonige" else value

    recorded, estimated = ranks(horses), ranks(results)
    first, prediction = recorded.index(1), estimated.index(1)
    eligibility = sum((a >= 4) == (b >= 4) for a, b in zip(recorded, estimated, strict=True))
    return Counter(favoriteCorrect=int(first == prediction),
                   favoriteStyleCorrect=int(style(first) == style(prediction)),
                   longShotCorrect=eligibility, topThreeSetCorrect=int(eligibility == len(horses)))


def compare_replay(race, capture, local):
    """Compare every activation as a multiset, retaining repeats and inactive holders."""
    require(local["seed"] == race["seed"], "Unexpected worker seed")
    require(len(local["results"]) == len(race["horses"]) == len(capture["finish"]), "Missing runner")
    expected = Counter(capture["events"])
    events = Counter((e["horseIndex"], e["skillId"], e["detailIndex"], e["t"])
                     for e in local["skillDetailEvents"])
    totals = Counter(races=1, runners=len(race["horses"]), gameEvents=expected.total(),
                     localEvents=events.total(), matchedEvents=(expected & events).total(),
                     skillEventsExact=int(events == expected))
    skills, issues = defaultdict(Counter), []
    if "marks" in capture:
        totals["markCount"] = 3 * len(race["horses"])
        totals["marksCorrect"] = sum(
            a == b for actual, row in zip(capture["marks"], local["results"], strict=True)
            for a, b in zip(actual, row["estimatedMarkRanks"], strict=True))
    if "starts" in capture:
        totals["starts"] = sum(row["startDelayTime"] == delay for row, delay in
                               zip(local["results"], capture["starts"], strict=True))
        totals["allStarts"] = int(totals["starts"] == totals["runners"])
    for i, (horse, (time, place), row) in enumerate(zip(
            race["horses"], capture["finish"], local["results"], strict=True)):
        totals["places"] += row["finishOrder"] == place
        totals["times"] += row["finishTimeRaw"] == time
        totals["ranks"] += row["popularity"] == horse["popularity"]
        learned = {int(s["skillId"]) for s in horse["skills"]}
        mismatched = set()
        for label, ids in GROUPS.items():
            for sid in learned.intersection(ids):
                theirs = Counter({k: v for k, v in expected.items() if k[:2] == (i, sid)})
                ours = Counter({k: v for k, v in events.items() if k[:2] == (i, sid)})
                skills[label].update(holders=1, gameActive=int(bool(theirs)), localActive=int(bool(ours)),
                                     matchingHolders=int(theirs == ours),
                                     missed=int(bool(theirs) and not ours),
                                     extra=int(bool(ours) and not theirs))
                if theirs != ours and sid not in mismatched:
                    mismatched.add(sid)
                    issues.append(dict(runner=i+1, skillId=sid, recordedRank=horse["popularity"],
                                       usedRank=row["popularity"], gameCount=theirs.total(),
                                       localCount=ours.total()))
    totals["allTimes"] = int(totals["times"] == totals["runners"])
    totals["allPlaces"] = int(totals["places"] == totals["runners"])
    totals["finishAndSkills"] = int(events == expected and totals["allTimes"] and totals["allPlaces"])
    totals["allChecked"] = int(totals["finishAndSkills"] and totals.get("allStarts", 1))
    return totals, skills, issues


def checked_marks(marks, runners):
    """Validate a rank permutation for each paddock mark in runner order."""
    require(isinstance(marks, list) and len(marks) == runners
            and all(isinstance(row, list) and len(row) == 3
                    and all(type(rank) is int for rank in row) for row in marks)
            and all(sorted(axis) == list(range(1, runners+1)) for axis in zip(*marks)), "Invalid paddock marks")
    return marks


def read_capture(raw, adapter, *, unverified=False, career_archive=False):
    # Use the same decoder as the local collection project. Keep private
    # trainer data, paths, names and replay data out of the aggregate report.
    game = json.loads(raw)
    require(not (unverified and career_archive), "Capture sources must be checked separately")
    if career_archive:
        require(game.get("raceType") == "Single" and not game.get("horseACT_version")
                and not game.get("sourceMode") and game.get("gameBuild") and game.get("resourceVersion")
                and re.fullmatch(r"[0-9a-fA-F]{64}", game.get("masterSha256") or ""),
                "Expected a Career archive capture with build, resource version and master checksum")
    elif unverified:
        require(game.get("horseACT_version") and not game.get("sourceMode"),
                "Expected a separate, unverified HorseACT export")
    else:
        require(game.get("sourceMode") == "observed_practice" and game.get("gameBuild"),
                "Expected a labelled practice capture with a game build")
    spec, rows, _, warnings = adapter.build_input(game, {"skills": {}, "source": {"skills_sha256": ""}})
    require(not warnings, f"Capture has {len(warnings)} unresolved input warnings")
    require(not career_archive or spec.get("singleMode"), "Expected Career race settings")
    spec.pop("skillData")
    spec.pop("dataSignature")
    spec.update(SETTINGS, includePopularity=True, omitFrames=True)
    n = len(spec["horses"])
    require(sorted(h["popularity"] for h in spec["horses"]) == list(range(1, n+1)), "Invalid ranks")
    decoded, events = adapter.read_replay(game["simDataBase64"])
    finish = [(r.finish_time_raw, r.finish_order) for r in decoded["results"]]
    for (time, place), source in zip(finish, rows, strict=True):
        require(abs(time-source["finishTimeRaw"]) < 0.0001 and place == source["finishOrder"],
                "Replay and input roster disagree")
    procs = [(e["params"][0], e["params"][1], e["params"][3], e["t"]) for e in events if e["kind"] == 3]
    digest = hashlib.sha256(base64.b64decode(game["simDataBase64"], validate=True)).hexdigest()
    starts = [r.start_delay_time for r in decoded["results"]]
    case = dict(finish=finish, events=procs, starts=starts, digest=digest,
                build=game.get("gameBuild") or "unknown", raceType=game.get("raceType", "Practice"))
    marks = [r.get("responseHorseData", {}).get("popularity_mark_rank_array") for r in rows]
    if any(marks):
        case["marks"] = checked_marks(marks, n)
    return spec, case


def _modes():
    return {key: dict(totals=Counter(), skills=defaultdict(Counter), byType=defaultdict(Counter), examples=[])
            for key in ("supplied", "estimated")}


def _score(engine, batch, modes):
    inputs = [req for spec, _, _ in batch for req in requests_for(spec)]
    pairs = ((spec, case, anchors, mode) for spec, case, anchors in batch for mode in modes)
    missing_starts = []
    for (spec, case, anchors, mode), answer in zip(pairs, simulate(engine, inputs), strict=True):
        totals, skills, issues = compare_replay(spec, case, answer)
        totals.update(rank_metrics(spec["horses"], answer["results"]))
        if mode == "supplied":
            require(totals["ranks"] == totals["runners"], "Recorded rank replaced")
            if not totals["starts"] and case["raceType"] == "Single" and spec.get("singleMode"):
                missing_starts.append((spec, case))
        if anchors:
            totals["heldOutRunners"] = totals["runners"] - len(anchors)
            totals["heldOutStarts"] = sum(
                delay == row["startDelayTime"]
                for horse, delay, row in zip(spec["horses"], case["starts"], answer["results"], strict=True)
                if horse["gateIndex"] not in anchors)
        result = modes[mode]
        result["totals"].update(totals)
        result["byType"][case["raceType"]].update(totals)
        for name, counts in skills.items():
            result["skills"][name].update(counts)
        if not totals["allChecked"] and len(result["examples"]) < 25:
            result["examples"].append(dict(course=spec["courseId"], runners=totals["runners"],
                                           wrongStarts=totals["runners"]-totals["starts"],
                                           wrongTimes=totals["runners"]-totals["times"],
                                           wrongPlaces=totals["runners"]-totals["places"],
                                           skillDifferences=issues))
    return missing_starts


def audit(engine, records, adapter, *, unverified=False, career_archive=False,
          recover_career_seeds=False, recovered_inputs=None, check_paddock_ground=False):
    require(unverified or career_archive or not recover_career_seeds, "Seed recovery needs a Career source")
    require(recovered_inputs is None or recover_career_seeds, "Recovered inputs require seed recovery")
    seen, builds = set(), Counter()
    modes = _modes()
    unknown_ground = _modes() if check_paddock_ground else None
    recovered = []
    attempted = 0
    for offset in range(0, len(records), 80):
        batch = []
        for item in records[offset:offset+80]:
            raw = Path(item["path"]).read_bytes()
            require(hashlib.sha256(raw).hexdigest() == item["sha256"], "Reference checksum changed")
            spec, case = read_capture(raw, adapter, unverified=unverified, career_archive=career_archive)
            if career_archive or "paddockMarks" in item or "replaySha256" in item:
                require(case["digest"] == item.get("replaySha256"), "Replay checksum mismatch")
            if "paddockMarks" in item:
                # Older reference writers omitted these labels. Keep them out
                # of the worker input, even on runs with supplied popularity.
                marks = checked_marks(item["paddockMarks"], len(spec["horses"]))
                require(case.get("marks", marks) == marks, "Manifest and replay disagree on paddock marks")
                case = dict(case, marks=marks)
            require(case["digest"] not in seen, "Duplicate game replay")
            seen.add(case["digest"])
            builds[case["build"]] += 1
            batch.append((spec, case, ()))
        missing = _score(engine, batch, modes)
        if unknown_ground is not None:
            # Practice exports can lack the original choice of fixed or random
            # going. Check the whole set under both assumptions, never choosing
            # a setting from observed ranks or individual replay outcomes.
            practice = [(dict(spec, paddockGroundKnown=False), case, ())
                        for spec, case, _ in batch if case["raceType"] == "Practice"]
            if practice:
                _score(engine, practice, unknown_ground)
        if recover_career_seeds:
            for spec, case in missing:
                attempted += 1
                alternate = recover_seed(spec, case["starts"])
                if alternate:
                    recovered.append((dict(spec, seed=alternate.seed), case, alternate.anchor_gates))

    source = "unverified_horseact" if unverified else "observed_practice"
    report = dict(source="career_archive" if career_archive else source,
                  replays=len(seen), gameBuilds=builds, modes=modes,
                  engineSha256=hashlib.sha256(engine.read_bytes()).hexdigest())
    if unknown_ground is not None:
        require(unknown_ground["estimated"]["totals"]["races"], "No Practice races to check")
        report["unknownPracticeGround"] = unknown_ground
    if recover_career_seeds:
        # Keep every original mismatch in modes. These replays used four
        # recorded delays, so they cannot validate the seed supplied by the file.
        secondary = _modes()
        for offset in range(0, len(recovered), 80):
            _score(engine, recovered[offset:offset+80], secondary)
        report["careerSeedRecovery"] = dict(attempted=attempted, identified=len(recovered),
                                             unresolved=attempted-len(recovered), modes=secondary)
        if recovered_inputs is not None:
            recovered_inputs.parent.mkdir(parents=True, exist_ok=True)
            with recovered_inputs.open("x", encoding="utf-8") as target:
                for spec, _, _ in recovered:
                    target.write(json.dumps(spec, separators=(",", ":")) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="Private JSONL with path, sha256 and optional replaySha256 and paddockMarks")
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--unverified-horseact", action="store_true",
                        help="Check a separate manifest of unlabelled HorseACT exports")
    source.add_argument("--career-archive", action="store_true",
                        help="Check a separate manifest of Career captures with build and replaySha256")
    parser.add_argument("--race-threads", type=int, help="Parallel independent races, 0 uses available CPUs")
    parser.add_argument("--recover-career-seeds", action="store_true",
                        help="Separately check alternative seeds inferred from four career start delays")
    parser.add_argument("--check-paddock-ground", action="store_true",
                        help="Also test all Practice races with the going unknown at the paddock")
    parser.add_argument("--recovered-inputs", type=Path,
                        help="Save recovered worker requests to a new private JSONL file")
    parser.add_argument("--adapter", type=Path, default=ROOT.parent / "UmamusumePS/tools",
                        help="Local directory containing compare_horseact.py")
    args = parser.parse_args()
    if args.race_threads is not None:
        require(0 <= args.race_threads <= 256, "--race-threads must be between 0 and 256")
        os.environ["GLOBALSIM_RACE_THREADS"] = str(args.race_threads)
    if args.recovered_inputs is not None:
        require(args.recovered_inputs.resolve() != args.report.resolve(), "Use separate input and report files")
    records = [json.loads(line) for line in args.manifest.read_bytes().splitlines() if line.strip()]
    require(records, "Empty manifest")
    protected = {args.manifest.resolve(), args.engine.resolve()}
    protected.update(Path(item["path"]).resolve() for item in records)
    require(args.report.resolve() not in protected, "Report would overwrite an input")
    require((args.adapter / "compare_horseact.py").is_file(), "Cannot find the local practice decoder")
    sys.path.insert(0, str(args.adapter.resolve()))
    import compare_horseact

    result = audit(args.engine.resolve(), records, compare_horseact, unverified=args.unverified_horseact,
                   career_archive=args.career_archive, check_paddock_ground=args.check_paddock_ground,
                   recover_career_seeds=args.recover_career_seeds, recovered_inputs=args.recovered_inputs)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    for name, group in result["modes"].items():
        print(name, group["totals"]["allChecked"], "of", result["replays"], "races matched")
    if ground := result.get("unknownPracticeGround"):
        totals = ground["estimated"]["totals"]
        print("Unknown going at paddock", totals["ranks"], "of", totals["runners"], "Practice ranks matched")
    if extra := result.get("careerSeedRecovery"):
        for name, group in extra["modes"].items():
            print("Recovered", name, group["totals"]["allChecked"], "of", extra["attempted"], "races matched")
