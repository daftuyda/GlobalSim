"""Benchmark an ordered JSONL stream, including process startup, pipes and reply hashing.

Each trial sends the same input bytes. A separate untimed reference validates
every reply. A change in any byte, the reply count or the order fails the run.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import time

from replay_protocol import decode, read_wire


def workload(paths, requests, omit_frames):
    rows = [json.loads(line) for path in paths
            for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if not rows or any("seeds" in r or type(r.get("seed")) is not int for r in rows):
        raise ValueError("Provide one race with an integer seed per line")
    return [encode_request(row, omit_frames) for row in cycle_fields(rows, requests)]


def cycle_fields(rows, requests):
    """Repeat lineups with a different seed on each pass, in input order."""
    for i in range(requests or len(rows)):
        lap, index = divmod(i, len(rows))
        row = rows[index].copy()
        if lap:
            row["seed"] = (row["seed"] + lap) & 0x7fffffff
        yield row


def encode_request(row, omit_frames):
    if omit_frames:
        row["omitFrames"] = True
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


def run(exe, count, wires, output, validate=False):
    env = dict(os.environ, GLOBALSIM_RACE_THREADS=str(count), GLOBALSIM_OUTPUT=output,
               GLOBALSIM_REPLAY_WORKER="0")
    digest = hashlib.sha256()
    size = 0
    start = time.perf_counter()
    with subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as child:
        def send():
            with child.stdin:
                child.stdin.writelines(wires)

        # Read while writing. A replay can be larger than either pipe.
        with ThreadPoolExecutor(max_workers=1) as writer:
            done = writer.submit(send)
            try:
                for i in range(len(wires)):
                    data = read_wire(child.stdout) if output == "binary-v1" else child.stdout.readline()
                    if not data:
                        raise RuntimeError(f"Worker stopped before reply {i + 1}")
                    if validate:
                        result = decode(data).metadata if output == "binary-v1" else json.loads(data)
                        if "error" in result or "results" not in result:
                            raise ValueError(f"Invalid reply {i + 1} {result.get('error')}")
                    digest.update(data)
                    size += len(data)
                if child.stdout.read(1):
                    raise RuntimeError("Unexpected extra replies")
                done.result()
                if child.wait():
                    raise RuntimeError(f"Worker exited with {child.returncode}")
            finally:
                if child.poll() is None:
                    child.kill()
    return time.perf_counter() - start, digest.hexdigest(), size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help="Default is --engine with one race thread")
    parser.add_argument("--inputs", type=Path, required=True, action="append")
    parser.add_argument("--requests", type=int, help="Cycle through inputs with fresh seeds")
    parser.add_argument("--threads", nargs="+", type=int, default=[1, 0])
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--omit-frames", action="store_true", help="Force results only for all builds")
    parser.add_argument("--format", choices=("json", "binary-v1"), default="json")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.repeats < 1 or (args.requests is not None and args.requests < 1):
        parser.error("Use positive repetition and request counts")
    if not all(0 <= n <= 256 for n in args.threads):
        parser.error("Thread counts must be between 0 and 256")
    wires = workload(args.inputs, args.requests, args.omit_frames)
    engine = args.engine.resolve()
    baseline = (args.baseline or engine).resolve()
    _, expected, size = run(baseline, 1, wires, args.format, validate=True)
    trials = [("baseline", baseline, 1)]
    trials.extend((str(n), engine, n) for n in dict.fromkeys(args.threads)
                  if n != 1 or engine != baseline)
    samples = {name: [] for name, _, _ in trials}
    for iteration in range(args.repeats):
        for name, exe, count in (trials if iteration % 2 == 0 else trials[::-1]):
            elapsed, actual, length = run(exe, count, wires, args.format)
            if (actual, length) != (expected, size):
                raise RuntimeError(f"Different output for {name}, trial {iteration + 1}")
            samples[name].append(elapsed)
    reference = statistics.median(samples["baseline"])
    timings = {}
    for name, values in samples.items():
        median = statistics.median(values)
        timings[name] = dict(seconds=values, medianSeconds=median, speedup=reference / median,
                             racesPerSecond=len(wires) / median)
        print(f"{name:>8}  {median:.3f} s  {len(wires) / median:.1f} races/s  {reference / median:.2f}x")
    report = dict(scope=__doc__, format=args.format, requests=len(wires), logicalCpus=os.cpu_count(),
                  inputsSha256=hashlib.sha256(b"".join(wires)).hexdigest(),
                  engineSha256=hashlib.sha256(engine.read_bytes()).hexdigest(),
                  baselineSha256=hashlib.sha256(baseline.read_bytes()).hexdigest(),
                  replySha256=expected, replyBytes=size, timings=timings)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
