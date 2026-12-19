# JSON-lines interface

JSON is the default output. The optional [binary replay interface](BINARY-REPLAY.md)
accepts the same requests and returns exact numeric frames with lower output cost.

The binary reads stdin until EOF and emits one compact JSON reply for each
nonempty input line, flushing after each reply. Multiline pretty-printed JSON
is not a request. No command-line mode flag is needed.

Use [global-race.jsonl](../examples/global-race.jsonl) for results and skill
events with the bundled `data/skill_data.json`. Omit `skillData` to use that
table. Supplying `skillData` replaces the whole table for the request.

The [v78 example](../examples/v78-race.jsonl) uses the same field with full
replay frames and embeds the v78 skill table. Its [settings](../examples/v78-settings.json)
include the SHA-256 of the release's skill file as `dataSignature`. The worker
echoes this field without verifying it. The [historical v77 example](../examples/v77-race.jsonl)
embeds `data/v70-skill-data.json`, which predates Grand Masters and evolutions.

## Required fields

| Field | Meaning |
|---|---|
| `seed` | Integer seed; reconstructed initialization requires signed 32-bit |
| `courseId` | Key in bundled `data/course_data.json` |
| `groundCondition` | Good, Yielding, Soft, Heavy |
| `weather` | Sunny, Cloudy, Rainy, Snowy |
| `season` | Spring, Summer, Autumn, Winter, Sakura |
| `horses` | Nonempty array of runner objects, in reproducible order |

Each runner requires numeric `speed`, `stamina`, `power`, `guts`, `wisdom`;
`strategy` (use canonical Nige, Senkou, Sasi, Oikomi, Oonige); and
`distanceAptitude`, `surfaceAptitude`, `strategyAptitude` (S through G).
Canonical strategy spelling matters for output metadata even where parsing
accepts aliases/case variants.

Optional runner fields include `mood` (default 0, normally -2 through +2),
`gateIndex` (default array index), `popularity` (0), `teamId` (0), `charaId` (0),
`fans` (0), `careerWins` (0), `teamRank` (0), and `skills` (empty).
Skills can be IDs or objects such as `{"skillId":"123456","level":1,"isUnique":false}`.
Use learned skill IDs, including inactive passives, the unique, inherited
skills and completed evolutions. Include only the learned version of each
upgrade. The engine takes the supplied loadout as given.

