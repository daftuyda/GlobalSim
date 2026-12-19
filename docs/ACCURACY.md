# Accuracy and coverage

GlobalSim is an unofficial implementation of Umamusume race mechanics.
Official race captures are its primary accuracy reference. Validation measures
agreement with recorded observations in specific configurations; GlobalSim does
not claim universal 1:1 equivalence or parity with every official race.

## Validated configuration

The following historical measurements apply to the v77 build using the runtime
settings and skill data supplied by the [v77 example](../examples/v77-race.jsonl).
Different input data, runtime settings or optional Cargo features can change
results.

| Check | Recorded result |
|---|---:|
| Official practice corpus | 696,777 / 696,778 races match all checked observations |
| Observed corpus agreement | 99.99986% |
| Included official regression fixtures | 84 / 84 pass |
| Rust unit tests | 167 / 167 pass |
| Python validation tests | 39 / 39 pass |

The corpus measurement covers the frozen 28 October 2026 inventory, audited on
1 November. It is a validation snapshot, not a live count of collected races.
The fixture and unit-test results cover smaller, distinct checks; they are not
additional races to add to the corpus total. The corpus result includes an
unresolved mismatch.

## Global skill checks

On 18 December 2026 UTC, a release worker with the Global definitions passed
the 84 included strict regression fixtures. The larger historical corpus
above has not been rerun with this table. The current
[skill probe suite](../tools/check_global_skills.py) exercised every
Global evolution at least once across 49,000 locally seeded races. This
tests activation coverage and local invariants. It cannot establish the
correctness of every trigger, duration, target or random draw.

### Estimating popularity

We withheld every supplied popularity rank. The Long Shot column checks
eligibility at rank four or worse, including runners who lack the skill.
These captures predate the new skill definitions.

| Saved fields | Correct favourite | Correct favourite strategy | Correct Long Shot eligibility | Exact runner rank |
|---|---:|---:|---:|---:|
| 959 practice lineups | 959 / 959 | 959 / 959 | 12,979 / 12,979 | 12,979 / 12,979 |
| Separate practice check | 103 / 103 | 103 / 103 | 1,526 / 1,526 | 1,526 / 1,526 |
| Final independent check | 135 / 135 | 135 / 135 | 1,967 / 1,967 | 1,967 / 1,967 |
| 10,000 practice races | 10,000 / 10,000 | 10,000 / 10,000 | 140,769 / 140,769 | 140,769 / 140,769 |
| Distinct subset of the 10,000 | 694 / 694 | 694 / 694 | 9,693 / 9,693 | 9,693 / 9,693 |

The two October and November collections contain 10,000 practice races.
The 694-lineup subset excludes lineups seen in the original calibration
files and keeps the first occurrence of each remaining lineup. Identity
uses stats, mood, strategy, distance and surface aptitudes and learned
skill IDs, independent of gate order. The 959 exclude both the original
calibration and the 10,000-race set.

The previous estimator got 949 favourites and 12,669 individual ranks
right in those 959 lineups. We used these fields, supplementary exports
and part of the Career archive to refine the estimate. The separate 103
lineups were excluded from the fit. We inspected results from the other
collections during development. These scores describe the tested files.

Preserve the race grade when converting captures. Seven older examples
from one lineup lost their grade during a separate analysis. The worker
defaults to G1, so it included G1 Averseness. Restoring the recorded
grades (three G3 and four debut races) corrected all 15 affected ranks.
All 126 ranks and all 378 component marks matched the original files.

### Replaying the game with and without ranks

For the 959 fresh practice lineups, we decoded the original game replays
from build 1.35.2 and ran each recorded seed twice. With the recorded
ranks, GlobalSim reproduced all 12,979 start delays, finish times and places and all
144,084 activation events. For each event we compared the runner, skill
ID, detail branch and exact timestamp, preserving repeated events.
This check excludes frame data, event ordering within a timestamp and
effect targets. These captures predate Grand Masters and evolution skills.

The three replay differences came from the pre-race assessment of
skills with multiple restrictions. Solid Strike (202431) and Claw
Forward (202421) received credit for the runner's style despite the
distance. Maestro of the Mud (202341) received credit for the going on
wet turf. Race activation still requires the full condition.

These corrections restored two missing Long Shot bonuses, one of
which also enables Groundwork at the gate. They removed one extra
Target in Sight bonus by correcting the favourite's strategy.

