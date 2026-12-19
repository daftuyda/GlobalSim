"""Compare visible uma.moe counts against independent GlobalSim sweep samples."""
import argparse
import csv
import hashlib
import json
import math
import re
import sqlite3
from collections import Counter
from functools import lru_cache
from pathlib import Path

from compare_umamoe import SKILLS, require
from umamoe_batches import GODDESSES, encode, jobs, resample_seed

ROW = re.compile(r"(.+?) (?P<rate>\d+(?:\.\d+)?)% (\d+)/(\d+) (\d+ /\d+|0|-) (\d+ /\d+|0|-) (?:([\d,]+) m|-)")
BONUS = re.compile(r"(?:Speed|Acceleration) \+([0-9.]+) m/s")


@lru_cache(maxsize=2048)
def fisher_two_sided(a, n, b, m):
    """Conditional probability of tables no more likely than the observed one."""
    require(0 <= a <= n and 0 <= b <= m and n and m, "Invalid sample counts")
    # Fix the two sample sizes and total hits. Walk the possible site hit
    # counts with integer weights so equal tails stay equal even for rare skills.
    hits, misses = a+b, n+m-a-b
    first, last = max(0, hits-m), min(n, hits)
    if first == last:
        return 1.0
    observed = math.comb(hits, a) * math.comb(misses, n-a)
    weight = math.comb(hits, first) * math.comb(misses, n-first)
    tail = total = 0
    for i in range(first, last+1):
        total += weight
        if weight <= observed:
            tail += weight
        weight = weight * (hits-i) * (n-i) // ((i+1) * (misses-n+i+1))
    return tail / total


def parse_row(text, samples):
    match = ROW.fullmatch(text)
    require(match and int(match[4]) == samples, f"Unexpected activation row {text!r}")
    active = int(match[3])
    require(abs(float(match["rate"]) - 100*active/samples) <= 0.050001, "Wrong displayed percentage")
    failures = []
    for part in match.group(5, 6):
        require("/" not in part or int(part.split("/")[1]) == samples, "Wrong failure denominator")
        failures.append(None if part == "-" else int(part.split()[0]))
    require(active + sum(x or 0 for x in failures) == samples, "Activation counts do not balance")
    distance = int(match[7].replace(",", "")) if match[7] else None
    require((distance is not None) == (active > 0), "Inconsistent activation distance")
    return match[1], active, *failures, distance


