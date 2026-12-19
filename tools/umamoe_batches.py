"""Package synthetic probes for the existing GlobalSim browser helper, offline."""
import argparse
import base64
import gzip
import hashlib
import html
import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD_HELPER = ROOT.parent / "UmamusumePS/tools/umamoe_browser_helper"
SITE = "https://uma.moe/simulator/race"
STYLES = {"Nige": "Nige", "Senko": "Senkou", "Sashi": "Sasi", "Oikomi": "Oikomi", "Oonige": "Oonige"}
GODDESSES = (210261, 210262, 210271, 210272, 210281, 210282)
# No condition is eligible on spring, sunny, good Nakayama 2000 m.
FILLERS = [200032, 200052, 200062, 200072, 200082, 200092, 200102, 200112,
           200122, 200142, 200162, 200182, 200192, 200202, 200222, 200232,
           200242, 200952, 202202, 202212, 202222, 202232]
COURSES = {1: 10902, 2: 10502, 3: 10504, 4: 10811}
CONTROL = [[210271], [200032, 210271], [100011, 210271], [210272], [210281],
           [210282], [210261], [210262], [100101111, 102602211]]


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def patterns(skills, exhaustive):
    yield "gm-test", CONTROL, 10504, ["Senko"] * 9, False
    for skill in GODDESSES:
        groups = [[skill] + FILLERS[:n] for n in (0, 1, 5, 10, 18, 19, 20, 21, 22)]
        yield f"count-{skill}", groups, 10504, ["Senko"] * 9, False
    yield "count-types", [[210271] + ids for ids in ([], [200042], [200032], [100011],
                          [900011], [100101111], [210261], [210281], [200302])], 10504, ["Senko"] * 9, False
    for name, ids in (("long-shot", [200302, 200292]), ("favourite", [200321, 200301, 200291]),
                      ("lottery", [104901211]), ("lottery-base", [202441])):
        yield name, [ids] * 9, 10504, ["Nige", "Senko", "Sashi"] * 3, True
    for distance, course in COURSES.items():
        yield f"gap-{distance}", [[100571], [900571], [100491]] * 3, course, [
            "Nige", "Senko", "Sashi", "Oikomi", "Oikomi", "Senko", "Sashi", "Oikomi", "Nige"], False
    for name, course, ids, style in [
            ("evo-gate", 10504, [102602211, 100101111], "Senko"),
            ("evo-lead", 10502, [100402111, 100402211], "Nige"),
            ("evo-long", 10811, [100103111, 100103211], "Sashi"),
            ("evo-pace", 10606, [100301111, 100301211], "Senko")]:
        yield name, [ids, ids[:1], ids[1:]] * 3, course, [style] * 9, False
    if exhaustive:
        # Group by a compatible static distance/surface and choose a matching
        # style where one is specified. A sampled field cannot force every proc.
        by_course = {}
        for key, d in sorted(skills.items()):
            if d["rarity"] != 6 or "popularity" not in d:
                continue
            alt = d["alternatives"][0]
            branch = alt["precondition"].split("@")[0] + "&" + alt["condition"].split("@")[0]
            distance = re.search(r"distance_type==([1-4])", branch)
            style = re.search(r"running_style==([1-4])", branch)
            course = COURSES[int(distance[1])] if distance else 10504
            if "ground_type==2" in branch:
                course = 10611
            by_course.setdefault(course, []).append((int(key), tuple(STYLES)[int(style[1])-1] if style else "Senko"))
        for course, rows in by_course.items():
            for i in range(0, len(rows), 9):
                part = rows[i:i+9]
                field = [[sid] for sid, _ in part] + [[]] * (9-len(part))
                styles = [s for _, s in part] + ["Nige"] * (9-len(part))
                field_course = course
                for j, (sid, _) in enumerate(part):
                    if sid == 105901211:
                        field_course = 10807  # Kyoto 2000 m
                    if sid in (102001111, 104101211, 106401211):
                        styles[j] = "Nige"  # Needs a clear lead.
                    if sid in (102101211, 103401111):
                        field[j].extend([201132, 201352, 202372, 210012])  # Three mid-race activations.
                    if sid == 105601211:
                        field[6], field[j] = field[j], field[6]
                        styles[6], styles[j] = styles[j], styles[6]
                yield f"evo-{field_course}-{i//9+1:02d}", field, field_course, styles, False


