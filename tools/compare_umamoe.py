"""Replay saved uma.moe report-v2 exports in GlobalSim. No account or network."""
import argparse
import gzip
import hashlib
import json
import math
import os
import subprocess
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import chain
from pathlib import Path

from umamoe_batches import ROOT, SITE, STYLES, encode

SETTINGS = json.loads((ROOT / "examples/v78-settings.json").read_bytes())
SETTINGS.pop("dataSignature", None)
COURSES = json.loads((ROOT / "data/course_data.json").read_bytes())
SKILLS = json.loads((ROOT / "data/skill_data.json").read_bytes())
MATCH_KEYS = ("orderExact", "finishExact", "activationsExact", "effectsExact", "durationsExact",
              "targetsExact", "rawActivationsExact")
GRADES = "GFEDCBAS"  # ascending, input grades are 1-based


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def sample_count(result):
    runs = result["runs"]
    require(type(runs) is int and 1 <= runs <= 10_000, "Bad sample count")
    return runs


def validate(result, n):
    report = result["report"]
    runs = sample_count(result)
    require(result["schema_version"] == 5 and report["version"] == 2
            and report["clock"] == "simulation_elapsed", "Unsupported report schema or clock")
    for name in ("seeds", "gates", "moods", "finish_order", "skill_procs"):
        require(len(result[name]) == runs, f"Bad {name} count")
    times = report["telemetry"]["finish_seconds"]
    require(len(times) == runs*n and all(math.isfinite(t) and t > 0 for t in times), "Bad finish times")
    for i, seed in enumerate(result["seeds"]):
        require(type(seed) is int and -(2**31) <= seed < 2**31, "Invalid returned seed")
        require(sorted(result["gates"][i]) == list(range(1, n+1)), "Invalid gate order")
        require(sorted(result["finish_order"][i]) == list(range(n)), "Invalid finish order")
        moods = result["moods"][i]
        require(len(moods) == n and all(m in range(1, 6) for m in moods), "Invalid moods")
        procs = result["skill_procs"][i]
        for row in procs["activations"]:
            require(len(row) == 10 and row[0] in range(n) and row[8] >= 0 and row[9] >= 0
                    and row[8]+row[9] <= len(procs["effects"]), "Invalid activation or effect slice")


def read_export(path):
    if path.suffix != ".gz":
        return json.loads(path.read_bytes())
    try:
        with gzip.open(path, "rb") as stream:
            return json.load(stream)
    except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
        raise ValueError(f"Invalid or incomplete compressed export: {path.name}") from exc


def write_compact(path, race, result, *, inferred_moods=False):
    """Retain replay inputs and event-level comparison data, omit display telemetry."""
    require(path.name.endswith(".json.gz"), "Expected a .json.gz destination")
    validate(result, len(race["runners"]))
    keys = ("schema_version", "engine_build", "runs", "seeds", "gates", "finish_order", "skill_procs")
    compact = {key: result[key] for key in keys}
    if not inferred_moods:
        compact["moods"] = result["moods"]
    report = result["report"]
    compact["report"] = dict(version=report["version"], clock=report["clock"],
                             telemetry=dict(finish_seconds=report["telemetry"]["finish_seconds"]))
    panel = dict(input=race, result=compact)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with path.open("xb") as file:
            file.write(gzip.compress(encode(panel), compresslevel=6, mtime=0))
    require(read_export(path) == panel, f"Different or incomplete comparison archive: {path.name}")


