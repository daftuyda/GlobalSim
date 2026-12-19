# Performance

## Independent races

For many lineups, set `GLOBALSIM_RACE_THREADS=0` on one persistent worker
and send multiple JSON lines. Read replies concurrently as the worker
writes them in input order. The default is one race thread. A positive
number up to 256 sets a limit. Zero uses the available logical CPUs.

For repeated seeds on the same lineup, send a `seeds` array and set
`"threads": 0` on the request. The seed workers prepare the field once per
thread and reuse it across the batch. Set `"omitFrames": true` if you only
need results and events. A single race still follows the same sequence
of movement ticks, skill checks and random draws.

### Batch measurements

These release builds used Windows, an i7-14700K with 28 logical CPUs and
the default allocator. We used the same input bytes for each build,
including supplied ranks, with popularity diagnostics off. The client
timed startup, input transfer, simulation, encoding, reply transfer and
SHA-256 hashing. Each configuration ran five times in alternating
order. The table shows medians. Each run had to match the reference
reply count, byte length and digest.

| Workload | Earlier worker | Updated, 1 thread | Updated, auto | Speedup over earlier |
|---|---:|---:|---:|---:|
| 959 races, results and events | 9.851 s | 9.019 s | 0.998 s | 9.87x |
| 180 full replays, binary | 1.939 s | 1.801 s | 0.277 s | 7.00x |
| 180 full replays, JSON | 2.705 s | 2.428 s | 0.990 s | 2.73x |

The first workload used 959 distinct practice fields. The two replay
workloads used the same 180 inputs with all frames retained. Their larger
packets take more time to write and read. All speedups refer to total
batch time. They do not measure the latency of one isolated race.

To compare one thread against auto on your machine, run the following
from the repository root after building the release worker.

```powershell
python tools/benchmark_race_threads.py --engine .\target\release\race_engine_rs_v2.exe --inputs examples/global-race.jsonl --requests 1000 --threads 1 0 --repeats 5 --report target/race-threads.json
```

The example repeats one public lineup with 1,000 different seeds. On the
same release executable, the median fell from 4.027 s on one race thread
to 0.365 s with automatic threading (11.05x). The reply digests matched.
Use a file with one race per line to measure changing fields. Add
`--baseline path/to/earlier-worker` to time another build, or use
`--format binary-v1` and a full-frame input for replay throughput.
Compare builds with identical expected output. Changes to inferred ranks
can deliberately change skill triggers and finishing order.

### Compiler comparison

A second check used the same 959 fields and compared the earlier build,
the current release and a profile-guided build. The profile used 187
different training requests through the JSON, binary and native paths.
It used the portable Windows target and the same allocator. We rotated
the order of the five configurations across five trials, giving each
configuration one turn in each position.

| Configuration | Median | Throughput | Speedup over earlier |
|---|---:|---:|---:|
| Earlier, serial | 10.400 s | 92.2 races/s | 1.00x |
| Release, serial | 9.335 s | 102.7 races/s | 1.11x |
| Release, auto | 0.974 s | 984.5 races/s | 10.68x |
| Profile-guided, serial | 8.365 s | 114.6 races/s | 1.24x |
| Profile-guided, auto | 0.876 s | 1,095.1 races/s | 11.88x |