def resample_seed(index):
    """Reserve one non-overlapping block of local seeds per field."""
    return 100_000_000 + index * 1_000_000


def jobs(runs, exhaustive):
    if not 1 <= runs <= 1000:
        raise ValueError("Each sample must contain 1 to 1000 races")
    skills = json.loads((ROOT / "data/skill_data.json").read_bytes())
    for n, (name, groups, course, styles, spread) in enumerate(patterns(skills, exhaustive)):
        seed = 8454179 + n * 1009
        setup = dict(race_instance_id=0, race_type=0, season=1, weather=1, ground_condition=1, start_time_type=2)
        if any(101702211 in group for group in groups):
            setup["season"] = 3
        if any(104301211 in group for group in groups):
            setup["ground_condition"] = 3
        race = dict(course_id=course, seed=seed, setup=setup, runners=[])
        field = []
        for i, (ids, style) in enumerate(zip(groups, styles, strict=True)):
            if any("popularity" not in skills[str(s)] for s in ids) or len(ids) != len(set(ids)):
                raise ValueError(f"Invalid Global skill list for {name}, runner {i+1}")
            stats = dict(speed=1400+4*i, stamina=1050, power=1100, guts=800, wisdom=1100)
            if spread:
                stats = dict(speed=850+75*i, stamina=570+70*i, power=680+70*i, guts=450+60*i, wisdom=600+70*i)
            learned = [dict(skill_id=s, level=4 if 100000 <= s < 200000 and name != "gm-test" else 1)
                       for s in sorted(ids)]
            row = dict(stats=stats, running_style=style, motivation=5,
                       aptitudes=dict(distance=[7]*4, running_style=[7]*4, ground=[7]*2),
                       single_mode_team_rank=0, source_input_index=i, frame_order=i+1,
                       has_viewer_id=False, team_id=i//3+1, team_member_id=i+1, fan_count=160000,
                       single_mode_win_count=0, skills=learned)
            race["runners"].append(row)
            trainee = dict({k: str(v) for k, v in stats.items()}, runningStyle=style, motivation="5",
                           distanceAptitudes=["A"]*4, styleAptitudes=["A"]*4, groundAptitudes=["A"]*2)
            field.append(dict(id=f"pilot-{name}-{i}", name=f"{name} runner {i+1:02d}",
                              source="Synthetic frozen pilot", trainee=trainee, frameOrder=i+1,
                              teamId=row["team_id"], fanCount=row["fan_count"],
                              skills=[dict(skillId=s["skill_id"], level=s["level"]) for s in learned]))
        first = race["runners"][0]
        uma = dict(first["stats"], outfitId="", strategy=STYLES[styles[0]], distanceAptitude="A",
                   surfaceAptitude="A", strategyAptitude="A", aptitudes=["A"]*10,
                   skills=[str(s["skill_id"]) for s in first["skills"]],
                   uniqueLv=next((s["level"] for s in first["skills"] if 100000 <= s["skill_id"] < 200000), 1),
                   mood=2, fans=160000)
        build = dict(version=1, courseId=course, seed=seed,
                     racedef=dict(ground=setup["ground_condition"], weather=1, season=setup["season"], time=2), uma1=uma,
                     page=dict(tab="race", field=field, teamColors={}, seed=str(seed), runs=str(runs),
                               raceType="0", raceInstanceId=0, gateOrder="sent"))
        code = base64.b64encode(gzip.compress(encode(build), mtime=0)).decode("ascii")
        yield dict(id=name, caseId=name, runners=len(field), runs=runs, baseSeed=seed, courseId=course,
                   code=code, expectedBody=dict(input=race, runs=runs, output_mode="report", output_format="json"))