def request(race, gates, moods, seeds, threads):
    setup = race["setup"]
    require(setup["race_type"] == 0 and setup["race_instance_id"] == 0,
            "Only ordinary simulator fields are supported")
    course = COURSES[str(race["course_id"])]
    horses = []
    for i, h in enumerate(race["runners"]):
        require(h["source_input_index"] == i and not h["has_viewer_id"], "Unexpected runner source")
        style = h["running_style"]
        apt = h["aptitudes"]

        def grade(key, idx):
            value = apt[key][idx-1]
            require(value in range(1, 9), "Bad aptitude")
            return GRADES[value-1]

        skills = [dict(skillId=str(s["skill_id"]), level=s["level"], isUnique=100000 <= s["skill_id"] < 200000)
                  for s in h["skills"]]
        horses.append(dict(h["stats"], strategy=STYLES[style], gateIndex=gates[i]-1, mood=moods[i]-3,
                           distanceAptitude=grade("distance", course["distanceType"]),
                           surfaceAptitude=grade("ground", course["surface"]),
                           strategyAptitude=grade("running_style", 1 if style == "Oonige" else list(STYLES).index(style)+1),
                           teamId=h["team_id"], teamRank=h["single_mode_team_rank"], fans=h["fan_count"],
                           careerWins=h["single_mode_win_count"], skills=skills))
    return dict(SETTINGS, courseId=race["course_id"], seed=seeds[0], seeds=seeds, threads=threads,
                groundCondition={1: "good", 2: "yielding", 3: "soft", 4: "heavy"}[setup["ground_condition"]],
                weather={1: "sunny", 2: "cloudy", 3: "rainy", 4: "snowy"}[setup["weather"]],
                season={1: "spring", 2: "summer", 3: "autumn", 4: "winter", 5: "sakura"}[setup["season"]],
                time={1: "morning", 2: "midday", 3: "evening", 4: "night"}[setup["start_time_type"]],
                grade="g1", isDirtGrade=False, horses=horses, omitFrames=True,
                includePopularity=True, includeSkillEffects=True)


def compare_one(remote, i, local, by_skill=None):
    seed = remote["seeds"][i]
    require(local["seed"] == seed, "Worker response does not match requested seed")
    rows = local["results"]
    n = len(remote["finish_order"][i])
    require(len(rows) == n and sorted(h["finishOrder"] for h in rows) == list(range(n)),
            "Invalid local result")
    order = sorted(range(n), key=lambda j: rows[j]["finishOrder"])
    # Report curves are source-major. The separate finish_times array has a
    # different clock and must not be used to assess simulation elapsed time.
    panel = remote["report"]["telemetry"]["finish_seconds"]
    diff = [abs(panel[j*remote["runs"]+i] - h["finishTimeRaw"]) for j, h in enumerate(rows)]
    procs = remote["skill_procs"][i]
    expected, values, durations, empty = Counter(), Counter(), Counter(), Counter()
    recipients = Counter()
    for h, sid, detail, _, t, _, duration, _, start, count in procs["activations"]:
        # Some gate skills also have a second startup row without any
        # abilities. Preserve the raw mismatch separately from actual procs.
        if not count:
            empty[h, sid, detail, t] += 1
            continue
        expected[h, sid, detail, t] += 1
        for slot, kind, mask, magnitude in procs["effects"][start:start+count]:
            values[h, sid, detail, t, slot, kind, magnitude] += 1
            durations[h, sid, detail, t, slot, duration] += 1
            recipients[h, sid, detail, t, slot, mask] += 1
    observed = Counter((e["horseIndex"], e["skillId"], e["detailIndex"], e["t"])
                       for e in local["skillDetailEvents"])
    actual, times, targets = Counter(), Counter(), Counter()
    for e in local["skillEffectEvents"]:
        key = e["horseIndex"], e["skillId"], e["detailIndex"], e["t"], e["abilityIndex"]
        actual[key + (e["type"], e["value"])] += 1
        times[key + (e["duration"],)] += 1
    for event in local["skillTargetEvents"]:
        h, sid, detail = event["horseIndex"], event["skillId"], event["detailIndex"]
        for slot, selected in enumerate(event["abilityTargets"]):
            # During gate initialization the field has not been built yet.
            # The only unambiguous implicit selection is the caster itself.
            if selected is None and SKILLS[str(sid)]["alternatives"][detail]["effects"][slot]["target"] == 1:
                selected = [h]
            mask = None if selected is None else sum(1 << j for j in set(selected))
            targets[h, sid, detail, event["t"], slot, mask] += 1
    if by_skill is not None:
        for key, events in (("reference", expected), ("local", observed), ("matched", observed & expected),
                            ("referenceEffects", values), ("localEffects", actual), ("matchedEffects", values & actual),
                            ("matchedTargets", targets & recipients), ("emptyRows", empty)):
            for event, count in events.items():
                by_skill[event[1]][key] += count
    delta = dict(seed=seed, orderExact=order == remote["finish_order"][i], finishExact=not any(diff),
                 maxFinishDelta=max(diff), runnerTimesExact=diff.count(0), activationsExact=observed == expected,
                 effectsExact=actual == values, durationsExact=times == durations,
                 targetsExact=targets == recipients,
                 rawActivationsExact=observed == expected + empty, emptyRows=empty.total(),
                 observedActivations=observed.total(), referenceActivations=expected.total(),
                 matchedActivations=(observed & expected).total(), referenceEffects=values.total(),
                 matchedEffects=(values & actual).total(), observedEffects=actual.total())
    if empty:
        delta["referenceWithoutEffects"] = list(empty.elements())[:4]
    for key, a, b in (("activation", expected, observed), ("effect", values, actual),
                      ("duration", durations, times), ("target", recipients, targets)):
        if a != b:
            delta[key+"ReferenceOnly"] = list((a-b).elements())[:4]
            delta[key+"LocalOnly"] = list((b-a).elements())[:4]
    return delta