With ranks hidden, the worker now matches all 959 races on every check.
The table counts a holder as correct if all activations matched, including
when the skill never fired.

| Skill | Holders | Activated in game | Correct with ranks | Correct with estimates |
|---|---:|---:|---:|---:|
| Long Shot ○ | 142 | 114 | 142 | 142 |
| Target in Sight ○ and ◎ | 243 | 114 | 243 | 243 |
| Rank-dependent uniques and inherited versions | 102 | 21 | 102 | 102 |
| Risk-Maker | 9 | 2 | 9 | 9 |
| Outer Post variants | 838 | 403 | 838 | 838 |
| Dirt Grade variants | 304 | 141 | 304 | 304 |

All nine Risk-Maker holders ranked fourth or worse. These replays cannot
check the top-three branch for that skill.

We checked 103 more practice lineups from build 1.35.2. The selection
excluded previously examined rosters and duplicate replays. Each field
had a rank-dependent skill, selected by learned ID before inspecting the
recorded results.

Both runs matched all 103 races, including 1,526 starts, finish times
and places and 17,308 activations. The sample included 44 Long Shot
holders, 49 Target in Sight holders, 36 holders of rank-dependent
uniques or inherited versions and five Risk-Maker holders. The updated
estimate matched all 1,526 ranks.

We separately checked the speed, stamina and power mark rankings from
the original game responses. All 38,937 marks in the 959 lineups and
all 4,578 in the additional 103 matched. The 10,000-race table above
measures rank and eligibility only.

After fixing the estimator we screened 23,516 more recorded practice
fields from eight dated collections. We excluded every lineup seen in
the earlier practice sets, repeated lineups and duplicate replays.
The 135 remaining lineups from build 1.35.2 matched with both supplied
and estimated popularity. They covered 1,967 starts, times, places and
ranks, 5,901 component marks and 22,011 activation events. Selection used
roster identity and replay checksums before running the worker.

To reproduce the check, use a private JSONL manifest with one `path` and
`sha256` for each observed practice capture. The [replay checker](../tools/check_favourite_replays.py)
uses the local decoder in `../UmamusumePS/tools`. Pass `--adapter` to
point it at another directory containing `compare_horseact.py`. It rejects
changed files, duplicate replays and unresolved input warnings.
To check marks, include the replay digest `replaySha256` and
`paddockMarks`, one triple of one-based ranks per runner in the same
order as the decoded field. The checker withholds these labels from
the engine.

```powershell
python tools/check_favourite_replays.py PRIVATE.jsonl --engine .\target\release\race_engine_rs_v2.exe --race-threads 0 --report .local\favourites.json
```

### Other race modes

We checked 705 more distinct HorseACT exports. They have no verified
game build or source label. We excluded one duplicate and kept these
files separate from the observed practice corpus. In the same archive,
another 34 room, 230 career and three practice fields had the older
local simulator's ranking pattern. Popularity followed raw speed and
the three marks followed raw speed, stamina and power. Those recordings
also had a different compression header. The 380 Heroes recordings used
the latter header with the first mark equal to popularity. We excluded
these sets, including their Grand Masters and evolution examples, from
game validation.

| Saved fields | Correct favourite | Favourite strategy | Long Shot eligibility | Exact runner rank |
|---|---:|---:|---:|---:|
| Career | 533 / 533 | 533 / 533 | 8,553 / 8,553 | 8,553 / 8,553 |
| Room match | 6 / 6 | 6 / 6 | 54 / 54 | 54 / 54 |
| All 705 exports | 705 / 705 | 705 / 705 | 10,417 / 10,419 | 10,416 / 10,419 |

The previous estimate produced one extra and one missing Long Shot
activation in Career. Both now match. With either source of ranks, the
worker matched all 188 Long Shot, 67 Target in Sight and 39 Paddock
Fright holders. None of the Paddock Fright holders was the favourite.

The three remaining individual rank differences came from one practice
race. Two runners crossed the Long Shot threshold, but neither changed
the skill events or finish. The checker also matched 31,243 of the
31,257 individual speed, stamina and power mark ranks. It counts marks
separately from overall popularity and replay agreement.

#### Unknown going at the paddock

All 14 mark differences occurred in four of the 15 Practice exports.
We tested the whole Practice group with `paddockGroundKnown: false`.
Withholding the going from paddock skills while keeping the recorded
race conditions reproduced all 441 mark ranks, 147 popularity ranks,
147 Long Shot eligibility decisions and 1,757 skill events. The changes
involved Firm Conditions, Wet Conditions and Muddy (202343).