def adapt(source):
    """Keep the original helper and any in-progress collection untouched."""
    names = ("manifest.json", "popup.css", "popup.html", "popup.js", "helper.js",
             "background.js", "automatic_replay.js", "replay_capture.js")
    files = {name: (source / name).read_text(encoding="utf-8") for name in names}
    manifest = json.loads(files["manifest.json"])
    if manifest["version"] != "0.4.8" or manifest["name"] != "GlobalSim Race Collection Helper":
        raise ValueError("Expected GlobalSim Race Collection Helper 0.4.8")
    manifest.update(version="0.5.0", name="GlobalSim skill probes",
                    description="Validate and save queued uma.moe race reports through the visible simulator.")
    files["manifest.json"] = json.dumps(manifest, indent=2)
    for key, content in files.items():
        files[key] = content.replace("beta.uma.moe", "uma.moe").replace(r"beta\.uma\.moe", r"uma\.moe")
    changes = [
        ("helper.js", "all('.import-notice')", "all('p', setupRoot() || doc)"),
        ("helper.js", "node.querySelector('#report-replays')", "node.querySelector('#simulation-engine')"),
        ("helper.js", "view.revealReportInput(node);\n      checkReport",
         "view.revealReportInput(node);\n      await waitFor(session, () => view.report(node)?.inputText,"
         " 'The report input was not displayed.');\n      checkReport"),
        ("popup.js", "Open the beta simulator", "Open the uma.moe race simulator"),
        ("popup.html", "Start the included analysis launcher to check them automatically.",
         "Use GlobalSim’s compare_umamoe.py to check the exports locally."),
    ]
    for key, old, new in changes:
        if files[key].count(old) != 1:
            raise ValueError(f"Unexpected {key} in {source}. Review the site adapter before packaging.")
        files[key] = files[key].replace(old, new)
    return {name: data.encode("utf-8") for name, data in files.items()}


def code_sheet(cases):
    """Static, copyable build codes for one-off UI comparisons."""
    rows = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<title>GlobalSim skill fields</title>',
        '<style>body{max-width:52rem;margin:2rem auto;padding:0 1rem;font:16px/1.5 system-ui}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.5 monospace;user-select:all;'
        'border-left:3px solid #34958d;padding:0 1em}h2{margin:2rem 0 0}p{margin:.4rem 0}</style>',
        '<main><h1>GlobalSim skill fields</h1>',
        '<p>Copy a build code and paste it into the race simulator. Loading a code replaces '
        'the current field. Check the seed and course before running. Use <b>Run one race</b> '
        'for the exact seed or the numbered button for a sampled panel.</p>',
    ]
    for job in cases:
        name = html.escape(job["id"])
        rows.extend([f'<h2>{name}</h2>',
                     f'<p>Course {job["courseId"]} · Seed {job["baseSeed"]} · '
                     f'{job["runners"]} runners · {job["runs"]} samples</p>',
                     f'<pre aria-label="{name} build code">{html.escape(job["code"])}</pre>'])
    return "\n".join(rows + ['</main></html>']) + "\n"


def package(source, output, runs=1000, exhaustive=False):
    files = adapt(source)
    cases = list(jobs(runs, exhaustive))
    label = "GlobalSkills-" + hashlib.sha256(encode(cases)).hexdigest()[:12]
    index = dict(schema="umamoe-browser-helper-queue-index-v1", queues=[])
    for i in range(0, len(cases), 20):
        chunk = cases[i:i+20]
        name = f"queues/batch-{i//20+1}.json" if i else "queue.json"
        q = dict(schema="umamoe-browser-helper-queue-v1", site=SITE, jobs=chunk,
                 downloadSubdirectory="UmamoeRaceExports/" + label)
        q["queueId"] = hashlib.sha256(encode(q)).hexdigest()
        index["queues"].append(dict(queueId=q["queueId"], file=name, label=f"Skill probes {i+1}–{i+len(chunk)}"))
        files[name] = encode(q)
    files["queue-index.json"] = encode(index)
    folder = output / label
    ext = folder / "extension"
    # Never overwrite a modified package or reuse the original extension's path.
    if ext.exists():
        if any(not (ext / k).is_file() or (ext / k).read_bytes() != v for k, v in files.items()):
            raise FileExistsError(f"Different package already exists at {ext}. Choose a new --output.")
    else:
        for name, data in files.items():
            path = ext / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    archive = folder / (label + ".zip")
    if not archive.exists():
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as z:
            for name, data in files.items():
                z.writestr(name, data)
    sheet = folder / "codes.html"
    if not sheet.exists():
        sheet.write_text(code_sheet(cases), encoding="utf-8")
    print(f"{len(cases)} fields, {len(cases)*runs:,} planned races")
    print(f"Load unpacked from {ext.resolve()}")
    print(f"Exports go under Downloads/UmamoeRaceExports/{label}")
    return ext


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=OLD_HELPER)
    parser.add_argument("--output", type=Path, default=ROOT / ".local/umamoe")
    parser.add_argument("--runs", type=int, default=1000)
    parser.add_argument("--all-evolutions", action="store_true")
    args = parser.parse_args()
    package(args.source, args.output, args.runs, args.all_evolutions)