In this comparison, profile-guided optimisation improved throughput by
1.12x on a single thread and 1.11x with automatic race threading.
All configurations produced the same 43,936,064 bytes. The profile-guided
build also passed 84 regression fixtures, 294 native checks and all 1,197
[Practice replays](ACCURACY.md#estimating-popularity) with supplied and
estimated ranks.

### Comparing saved simulator reports

[The offline comparison](../tools/compare_umamoe.py) now sends a whole
panel to one persistent worker. Repeated gates and moods share a seed
batch. Different one-off lineups can run concurrently. The Python client
writes requests while it reads results, so neither pipe has to hold the
whole report.

With six threads, the median of three comparisons of one real 1,000-race
export fell from 3.172 s to 2.134 s (1.49x). Using the same nine runners
with 1,000 synthetic gate and mood combinations reduced the median from
38.191 s to 2.472 s (15.45x).

The earlier client launched a process for each gate and mood group,
which explains the larger gain for the varied inputs. Each report
matched its baseline SHA-256 digest. The varied inputs test throughput
only. The fixed panel came from a saved simulator export.

## Single-thread measurements

To measure one race at a time, the client keeps two workers open on the
same logical CPU and alternates which worker goes first. It waits for
each reply before sending the next request. Both workers run with
`GLOBALSIM_RACE_THREADS=1` and `GLOBALSIM_REPLAY_WORKER=0`.

These runs compare the worker just before the simulation changes with
the updated worker. Each pair used the same build settings. Each fixed
lineup ran over 2,000 m. The changing fields covered 105 courses and
9 to 18 runners. Only the nine-runner example is public.

The table gives milliseconds per race, calculated from the median of
five timed passes following five warmup requests per worker. Each pass
reused the same sequence of inputs. Timing includes worker parsing,
simulation, JSON output and pipe transfer. The client encoded requests
and checked replies outside the timed interval. All races used
`omitFrames` to return results and events.

| Workload | Build | Races per pass | Before | After | Speedup |
|---|---|---:|---:|---:|---:|
| Nine runners, varying seeds | Release | 1,000 | 7.50 ms | 6.20 ms | 1.21x |
| Nine runners, varying seeds | PGO | 1,000 | 6.34 ms | 5.26 ms | 1.20x |
| Eighteen runners, varying seeds | Release | 600 | 25.55 ms | 20.58 ms | 1.24x |
| Eighteen runners, varying seeds | PGO | 600 | 20.13 ms | 16.04 ms | 1.25x |
| Different fields | Release | 959 | 17.10 ms | 14.20 ms | 1.20x |
| Different fields | PGO | 959 | 16.18 ms | 13.52 ms | 1.20x |

The machine ran Windows on an Intel Core i7-14700K. Both workers used
logical CPU 12, Rust 1.97.1 and mimalloc. The two profile-guided builds
(PGO) trained on the same 187 requests through the JSON, binary and
native interfaces. Load varied on this machine. Compare each row with
its own baseline.

The earlier and updated workers returned identical bytes on all
25,590 measured comparisons. Repeating the exact same nine-runner
request, including its seed, gave 1.20x for release and
1.26x for PGO. All 1,500 extra comparisons matched. The
engine does not cache finished races.

A separate comparison measured the combined effect of the code changes
and switching from the earlier standard release to the new PGO worker.
On shorter sets, the speedups were 1.49x for 300 nine-runner races,
1.41x for 150 eighteen-runner races and 1.35x for 240 changing fields.
All 3,450 replies matched over five passes.

The worker reuses the parsed roster when its bytes match. It still creates
fresh mutable runners for every race. During a race the engine skips
inactive skill windows, reuses lane checks while their inputs are unchanged,
and updates positioning scores when the race phase changes. Every movement
tick still runs.

In a separate profile of the earlier worker on the changing fields,
the busiest routine, the pending skill scan, accounted for 6.7% of
16,161 samples inside the executable. Grouped by source file, lane
selection accounted for about 19%, the main race solver 18% and the
retail movement code 15%. These are estimates from instruction sampling.
A tenfold speedup would require cutting 90% of the time for a whole
request. The profile showed work spread across several parts of the
simulation.

### Prepared races

With all numeric replay frames retained, the prepared Rust API gave
1.20x for nine runners and 1.21x for eighteen. Each PGO build ran six
trials of 180 races after five warmups per trial. These longer blocks
were sensitive to system load. A follow-up compared the two native
libraries one call at a time on the same thread. Both fields used about
16% fewer thread cycles per race. All 1,200 binary replays matched byte
for byte, including their metadata and frames.

### Reproducing the comparisons

To measure the nine-runner example, save the earlier release worker, build
the new one and run this command from the repository root.

```powershell
python tools/benchmark.py --baseline .\earlier\race_engine_rs_v2.exe --engine .\target\release\race_engine_rs_v2.exe --inputs examples/global-race.jsonl --requests 1000 --repeats 5 --cpu 12 --report target/single-thread.json
```

Choose an available logical CPU. Pinning requires `psutil`, and omitting
`--cpu` leaves scheduling to the OS. To measure changing lineups, supply
one race per JSONL line and omit `--requests`. Using one line without
`--requests` repeats that exact seed. The benchmark reports hashes for the
binaries, inputs and ordered replies. It fails if any measured reply differs
from its baseline. `median_trial_speedup` divides the two median pass times.
`speedup` compares the means.

To compare launching a worker for every request with keeping it open,
run the same executable in both modes. The command includes process
startup, exit and reply hashing. It first validates the requests in an
untimed pass.

```powershell
python tools/benchmark.py --compare-startup --engine .\target\pgo\race_engine_rs_v2.exe --inputs examples/global-race.jsonl --requests 36 --repeats 6 --cpu 12 --report target/worker-startup.json
```

Using the updated PGO worker, the median of six 36-race trials fell
from 2.322 s to 0.216 s for one nine-runner lineup (10.74x) and from
2.132 s to 0.364 s for changing fields (5.86x). Windows process startup
times varied substantially. An earlier control that checked the replies
after timing measured 14.84x and 7.84x, respectively. These figures
apply to callers that launch the program for every race. A persistent
client already pays the launch cost only once.

For one race thread, leave `GLOBALSIM_RACE_THREADS` at its default of 1.
Keep stdin open, send a line and read its reply. Repeat for each field.
For a fixed lineup, a single [seed batch](INTERFACE.md#seed-sampling)
with `"threads": 1` also reuses the setup.

## Measured latency

The published v76 benchmark provides a release baseline. These figures have not
been remeasured for the current source revision.

| Workload | Binary worker | Prepared Rust: numeric replay | Prepared Rust: binary packet |
|---|---:|---:|---:|
| 9 runners, 1600 m | 4.619 ms | 3.890 ms | 3.836 ms |
| 12 runners, 1200 m | 5.356 ms | 4.524 ms | 4.690 ms |
| 18 runners, 1600 m | 10.681 ms | 8.988 ms | 9.154 ms |

Values are mean individual-race latencies with every replay frame retained.
The benchmark used Windows, an Intel Core i7-14700K, Rust 1.97.1, portable
profile-guided optimization (PGO) and the default mimalloc allocator. Trials ran
on logical CPU 2 at above-normal priority. GlobalSim does not set process
affinity or priority itself. An ordinary release build uses different compiler
settings from this PGO build.

Worker timing includes request transfer, parsing, simulation, binary encoding
and complete reply transfer. Client encoding and decoding are excluded. Each
workload cycles through 30 seeds for 240 measured requests after five warmups.

Prepared timing includes fresh seed state, simulation, owned results and
cleanup; binary mode also includes packet encoding. Input preparation and pipe
transfer are excluded. Each workload has four trials of 180 measured races,
with five warmups per trial. See the [prepared API](IN-PROCESS.md) for ownership
and integration details.

Hardware, system load, roster, course and equipped skills affect latency.
Measure parallel throughput and results-only requests separately from full
replay latency.

## Benchmark a local build

Run these commands from the repository root. The included example provides a
complete race request; use a representative JSONL workload for your application.

```sh
cargo build --release --locked
python tools/benchmark.py --engine target/release/race_engine_rs_v2.exe --inputs examples/v77-race.jsonl --full-frames --repeats 30
python tools/benchmark_replay.py --engine target/release/race_engine_rs_v2.exe --inputs examples/v77-race.jsonl --repeats 30 --report target/replay-benchmark.json
```

Omit `.exe` on Linux or macOS. The first benchmark measures JSON worker latency;
the second compares full-frame JSON and binary replies. Both accept
`--baseline path/to/engine` for a paired comparison with a separate build.

Measure prepared Rust calls with the included benchmark example:

```sh
cargo run --release --locked --example benchmark_prepared -- examples/v77-race.jsonl 6 numeric
cargo run --release --locked --example benchmark_prepared -- examples/v77-race.jsonl 6 binary
```

The repetition argument selects batches of 30 seeds, so `6` measures 180 races
after five warmups. Preparation time is reported separately. This example
accepts one race request; use input with `retainAllFrames: true` when measuring
full replays.

For independent worker throughput:

```sh
python tools/benchmark_throughput.py --engine target/release/race_engine_rs_v2.exe --inputs examples/v77-race.jsonl --workers 1 2 4 --report target/throughput.json
```

Keep inputs, runtime settings, output mode and build configuration consistent
when comparing measurements. [Testing](TESTING.md) covers correctness checks.

## Build and output options

The default `fast-alloc` feature enables mimalloc and requires a C toolchain.
Add `--no-default-features` to use the platform allocator. The
[allocator license](../licenses/mimalloc.txt) and
[binding license](../licenses/mimalloc-rust.txt) are included.

For profile-guided compilation of the worker and prepared library:

```sh
rustup component add llvm-tools-preview
python tools/build_pgo.py --inputs examples/v77-race.jsonl --features fast-alloc --train-binary --train-native --output target/pgo/race_engine_rs_v2.exe --library-output target/pgo/globalsim.dll --benchmark-output target/pgo/benchmark_prepared.exe
```

On Linux or macOS, omit `.exe` and use `libglobalsim.so` or `libglobalsim.dylib`
for the library output. Replace the example with representative courses,
rosters, skills and frame settings for production training; repeat `--inputs`
to combine files. `--train-native` exercises prepared calls three times per
input. Add `--native` only when deployment supports the build CPU's features.

JSON is the default worker output. Set `GLOBALSIM_OUTPUT=binary-v1` for the
[lossless binary protocol](BINARY-REPLAY.md). Set `GLOBALSIM_REPLAY_WORKER=1` to
overlap JSON encoding with simulation for eligible full-frame requests.
Prepared calls expose numeric results or explicitly selected serialization.

For one setup across seeds, send a worker request with `seeds` and optionally
`threads`; `omitFrames` selects results-only output. See
[seed sampling](INTERFACE.md#seed-sampling) for the request fields.