The exports omit the original setup choice. The late draw is a
hypothesis. Applying it to the 959 verified lineups reduced correct
ranks from 12,979 to 12,386 and exact replays from 959 to 957. The
default remains `true`. Add `--check-paddock-ground` to a replay check
to see the separate `unknownPracticeGround` results for all Practice
races in that file. The checker keeps the primary totals unchanged.

#### Power checks

In 30 of these Champions Meeting recordings, Strong Steps and Solid
Steps had 57 holders. The mood-adjusted Power check matched 57 skill
tiers including inactivity. Raw Power alone matched 42. In four fields
below the threshold, including the Solid Steps bonus in the paddock
corrected three marks and reproduced all 108. Applying the same
paddock rule to Strong Steps and its evolution is an inference from
the shared condition and master data. The activation branches for
all three have synthetic boundary tests.

### Career seeds

With the original seeds, 675 of the 705 supplementary replays matched
all starts, finish times, places and skill events with either source of
ranks. The other 30 were Career races. Every start delay differed before
the first movement tick. In a separate build-labelled Career archive,
4,027 of 4,437 matched these checks with the exported seeds.

| Source | Races with all starts different | Other starts matched | Finish times and places matched | Skill events matched |
|---|---:|---:|---:|---:|
| Supplementary exports | 30 | 408 / 408 | 528 / 528 | 768 / 768 |
| Career archive, build 1.35.2 | 410 | 5,122 / 5,122 | 6,762 / 6,762 | 10,080 / 10,080 |

These rows use **recovered seeds**. The [recovery tool](../tools/career_seeds.py)
uses four recorded gate delays per race. It skips runners whose skills
can change the delay. It searches for one seed magnitude and draw offset
in the game's random sequence. The other starts, all finishes and all
skill events stay out of the search. Supplied and estimated ranks both
reproduced these outcomes. Across all 4,437 archived races, the estimator
identified all 4,437 favourites, 69,045 individual ranks and 207,135
component mark ranks.

The cause of the seed change remains unknown. The original game packets
we checked contained only the exported seed. Recovery requires a recorded
replay. The worker always uses the requested seed for a new simulation.

Use separate private manifests. A Career archive entry needs the file
`path`, its `sha256` and the decoded replay's `replaySha256`. Its capture
must include a game build, resource version and master checksum.
Unlabelled HorseACT exports need `path` and `sha256` only.

```powershell
python tools/check_favourite_replays.py SAVED.jsonl --unverified-horseact --recover-career-seeds --engine .\target\release\race_engine_rs_v2.exe --race-threads 0 --report .local\saved-check.json
python tools/check_favourite_replays.py CAREER.jsonl --career-archive --recover-career-seeds --engine .\target\release\race_engine_rs_v2.exe --race-threads 0 --report .local\career-check.json
```

The report retains the original results under `modes`. The separate
`careerSeedRecovery` section shows how many seeds the checker could
identify and how many replays matched. Add `--recovered-inputs` with a
new private JSONL path to save the inferred requests. The checker leaves
the source files unchanged.

### Simulator comparisons

The [uma.moe comparison](UMAMOE.md) ran 49 synthetic nine-runner fields
with 1,000 samples each on rust-v1.0.101. One control has a full export.
The other 48 have verified on-screen reports. The matching local sweep
uses independent samples. Both simulators activated all 238 Global
evolutions. Across 464 skill and runner pairs, the mean absolute rate
difference was 0.88 percentage points. The largest was 5.8 points for
Lyrical Journey (100571) on the sprint field. Both samples had 32 pairs
with no activations and no disagreements on whether a pair ever activated.

A second sweep ran 490,000 additional local races using 10,000 new seeds
per field. The same 48 site summaries cover 480,000 of these races.
The mean absolute gap fell to 0.75 percentage points. The largest gap
was 4.63 points for Give This Moment Everything on runner 2 of
`evo-10504-19` (46.3% on the site and 41.67% locally). There was one
disagreement over whether a skill ever activated. On `evo-long`,
Overwhelming Advance fired once in 10,000 races for runner 1 after
zero activations in both original samples. Replaying seed 118001492
on the site confirmed the activation at 2,635 m.