`popularity` is a one-based pre-race rank. A positive value is authoritative.
For missing or nonpositive values the engine estimates a field order, skips
ranks already supplied and uses gate order to break ties. If two supplied
runners both have rank one there is no unambiguous favourite for the
strategy check. See [how ranks affect skills](SKILLS.md#favourites).

`teamRank` accepts nonnegative 32-bit integers.
Zero means no team bonus. The race bonus is +50 for ranks 1–5, +30 for 6–10,
+20 for 11–15, +10 for 16–20, and zero from 21 onward. It applies to each
base stat after overcap halving and before motivation, including skill-lottery
wisdom and team-stat skill values. Supply the captured rank rather than adding
the bonus to raw stats yourself. The separate `singleMode` bonus remains +400
at the adjusted-stat stage. Both JSON workers and the prepared API support ranks.
Nonzero ranks have synthetic regression coverage; official career capture
validation, including exact tier boundaries, remains outstanding.

## Optional request fields

| Field | Default / purpose |
|---|---|
| `time` | midday; also morning, evening, night, none |
| `grade` | g1; see `parse_grade` for supported names |
| `isDirtGrade` | Optional boolean override |
| `paddockGroundKnown` | true. Use false when the going is drawn after popularity is set. The race still uses `groundCondition` |
| `playerHorseIndex` | 0; integer within roster, controls player telemetry |
| `wisdomChecks` | true |
| `singleMode` | false; career adjusted-stat bonus |
| `skillData` | Replacement table in the same shape as bundled skill data |
| `dataSignature` | Echoed in output for caller bookkeeping |
| `includePopularity` | false. Add `popularity`, `popularityEstimated` and `estimatedMarkRanks` to each result |
| `includeSkillEffects` | false. Add `skillEffectEvents` with ability values at activation |
| `traceConservePower` | Optional boolean diagnostic timeline |
| `retainAllFrames` | false; true returns dense frames |
| `experimentalRetailInitialization` | false; reconstructed initialization |
| `experimentalRetailSections` | false; reconstructed sections, implies initialization |
| `experimentalRetailRuntime` | false; reconstructed whole runtime, implies initialization |
| `experimentalRetailStartup` | false; requires reconstructed runtime |
| `experimentalRetailGeometry` | false; requires reconstructed runtime and standard grid |
| `experimentalLaterStaminaMechanics` | false; enables additional approximate mechanics |
| `experimentalGrid` | Optional `{"columns":20,"rowSpacing":3.0}` for 21–120 runners |

Flags select simulation behavior. Geometry requires a
bundled geometry asset for that course. Oversized grids are custom behavior
with no official oversized-field benchmark. Defaults apply when a setting is omitted from the request.

## Independent race requests

Set `GLOBALSIM_RACE_THREADS` before starting the worker. The default is 1.
Use 0 for the available logical CPUs or an integer from 1 to 256. The worker
rejects other values on startup. This setting applies to the executable.

Send multiple JSON lines without waiting for a response to each line. Read
stdout while writing stdin. The worker returns one reply at a time in input
order, including errors. A client that sends one line and waits for the reply
can leave stdin open. It gains little from additional race threads.

Each worker thread keeps its own most recent setup. The threads share the
immutable bundled skill definitions. A request with `skillData` uses its
own definitions. The worker limits the number of queued requests. Large
full-frame responses can still use more memory as you add threads.

## Seed sampling

The worker accepts three sampling keys. They are removed before the request is
read as a race.

| Field | Default / purpose |
|---|---|
| `seeds` | Absent. A non-empty array: one reply per entry, in order, each identical to the request sent alone with that `seed` |
| `threads` | 1. Threads that share one `seeds` batch (1–256; 0 uses every core) |
| `omitFrames` | false. true omits `frames`, `finishFrames`, `rawFrameCount`, `framesDownsampled` and `gateFrameNeeded` and skips capturing them. Binary packets then carry zero frames |

A batch reply that fails, including a seed outside the retail 32-bit range, is
an `{"error":...}` reply in that seed's place, so a reader always receives one
reply per seed. A malformed sampling key returns one error reply. The worker
also keeps the most recent setup (the request minus `seed`) prepared once it
repeats, so lone requests that change only `seed` reuse it too. Every reply
matches the per-request path byte for byte.

A request with `seeds` uses its own `threads` setting. The main writer
emits the batch in place before it emits the next line's replies.
Each seed thread prepares a lineup once per batch and resets the
simulation state for every seed. When you send only seed batches,
leave `GLOBALSIM_RACE_THREADS` at 1.

## Reply

`results` retains runner-array identity and contains the finish/rank metadata;
`frames` contains time-indexed runner observations. `skillEvents`,
`skillDetailEvents`, `skillTargetEvents`, `additionalTargetEvents`,
`competitionEvents` and `conservePowerEvents` expose supported events.
`playerLastSpurtTime` and `playerHorseIndex` describe player telemetry.

With `includePopularity`, each `results` row gives the pre-race rank and
whether GlobalSim filled it in. `estimatedMarkRanks` contains three
one-based paddock ranks in speed, stamina and power order. These are
always estimates, even when the overall rank came from the caller.

Each optional `skillEffectEvents` entry names the caster by zero-based
`horseIndex` in request order. It includes numeric `skillId`, zero-based
`detailIndex` and `abilityIndex`, activation time `t` in seconds, numeric
ability `type`, caster `distance` in metres, scaled `value` and `duration` in seconds. A negative duration
keeps the permanent-effect sentinel. These are values at casting, before
recipient immunity or other recipient-specific handling. Match to
`skillTargetEvents` by caster, ID, detail and time to inspect recipients.
Both diagnostic options work with `omitFrames`.

Version fields describe output behavior. See [accuracy](ACCURACY.md) for
comparisons with official captures.
Consult the serialization block in [`lib.rs`](../src/lib.rs) for every field.

Normal output includes `framesDownsampled`, `gateFrameNeeded` and preserved
finish samples. Callers encoding replay data must not thin frames a second
time. Use `finishTimeRaw` for numerical comparisons where provided; rounded
display times and encoded scenario values are separate products.

`finishTimeRaw` is the interpolated elapsed crossing time. `finishTime` is the
enclosing simulation tick end. Neither field applies the `FinishTimeCoef`
parameter; consumers requiring a display-clock conversion must handle it
separately.

Recoverable parse/build errors return `{"error":"..."}` and processing
continues. The worker is **not a hardened validation boundary**: some invalid
inputs, such as an unknown course reaching `get_course`, can panic. Release
builds use panic=abort. Validate user inputs, bound request sizes, check process
exit and restart the worker when integrating it.
