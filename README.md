# GlobalSim

### High-fidelity race simulation for Umamusume Global

**Version 78**

GlobalSim is a fast, detailed race simulation engine written in Rust. It models
runner attributes, course geometry, positioning, skill activation, stamina and
the final sprint to produce reproducible races from seeded inputs.

Designed for race analysis, strategy exploration and Monte Carlo workloads,
GlobalSim offers complete movement replays, race events and finishing results
through a persistent worker or a prepared library API.

## Race mechanics

- **Runner attributes:** speed, stamina, power, guts, wisdom, mood and aptitudes.
- **Course physics:** distance, surface, ground conditions, slopes, corners and track geometry.
- **Field interactions:** pacing, overtaking, lane selection, blocking and competition.
- **Stamina:** consumption, recovery, rushing, Conserve Power and last-spurt planning.
- **Skills:** activation conditions, timing, effect values, duration, cooldowns and recipients.
- **Replay output:** finish times, placements, movement frames, skills and competition events.

## Performance and fidelity

Prepared races reuse course, roster and skill setup across seeds. Persistent
workers support concurrent seed batches, full replays and results-only output.
Every seed receives independent mutable race and activation state.

The historical v77 benchmark used the embedded table in [v77-race.jsonl](examples/v77-race.jsonl). Its recorded results were

| Check | Result |
|---|---:|
| Active official practice captures | **696,777/696,778** matching recorded observations |
| Included official regression fixtures | **84/84** passing |
| Rust unit tests | **167/167** passing |
| Python validation tests | **39/39** passing |

The practice result covers the 28 October 2026 inventory and represents
**99.99986% observed agreement**. These results describe the tested
configurations and recorded observations.
GlobalSim is an unofficial implementation and does not claim universal 1:1
equivalence. [Accuracy and coverage](docs/ACCURACY.md) distinguishes official
captures, third-party comparisons and known limitations.
[Performance](docs/PERFORMANCE.md) reports measured latency and benchmark scope.

Official practice captures are the primary accuracy reference. Agreement with
another simulator is a separate comparison and does not establish official-game
accuracy.

## Getting started

Build with a Rust toolchain, Cargo, a native linker and a C compiler:

```sh
cargo build --release --locked
```

The default build uses mimalloc. Add `--no-default-features` to use the platform
allocator instead.

Run a Grand Masters field on Windows. The [Global example](examples/global-race.jsonl)
uses the bundled skill table and prints per-runner popularity and ability values.

```powershell
Get-Content examples/global-race.jsonl | .\target\release\race_engine_rs_v2.exe
```

On Linux or macOS:

```sh
./target/release/race_engine_rs_v2 < examples/global-race.jsonl > results.jsonl
```

The first three runners illustrate how a Grand Masters skill scales with
other learned skills. Edit the runners, course and seed as needed. Keep the
runtime switches and omit `skillData` to use the current Global definitions.
Supply each runner's recorded `popularity` when available. The engine estimates
missing ranks before it evaluates Long Shot and favourite-style skills.

Run [the favourite example](examples/favourites.jsonl) with the same worker
to see the rank boundary. Runner 9 is the favourite. Runners 1 through 6
activate Long Shot, runners 3, 6 and 9 activate Target in Sight, and only
runner 9 gets Paddock Fright. These runner numbers are one-based.
Use `results[].popularity` for the rank and `skillDetailEvents` for the
activations.

See [skill mechanics](docs/SKILLS.md), [accuracy and limits](docs/ACCURACY.md)
and [collecting and comparing uma.moe reports](docs/UMAMOE.md).

## Integration

The worker reads one race specification per line of JSON. For independent
lineups, set `GLOBALSIM_RACE_THREADS=0` and send multiple lines to one worker.
Replies stay in input order. For one lineup with many seeds, use a `seeds`
array and `"threads": 0`. Both settings use the available CPUs. Set
`"omitFrames": true` when you only need results and events.
On the i7-14700K, the release worker ran 1,000 results-only requests for
the Global example in 0.365 seconds with automatic race threading, down
from 4.027 seconds on one thread. See the [batch benchmark](docs/PERFORMANCE.md#independent-races)
and the [single-thread measurements](docs/PERFORMANCE.md#single-thread-measurements).

The [prepared Rust and C API](docs/IN-PROCESS.md) reuses race setup and exposes
numeric replay frames directly. A Python binding and a
[lossless binary worker interface](docs/BINARY-REPLAY.md) support analysis tools.
See the [input/output reference](docs/INTERFACE.md) for request fields and errors.

## Documentation

The v77 mechanics reference is available in [Markdown](docs/RACE-MECHANICS.md)
and [Word](docs/GlobalSim-Race-Mechanics-v77.docx). See the [skill guide](docs/SKILLS.md)
for v78 changes to evolutions, Grand Masters and favourites.

- [Race mathematics](docs/MATHEMATICS.md)
- [Positioning, movement and field mechanics](docs/FIELD-MECHANICS.md)
- [Skills and activation rules](docs/SKILLS.md)
- [Architecture and simulation order](docs/ARCHITECTURE.md)
- [Parameter reference](docs/PARAMETERS.md)
- [Source reference](docs/SOURCE-INDEX.md)
- [Performance and benchmarking](docs/PERFORMANCE.md)
- [Accuracy and coverage](docs/ACCURACY.md)
- [Testing](docs/TESTING.md)
- [Complete documentation index](docs/README.md)

## License

Copyright (C) 2026 Void (daftuyda) and GlobalSim contributors.

GlobalSim is free software licensed under the **GNU Affero General Public
License, version 3 only** (`AGPL-3.0-only`). You may redistribute and modify it
under those terms. It is provided without warranty.

See [LICENSE](LICENSE) for the full terms and [NOTICE](NOTICE) for attribution
and third-party notices. Distributed modified versions must preserve the required
notices and provide corresponding source under AGPLv3. Modified versions that
users interact with over a network must also offer those users their
corresponding source as required by section 13.
