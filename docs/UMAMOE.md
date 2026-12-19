# Comparing GlobalSim with uma.moe

The collector prepares synthetic fields, imports each one with the visible
build-code dialog and uses **Run** and **Download data** on the
[uma.moe race simulator](https://uma.moe/simulator/race). No API key is
required by these tools. Site checks and sign-in stay in the browser.
Use the service only with permission and respect its limits.

## Prepare the queue offline

Run from the repository root with Python 3.10 or newer.

```powershell
python tools/umamoe_batches.py --all-evolutions
```

This adapts the local GlobalSim Race Collection Helper 0.4.8 from
`../UmamusumePS/tools/umamoe_browser_helper`. If it is elsewhere, pass
`--source PATH` to the packager and Playwright runner. The original
helper and its previous queue stay unchanged. The command prints the
path of the unpacked extension and writes a ZIP and a build-code sheet
alongside that folder.
It never contacts the site.

The default probe set has 20 nine-runner fields. `--all-evolutions`
expands it to 49 fields for this Global table. Each requests 1,000 races,
so allow several GB. Use `--runs 10` for a small pilot. The initial
field compares the same Grand Masters skill alone, with a passive and
with a unique. Other fields test skill counts from 0 to 22, rank three
versus four, the favourite's strategy, rank-dependent lotteries, gap
bonuses and evolution conditions. See [the generator](../tools/umamoe_batches.py)
for the exact runners and courses.

To run the same field designs locally, without any browser or the old helper,
build GlobalSim and run the probe suite. It uses consecutive local seeds.
The site generates its own sampled seeds.

```powershell
cargo build --release --locked
python tools/check_global_skills.py --engine .\target\release\race_engine_rs_v2.exe --sweep --report .local\local-skills.json
```

## Collect with one browser method

**Chrome extension.** In Chrome's extensions page, enable Developer mode
and use **Load unpacked** on the printed `extension` folder. Select the
simulator in its own window. Open **GlobalSim skill probes** from the
toolbar, enable **Continue remaining lobbies automatically** and select
**Prepare and run**. The helper checks the displayed field and the
exported input. It stops on errors, changing tabs or verification issues.
Exports go under `Downloads/UmamoeRaceExports/<queue label>`. Review
the saved reports before running another batch.

**Playwright.** Use this alternative with the Python Playwright package
and a Chromium test browser installed. It runs the same helper through
a dedicated, visible Chromium profile. It does not import Chrome or
Codex cookies. Keep the profile out of version control. Use the path
printed by the packager to set `$ext`.

```powershell
$ext = (Resolve-Path .local\umamoe\GlobalSkills-36aeae8f175c\extension).Path
$out = Join-Path $HOME 'Downloads\UmamoeRaceExports\GlobalSkills-36aeae8f175c'
python tools/run_umamoe_batches.py $ext --out $out
python tools/run_umamoe_batches.py $ext --out $out --run
```

The first command checks the package and counts previous results without
opening a browser. The second opens the site only for pending fields.
It waits for you to resolve any visible notice or verification check.
Use a single collector per queue. To pause after the current job, create
a file named `STOP` in the export directory. Remove it to resume.

The runner validates each saved `simulation-<job>.json` before skipping it
on restart. A `.started` file records the intent to run. If a run was
interrupted, inspect its report and any `.partial` file before deciding
whether to rerun it. The collector never automatically repeats an
uncertain submission. Chrome's extension has its own progress storage.
Switching methods mid-collection can duplicate submissions.

`python tools/check_umamoe_browser.py` tests the Playwright path against
a local page with networking disabled. It checks both storage modes,
resume, a corrupt archive, a browser notice and a mismatched report.

## Save smaller comparison files

For future Playwright runs, add `--compact` to save each new report as
`simulation-<job>.json.gz`. The browser still downloads a full report.
The collector verifies the input and count, writes the compact copy,
reads it back and compares its contents before discarding the temporary
download. Allow space for the browser and staging copies of the current
file. The default keeps full JSON. Both modes recognise completed files
on restart.

```powershell
python tools/run_umamoe_batches.py $ext --out $out --run --compact
```

For existing downloads, including files from Chrome, pass `--compact-dir`
to the offline comparison. This leaves every original file in place and
names the new archives by panel digest. The second command checks the
archives directly.

```powershell
python tools/compare_umamoe.py $out --engine .\target\release\race_engine_rs_v2.exe --compact-dir .local\compact --report .local\from-originals.json
python tools/compare_umamoe.py .local\compact --engine .\target\release\race_engine_rs_v2.exe --report .local\from-archives.json
```

Compact files preserve the full input, engine build, sample count,
returned seeds, gates, moods where present, finish order, elapsed times
and raw skill events with their effects. They omit playback graphics and
other telemetry. Keep full exports for movement or frame analysis.
Compaction saves disk space. It does not change site verification,
network traffic or which fields ran. A visible summary cannot be
converted into a per-race archive.

For the four full exports in the December check, 191,329,162 bytes of
JSON became 2,879,334 bytes on disk. Replaying those archives reproduced
all comparison counts and differences for 2,021 races. The savings
depend on the field and the number of skill events.

## Use saved summaries when downloads require a prompt

The package includes `codes.html` next to the extension, with a copyable
build code for each synthetic field. These codes also work in a browser
that is already signed in. Loading a code replaces the current field.
Select **Run one race** to test a specific seed. A numbered sample uses
the site's own seeds.

The December comparison used one full export and 48 visible reports. An
operator can capture a report through **Results**, each runner's skill
table and **Setup, clocks and engine**. Keep the displayed input, including
the seed, unchanged. A visible summary stores aggregate counts. It cannot
recover individual seeds, exact activation times or target masks.

For saved summaries, point `$out` at the queue's export folder. Set
`$master` to the path of the installed Global `master.mdb` that supplied
the skill names. Use the local sweep report created above.

```powershell
python tools/compare_umamoe_summaries.py "$out\visible" --master $master --sweep .local\local-skills.json --out .local\skill-comparison
```

The reader expects `visible/<job>-1000.json` for each field after the
`gm-test` control. It writes `skill-comparison.csv` and `summary.json`.
The CSV reports the percentage-point difference as GlobalSim minus the
site. Positive values mean more activations locally. Samples are independent.
The standardized difference uses a pooled standard error. The CSV also
reports two-sided Fisher exact p-values for the activation rate
(`activationP`) and the runner’s win rate (`winP`). These compare the
number of races with the event against the number without it. They
assume independent samples. Each runner has the same win rate on all
of its skill rows. In `summary.json`, `screening` counts that test once
per runner and counts a separate test for each activation row. It flags
values at or below 0.05 divided by the total number of tests in that
comparison. Use these as leads for replay checks. Rare triggers may
still have too few observations to detect a difference.

A visible report has the following keys.

| Key | Value |
|---|---|
| `job`, `runs`, `build` | Queue ID for this field, sample count and full displayed engine build |
| `input` | JSON from the report's setup section |
| `field` | Accessible text of each results row in runner input order, starting with the details button |
| `details` | One object per runner with `counts` (active skills / learned skills), `rows` (accessible skill table rows), `labels` (skill descriptions) and `procs` (optional notes) |
| `clock` | Displayed replay time, where available |

Use [the parser tests](../tests/test_umamoe_summaries.py) for an example.
In the six count fields, capture the Grand Masters row and its full
description. The remaining skills in those fields are inactive fillers.
Other fields require all skill rows. The comparison checks the original
field, the local input digest, runner order, sample counts, activation
totals and win totals before reporting differences. A saved visible report
prevents the Playwright collector from submitting the same field again.
The full-export comparison still counts it as missing a full export.

### Check larger local samples

To investigate a difference without submitting more jobs to the site,
select a separate set of local seeds. The following commands use 10,000
local samples for each of the same 49 inputs. The comparison uses 48
site summaries with 1,000 races each. The extra local runs keep the
original site's sample size and uncertainty unchanged.

```powershell
python tools/check_global_skills.py --engine .\target\release\race_engine_rs_v2.exe --sweep --resample 10000 --report .local\resample.json
python tools/compare_umamoe_summaries.py "$out\visible" --master $master --sweep .local\resample.json --resampled --out .local\resampled-comparison
```

The worker starts the extra local samples for field index `i` at
`100000000 + 1000000 * i`, counting the control as zero. It tests the
original field and each new seed. In the CSV, `siteSamples` and
`localSamples` give the denominators for activations and wins.
`localProcs` counts activations including repeats. `localStdMetres`
is the sample standard deviation of local activation distances and
is empty when fewer than two events are available.

The new local comparison reuses the original website counts. Treat both
comparisons as related. To investigate a persistent gap, replay identical
seeds or compare a recorded race with the same conditions.

## Compare saved reports offline

```powershell
python tools/compare_umamoe.py $out --queue $ext --engine .\target\release\race_engine_rs_v2.exe --report .local\comparison.json
```

The offline comparison accepts `simulation-*.json` and
`simulation-*.json.gz` files or directories. It handles up to 10,000
samples per report. A test replayed a 1,000-race panel ten times in
one archive and verified every aggregate count. Repeated seeds add no
independent observations. The collector still limits each job to 1,000
races. Omit `--queue` for unrelated exports. With a queue, the comparison
checks each field's input and count, reports missing jobs and exits nonzero
on missing or rejected data. Duplicate panels are counted once.

The comparison starts one local worker per panel. It groups identical gate
and mood assignments into seed batches. Independent assignments run in
parallel. The report retains each sample's index in the original file.
Use `--threads N` to set the worker count. The default is 6. Use 0 for all
available logical CPUs. The same option on `check_global_skills.py` sets
the number of seed workers for `--sweep`.

Each schema-5, report-v2 export is replayed using its returned seeds,
gate assignments and moods. For older fixed-mood reports, the input
supplies the missing mood array. A missing random mood is an error.
The comparison uses the source-major `report.telemetry.finish_seconds`
array on the simulation clock. `finish_order` lists runner indices in
placement order. It also compares the caster, skill, detail, activation
time, ability, value, duration and recipient mask. Empty activation rows
remain visible in the raw counts. See [measured results](ACCURACY.md#simulator-comparisons).

Keep downloaded reports and the Chromium profile private. The comparison
output contains aggregate counts and limited mismatch examples. Record
the simulator build alongside any conclusions, and confirm mechanics
against game captures when available.