Each comparison screened 464 activation rates and 409 distinct runner
win rates with two-sided Fisher exact tests. None crossed the Bonferroni
threshold of 0.05 / 873. We checked the results independently with
SciPy. The two local samples share the same website observations.
The tests do not rule out differences, especially for rare events.

- **Grand Masters** matched all 54 displayed values at two decimal places.
  Each of the six IDs was tested with 0, 1, 5, 10, 18, 19, 20, 21 and 22
  other learned skills. In six separate single-race tests, caps of 19 and
  21 changed the predicted placements. Only 20 matched all six replays.
- **Favourites** matched all 45,000 passive checks across two repeated
  fields. Takin' Each Gamble activated for 893 of 3,000 top-three entries
  and 3,609 of 6,000 other entries. Risk-Maker recorded 875 of 3,000 and
  3,624 of 6,000 respectively. These rates support the 30% and 60% draws.
- **Individual replays** matched all 189 placements and all 21 winning
  elapsed times to the displayed millisecond. The first 12 cover the
  six caps, mixed skill types, both lotteries, Fully Focused, Mummy's
  Sweet Whispers and Cynical Charm. Seven more test rare activations
  and differences in sampled rates. The final two test Lyrical Journey
  and its inherited version. In each race the leader gap gave two
  runners different bonuses. For all nine additional races we also
  matched the activation distances, effects and durations at the
  precision shown in the site tooltips. These selected seeds test
  competing rules. They do not measure general accuracy.

Four full exports, including the 1,000-race control above, covered 2,021
races, all six Grand Masters IDs and nine Global evolution IDs. GlobalSim
reproduced 18,189 runner times and placements, 134,561 effect-bearing
activations and 164,677 effects, including values, durations and recipient
sets. The raw activation lists matched in 1,002 races. The site emitted
1,906 extra gate rows without effects. The comparison counts these
separately. The control produced 0.400 acceleration with no other learned
skill and 0.404 with either a unique or an inactive passive.

A separate archive from rust-v1.0.52 and rust-v1.0.54 covers 24,000
races with skills 200331, 200352 and 200382. All elapsed times matched
in 20,994 races, order in 21,714 and activation lists in 22,224. This
archive exercises older simulator versions and contains no Grand Masters
or evolution effects. Both sets of comparisons measure agreement with
another simulator. Only official captures test the game directly.

## What is compared

- **Results:** raw finish times, placements and exposed result fields.
- **Movement:** position, speed, stamina, lane and exposed state at recorded
  reference samples, including available post-finish observations.
- **Skills:** identities, activation branches, timing, ordering, durations and
  exposed recipient masks.
- **Competition events:** recorded event identities, times and stream order.
- **Output integrity:** valid identities, finite numbers, consistent structure
  and temporal ordering throughout the simulator's output.

Strict comparisons use the precision represented in each reference channel.
Official replay samples do not expose every simulation tick or hidden decision.
Running a full-frame local simulation does not fill gaps in the reference data.
An exposed visual skill mask also does not establish every secondary gameplay
recipient.

The corpus audit executed complete simulations. A previous strict result was
reused only when the capture, input and complete output were unchanged; new or
changed outputs received a fresh comparison. Complete-output equality establishes
repeatability, while comparison with official observations establishes agreement
on the recorded channels.

## Coverage and limitations

The corpus covers collected courses, runner builds and field sizes. It includes
cases used to develop corrections and is not an independent random sample of
every possible race. A high observed match rate does not guarantee an unseen
configuration will match.

Nonzero team-rank bonuses have targeted implementation tests and limited official
capture coverage. Optional later stamina mechanics and some Conserve Power
fallback paths contain approximations. Custom oversized fields are outside the
documented official validation scope.

Third-party simulators provide useful comparison data but are not authoritative
references. Their agreement is reported separately, and a conflict with official
captures must not be treated as an improvement to official accuracy. Optional
[comparison features](EXPERIMENTAL.md) can change established behavior and have
separate validation requirements.

## Reproducing checks

The repository includes regression fixtures, strict comparison tools and
repeatability checks for the worker and prepared API. See [Testing](TESTING.md)
for commands and [the mechanics reference](RACE-MECHANICS.md) for the modeled
calculations and precision rules.

Behavior changes require comparisons against the same inputs, data and reference
observations. Missing coverage is not a pass, and an unchanged failing result
remains a failure. Targeted tests should be followed by a broader regression run
before claiming an accuracy improvement.