def simulate(engine, inputs, *, race_threads=None):
    """Use one worker and drain replies while supplying the rest of the panel."""
    env = dict(os.environ, GLOBALSIM_OUTPUT="json")
    if race_threads is not None:
        env["GLOBALSIM_RACE_THREADS"] = str(race_threads)
    with subprocess.Popen([engine], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
                          bufsize=128 * 1024) as child, ThreadPoolExecutor(max_workers=1) as writer:
        def send():
            with child.stdin:
                child.stdin.writelines(encode(item) + b"\n" for item in inputs)

        done = writer.submit(send)
        try:
            for line in child.stdout:
                row = json.loads(line)
                require("error" not in row, row.get("error"))
                yield row
            done.result()
            require(child.wait() == 0, f"Worker exited with {child.returncode}")
        finally:
            # Release a blocked writer on an invalid reply or early consumer exit.
            if child.poll() is None:
                child.kill()


def panel_requests(race, groups, seeds, threads):
    for (gates, moods), indices in groups.items():
        req = request(race, gates, moods, [seeds[i] for i in indices], threads)
        if len(indices) == 1:
            # A one-off lineup can run alongside other independent lineups.
            # The request already carries the seed in its scalar field.
            del req["seeds"], req["threads"]
        yield req


def compare(path, engine, threads, plan=None, *, compact_dir=None):
    panel = read_export(path)
    race, result = panel["input"], panel["result"]
    n = len(race["runners"])
    mood_source = "returned"
    if "moods" not in result:
        # Early report-v2 builds omit the array for fixed input moods.
        moods = [h["motivation"] for h in race["runners"]]
        require(all(type(m) is int and 1 <= m <= 5 for m in moods), "Missing random mood outcomes")
        result["moods"] = [moods] * sample_count(result)
        mood_source = "fixed input"
    validate(result, n)
    job_id = None
    if plan is not None:
        job = plan.get(encode(race))
        require(job and job["runs"] == result["runs"], f"{path.name} does not match any queued field")
        job_id = job["id"]
    groups = defaultdict(list)
    for idx, (gate, mood) in enumerate(zip(result["gates"], result["moods"])):
        groups[tuple(gate), tuple(mood)].append(idx)
    requests = panel_requests(race, groups, result["seeds"], threads)
    workers = threads if sum(len(group) == 1 for group in groups.values()) > 1 else 1
    counts = Counter()
    by_skill = defaultdict(Counter)
    peak = 0
    examples = []
    ranks = None
    replies = simulate(engine, requests, race_threads=workers)
    for i, local in zip(chain.from_iterable(groups.values()), replies, strict=True):
        if ranks is None:
            ranks = [r["popularity"] for r in local["results"]]
        delta = compare_one(result, i, local, by_skill)
        counts.update({k: int(v) for k, v in delta.items() if k != "seed" and isinstance(v, int)})
        peak = max(peak, delta["maxFinishDelta"])
        if len(examples) < 6 and not all(delta[k] for k in MATCH_KEYS[:-1]):
            examples.append(dict(sampleIndex=i, **delta))
    digest = hashlib.sha256(encode([race, result["seeds"], result["gates"], result["moods"],
                                    result["engine_build"]])).hexdigest()
    if compact_dir is not None:
        write_compact(compact_dir / f"simulation-{digest}.json.gz", race, result,
                      inferred_moods=mood_source == "fixed input")
    return dict(file=path.name, panelId=digest, job=job_id, build=result["engine_build"], runs=result["runs"],
                runners=n, counts=dict(counts), maxFinishDelta=peak,
                firstLocalPopularity=ranks, moodSource=mood_source, skills=dict(sorted(by_skill.items())),
                differences=examples)


