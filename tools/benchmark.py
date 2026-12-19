"""Time a single-threaded worker against a baseline or a fresh launch per race.

The client prepares JSON-lines inputs before timing. By default, it times
each request from write through reply and verifies replies afterwards.
--compare-startup also times process launch, exit and reply hashing.
Optional CPU pinning uses psutil.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import time

from benchmark_race_threads import cycle_fields


def make_wires(specs, requests, full_frames):
    if not specs or any(not isinstance(row, dict) or "seeds" in row for row in specs):
        raise ValueError("Provide one race per line without seed batches")
    if requests is not None and any(type(row.get("seed")) is not int for row in specs):
        raise ValueError("Cycling lineups requires an integer seed for each input")
    wires = []
    for row in cycle_fields(specs, requests):
        row["retainAllFrames"] = full_frames
        if full_frames:
            row.pop("omitFrames", None)
        wires.append(json.dumps(row, separators=(",", ":")).encode() + b"\n")
    return wires


def launch(engine):
    env = dict(os.environ, GLOBALSIM_RACE_THREADS="1", GLOBALSIM_REPLAY_WORKER="0", GLOBALSIM_OUTPUT="json")
    return subprocess.Popen([str(engine)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env)


def process_info(pid=None):
    try:
        import psutil
    except ImportError:
        raise RuntimeError("Install psutil to use --cpu") from None
    return psutil.Process(pid)


def measure(engines, wires, warmup, repeats, cpu=None):
    workers = {}
    elapsed = {name: [] for name in engines}
    hashes = {name: [] for name in engines}
    first = {}
    try:
        for name, engine in engines.items():
            worker = launch(engine.resolve())
            workers[name] = worker
            if cpu is not None:
                process = process_info(worker.pid)
                process.cpu_affinity([cpu])
                if process.cpu_affinity() != [cpu]:
                    raise RuntimeError(f"Could not pin {name} to CPU {cpu}")
        for index in range(warmup + repeats * len(wires)):
            # Start every measured pass at the first input, regardless of warmup count.
            wire = wires[(index if index < warmup else index - warmup) % len(wires)]
            # Alternate order to reduce bias from changing machine load.
            order = list(workers.items())
            if index % 2:
                order.reverse()
            for name, worker in order:
                start = time.perf_counter()
                worker.stdin.write(wire)
                worker.stdin.flush()
                reply = worker.stdout.readline()
                duration = (time.perf_counter() - start) * 1000
                if not reply:
                    raise RuntimeError(f"{name}: worker exited without a reply")
                decoded = json.loads(reply)
                if "error" in decoded:
                    raise RuntimeError(decoded["error"])
                first.setdefault(name, duration)
                if index >= warmup:
                    elapsed[name].append(duration)
                    hashes[name].append(hashlib.sha256(reply).hexdigest())
        for worker in workers.values():
            worker.stdin.close()
            if worker.wait(timeout=30) != 0:
                raise RuntimeError("Worker exited unsuccessfully")
    finally:
        for worker in workers.values():
            if worker.poll() is None:
                worker.kill()
                worker.wait()
            worker.stdout.close()
            if not worker.stdin.closed:
                worker.stdin.close()
    return {name: {
        "runs": len(times),
        "trial_ms": [sum(times[i:i + len(wires)]) for i in range(0, len(times), len(wires))],
        "reply_sequence_sha256": hashlib.sha256("".join(hashes[name]).encode()).hexdigest(),
        "first_request_ms": first[name],
        "mean_ms": statistics.mean(times),
        "median_ms": statistics.median(times),
        "p95_ms": sorted(times)[min(len(times)-1, int(len(times)*.95))],
        "races_per_second": 1000 / statistics.mean(times),
    } for name, times in elapsed.items()}, hashes


def measure_startup(engine, wires, repeats, cpu=None):
    """Compare process lifetimes on identical inputs, including startup and shutdown."""
    engine = engine.resolve()

    def run(batch, validate=False):
        with launch(engine) as worker:
            if validate and cpu is not None and process_info(worker.pid).cpu_affinity() != [cpu]:
                raise RuntimeError("Worker did not inherit CPU affinity")
            for wire in batch:
                worker.stdin.write(wire)
                worker.stdin.flush()
                reply = worker.stdout.readline()
                if not reply:
                    raise RuntimeError("Worker exited without a reply")
                if validate:
                    result = json.loads(reply)
                    if "error" in result:
                        raise RuntimeError(result["error"])
                yield hashlib.sha256(reply).hexdigest()
            worker.stdin.close()
            if worker.wait(timeout=30) or worker.stdout.read(1):
                raise RuntimeError("Worker failed or returned extra replies")

    # Pin the driver before creation so even a new worker starts on this CPU.
    if cpu is not None:
        process = process_info()
        original = process.cpu_affinity()
        process.cpu_affinity([cpu])
    try:
        reference = list(run(wires, validate=True))
        trials = {"fresh": [], "persistent": []}
        digests = {mode: hashlib.sha256() for mode in trials}
        for i in range(repeats):
            for mode in (reversed(trials) if i % 2 else trials):
                start = time.perf_counter()
                if mode == "fresh":
                    replies = [digest for wire in wires for digest in run([wire])]
                else:
                    replies = list(run(wires))
                trials[mode].append((time.perf_counter() - start) * 1000)
                digests[mode].update("".join(replies).encode())
                if replies != reference:
                    raise RuntimeError(f"{mode} output changed in trial {i + 1}")
    finally:
        if cpu is not None:
            process.cpu_affinity(original)
    report = {"engine_sha256": hashlib.sha256(engine.read_bytes()).hexdigest(),
              "identical_outputs": repeats * len(wires)}
    for mode, times in trials.items():
        report[mode] = {
            "trial_ms": times,
            "median_trial_ms": statistics.median(times),
            "launches": repeats * (len(wires) if mode == "fresh" else 1),
            "reply_sequence_sha256": digests[mode].hexdigest(),
        }
    report["median_trial_speedup"] = report["fresh"]["median_trial_ms"] / report["persistent"]["median_trial_ms"]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True, type=Path)
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--baseline", type=Path)
    comparison.add_argument("--compare-startup", action="store_true",
                            help="Time a new process per race versus one per pass, including launch and exit")
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--warmup", type=int, help="Untimed requests per persistent worker (default 5)")
    parser.add_argument("--full-frames", action="store_true")
    parser.add_argument("--requests", type=int, help="Cycle through inputs with new seeds within each pass")
    parser.add_argument("--cpu", type=int, help="Pin each worker to this logical CPU (requires psutil)")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.compare_startup and args.warmup:
        parser.error("--compare-startup measures from process launch, so it cannot warm up the worker")
    if args.warmup is None:
        args.warmup = 0 if args.compare_startup else 5
    if args.repeats < 1 or args.warmup < 0:
        parser.error("repeats must be positive and warmup nonnegative")
    if (args.requests is not None and args.requests < 1) or (args.cpu is not None and args.cpu < 0):
        parser.error("requests must be positive and cpu nonnegative")
    try:
        specs = [json.loads(line) for line in args.inputs.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        wires = make_wires(specs, args.requests, args.full_frames)
    except ValueError as exc:
        parser.error(str(exc))
    report = {"input_races": len(wires), "full_frames": args.full_frames, "cpu": args.cpu,
              "race_threads": 1, "warmup": args.warmup, "repeats": args.repeats,
              "input_sha256": hashlib.sha256(b"".join(wires)).hexdigest()}
    if args.compare_startup:
        report.update(measure_startup(args.engine, wires, args.repeats, args.cpu))
    else:
        engines = {"engine": args.engine}
        if args.baseline:
            engines["baseline"] = args.baseline
        timings, hashes = measure(engines, wires, args.warmup, args.repeats, args.cpu)
        for name, path in engines.items():
            timings[name]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            timings[name]["median_trial_ms"] = statistics.median(timings[name]["trial_ms"])
        report.update(timings)
        if args.baseline:
            expected, actual = hashes["baseline"], hashes["engine"]
            report["identical_outputs"] = sum(a == b for a, b in zip(expected, actual))
            if expected != actual:
                raise RuntimeError("Output changed relative to baseline")
            report["speedup"] = report["baseline"]["mean_ms"] / report["engine"]["mean_ms"]
            report["median_trial_speedup"] = report["baseline"]["median_trial_ms"] / report["engine"]["median_trial_ms"]
    text = json.dumps(report, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