def load_names(master):
    db = sqlite3.connect(master.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return dict(db.execute("SELECT [index], text FROM text_data WHERE category=47"))
    finally:
        db.close()


def validate_summary(data, job):
    """Check a completed UI report even when no local master or replay is available."""
    ref = job["expectedBody"]["input"]
    n = job["runs"]
    require(data["job"] == job["id"] and data["runs"] == n and encode(data["input"]) == encode(ref),
            "Summary differs from the planned input")
    require(re.fullmatch(r"rust-v[\d.]+\+resources\.[0-9a-f]{64}", data["build"]), "Unknown build")
    count_probe = job["id"] in {f"count-{sid}" for sid in GODDESSES}
    checked = []
    for i, (runner, site, field) in enumerate(zip(ref["runners"], data["details"], data["field"], strict=True)):
        require(field.startswith(f"Open {job['id']} runner {i+1:02d} details "), "Wrong runner order")
        first = re.search(r"1st in (\d+) of (\d+)", field)
        if first:
            require(int(first[2]) == n, "Wrong finish denominator")
        ids = [s["skill_id"] for s in runner["skills"]]
        # In count fields the capture includes the GM row only. Other
        # learned skills are deliberately ineligible passives.
        visible = [sid for sid in ids if not count_probe or sid in GODDESSES]
        empty_table = ["Skill Act. % Mean dist", "No skill activation data recorded for this Uma."]
        parsed = [] if not ids and site["rows"] == empty_table else [parse_row(row, n) for row in site["rows"]]
        require(len(visible) == len(parsed) == len({r[0] for r in parsed}), "Missing or repeated row")
        active = sum(hit > 0 for _, hit, *_ in parsed)
        require(site["counts"] == f"{active}/{len(ids)}", "Visible activation total disagrees with rows")
        checked.append((ids, visible, parsed, int(first[1]) if first else 0))
    require(sum(row[3] for row in checked) == n, "Not all wins accounted for")
    return checked


def compare_summary(data, job, local, names, *, fresh_first=None):
    """Keep observations tied to the exact course, loadouts, seed and sample count."""
    checked = validate_summary(data, job)
    ref = job["expectedBody"]["input"]
    n = job["runs"]
    size = local["runs"]
    if fresh_first is None:
        require(size == n and local["firstSeed"] == job["baseSeed"], "Wrong local sample")
    else:
        require(type(size) is int and 1000 <= size <= 1_000_000 and local["firstSeed"] == fresh_first,
                "Unexpected resampling seed or sample size")
    require(local["inputSha256"] == hashlib.sha256(encode(ref)).hexdigest(), "Wrong local field")
    wins_by_runner = local["wins"]
    require(sum(wins_by_runner.values()) == size and
            all(i in {str(j) for j in range(len(checked))} and type(count) is int and count >= 0
                for i, count in wins_by_runner.items()), "Incorrect local win count")
    rows = []
    for i, ((ids, visible, parsed, wins), ours) in enumerate(zip(checked, local["skills"], strict=True)):
        require(set(ours) == set(map(str, ids)), "Local loadout mismatch")
        by_name = {names[sid]: sid for sid in visible}
        require(len(by_name) == len(visible), "Ambiguous skill names for one runner")
        for skill, hits, wit, condition, metres in parsed:
            require(skill in by_name, f"Unknown or repeated skill {skill!r}")
            sid = by_name.pop(skill)
            sample = ours[str(sid)]
            actual = sample["runs"]
            procs = sample["procs"]
            require(type(actual) is int and 0 <= actual <= size and type(procs) is int and
                    procs >= actual and bool(procs) == bool(actual), "Wrong local activation count")
            average = sample["sumM"] / sample["procs"] if sample["procs"] else None
            # A screening statistic for independent panels, never a parity claim.
            pooled = (hits + actual) / (n + size)
            se = math.sqrt(pooled*(1-pooled)*(1/n + 1/size))
            delta = actual / size - hits / n
            sampling = dict(samplesPerSource=n)
            if fresh_first is not None:
                deviation = None
                if procs:
                    moment = sample.get("sumM2")
                    require(isinstance(moment, (int, float)) and math.isfinite(moment) and moment >= 0,
                            "Missing or invalid squared distances")
                    diff = moment - sample["sumM"] * average
                    require(diff >= -1e-8 * max(moment, 1.), "Inconsistent local distance data")
                    if procs > 1:
                        deviation = round(math.sqrt(max(0, diff)/(procs-1)), 2)
                sampling = dict(siteSamples=n, localSamples=size, localProcs=procs, localStdMetres=deviation)
            value = prediction = None
            if job["id"] == f"count-{sid}":
                label, = (s for s in data["details"][i]["labels"] if s.startswith(skill + " fires in "))
                displayed = BONUS.search(label)
                require(displayed, "Missing Grand Masters value in skill description")
                value = displayed[1]
                values = {float(v) for pairs in sample["values"].values() for v in pairs}
                require(len(values) == 1, "Expected one fixed scaled value")
                prediction = values.pop()
            rows.append(dict(job=job["id"], course=ref["course_id"], runner=i+1, skillId=sid,
                             name=skill, evolution=SKILLS[str(sid)]["rarity"] == 6, otherLearned=len(ids)-1,
                             estimatedPopularity=local["ranks"][i], **sampling,
                             siteHits=hits, localHits=actual, siteWitFailures=wit, siteConditionFailures=condition,
                             deltaPercentagePoints=round(100*delta, 4),
                             standardizedDifference=round(delta/se, 3) if se else 0,
                             siteMeanMetres=metres, localMeanMetres=round(average, 2) if average is not None else None,
                             siteValue=value, localValue=prediction,
                             roundedValueMatches=None if value is None else value == f"{prediction:.2f}",
                             siteWins=wins, localWins=wins_by_runner.get(str(i), 0),
                             activationP=fisher_two_sided(hits, n, actual, size),
                             winP=fisher_two_sided(wins, n, wins_by_runner.get(str(i), 0), size)))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("visible", type=Path, help="Directory of verified <job>-1000.json summaries")
    parser.add_argument("--master", type=Path, required=True, help="Installed Global master for English skill names")
    parser.add_argument("--sweep", type=Path, required=True, help="check_global_skills.py --sweep --report output")
    parser.add_argument("--resampled", action="store_true", help="Use a fresh --resample sweep")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    names = load_names(args.master)
    sweep = json.loads(args.sweep.read_bytes())["fields"]
    builds, rows, missing = Counter(), [], []
    for index, job in enumerate(jobs(1000, True)):
        if job["id"] == "gm-test":
            continue  # The control was a full export, checked separately with compare_umamoe.py.
        path = args.visible / (job["id"]+"-1000.json")
        if not path.is_file():
            missing.append(job["id"])
            continue
        data = json.loads(path.read_bytes())
        first = resample_seed(index) if args.resampled else None
        rows.extend(compare_summary(data, job, sweep[job["id"]], names, fresh_first=first))
        builds[data["build"]] += 1
    require(rows, "No visible results found")
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "skill-comparison.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    values = [r["roundedValueMatches"] for r in rows if r["roundedValueMatches"] is not None]
    expected = {int(k) for k, v in SKILLS.items() if "popularity" in v and v["rarity"] == 6}
    observed = {r["skillId"] for r in rows if r["evolution"] and r["siteHits"]}
    predicted = {r["skillId"] for r in rows if r["evolution"] and r["localHits"]}
    summary = dict(source="Visible summary, independent seed panels", builds=builds,
                   fields=sum(builds.values()), races=sum(builds.values())*1000, missing=missing,
                   skillRunnerPairs=len(rows), skills=len({r["skillId"] for r in rows}),
                   siteEvolutions=len(observed), unobservedEvolutions=sorted(expected - observed),
                   localEvolutions=len(predicted), missingLocalEvolutions=sorted(expected - predicted),
                   siteActivationsByRace=sum(r["siteHits"] for r in rows),
                   localActivationsByRace=sum(r["localHits"] for r in rows),
                   displayComparisons=len(values), displayMatches=sum(values),
                   meanAbsolutePercentagePoints=sum(abs(r["deltaPercentagePoints"]) for r in rows)/len(rows),
                   maximumAbsolutePercentagePoints=max(abs(r["deltaPercentagePoints"]) for r in rows),
                   bothZero=sum(not r["siteHits"] and not r["localHits"] for r in rows),
                   zeroDisagreements=sum(bool(r["siteHits"]) != bool(r["localHits"]) for r in rows))
    # The same runner can have several skills. Count its wins only once.
    wins = {(r["job"], r["runner"]): r["winP"] for r in rows}
    probabilities = [r["activationP"] for r in rows] + list(wins.values())
    threshold = 0.05 / len(probabilities)
    summary["screening"] = dict(activationTests=len(rows), winTests=len(wins),
                                minimumActivationP=min(r["activationP"] for r in rows),
                                minimumWinP=min(wins.values()), bonferroniThreshold=threshold,
                                flagged=sum(p <= threshold for p in probabilities))
    if args.resampled:
        summary["localRaces"] = sum(sweep[key]["runs"] for key in {row["job"] for row in rows})
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2)+"\n", encoding="utf-8")
    print(summary["fields"], "fields,", len(rows), "runner-skill pairs,", len(observed), "evolutions observed")
    if missing:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