def read_plan(folder):
    index = json.loads((folder / "queue-index.json").read_bytes())
    lookup = {}
    for entry in index["queues"]:
        path = (folder / entry["file"]).resolve()
        require(path.is_relative_to(folder.resolve()), "Queue file outside package")
        queue = json.loads(path.read_bytes())
        expected = queue.pop("queueId")
        require(queue["site"] == SITE and entry["queueId"] == expected
                and expected == hashlib.sha256(encode(queue)).hexdigest(), "Wrong queue identity")
        for job in queue["jobs"]:
            key = encode(job["expectedBody"]["input"])
            require(key not in lookup, "Duplicate planned input")
            lookup[key] = job
    return lookup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exports", nargs="+", type=Path, help="Report file or directory of simulation-*.json")
    parser.add_argument("--engine", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--threads", type=int, default=6, help="Parallel races or seeds, 0 uses available CPUs")
    parser.add_argument("--queue", type=Path, help="Generated extension folder for strict field validation")
    parser.add_argument("--compact-dir", type=Path, help="Also save replayable comparison files without display data")
    args = parser.parse_args()
    if not 0 <= args.threads <= 256:
        parser.error("--threads must be between 0 and 256")
    plan = read_plan(args.queue) if args.queue else None
    paths = set()
    for p in args.exports:
        if p.is_dir():
            for pattern in ("simulation-*.json", "simulation-*.json.gz"):
                paths.update(x.resolve() for x in p.rglob(pattern) if x.is_file())
        else:
            paths.add(p.resolve())
    require(paths and args.report.resolve() not in paths, "No exports or unsafe report destination")
    panels, errors, duplicates = {}, [], []
    for path in sorted(paths):
        try:
            row = compare(path, args.engine.resolve(), args.threads, plan, compact_dir=args.compact_dir)
        except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
            errors.append(dict(file=path.name, error=str(exc)))
            print(path.name, "rejected", exc, flush=True)
            continue
        if row["panelId"] in panels:
            duplicates.append(path.name)
            continue
        panels[row["panelId"]] = row
        print(path.name, row["runs"], "races", {k: row["counts"][k] for k in MATCH_KEYS}, flush=True)
    missing = sorted({j["id"] for j in (plan or {}).values()} - {r["job"] for r in panels.values()})
    output = dict(reference="uma.moe third-party comparison", panels=list(panels.values()),
                  acceptedRuns=sum(r["runs"] for r in panels.values()), missingJobs=missing,
                  rejected=errors, duplicatePanels=duplicates)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(output, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    print(output["acceptedRuns"], "races accepted,", len(missing), "jobs missing,", len(errors), "files rejected")
    if errors or missing:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
