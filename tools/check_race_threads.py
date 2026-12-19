"""Check ordered cross-race processing against the ordinary interactive worker."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


ROOT = Path(__file__).resolve().parents[1]


def wire(request):
    return json.dumps(request, separators=(",", ":")).encode() + b"\n"


def environment(threads, output="json", replay_worker=False):
    return dict(os.environ, GLOBALSIM_RACE_THREADS=str(threads), GLOBALSIM_OUTPUT=output,
                GLOBALSIM_REPLAY_WORKER=str(int(replay_worker)))


class RaceThreads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs = [json.loads((ROOT / "examples" / (name + ".jsonl")).read_bytes())
                     for name in ("global-race", "v77-race", "favourites", "race", "retail-race")]

    def check(self, packet, output="json", replay_worker=False):
        def run(count):
            return subprocess.run([ENGINE], input=packet, capture_output=True, check=True,
                                  timeout=90, env=environment(count, output, replay_worker)).stdout
        reference = run(1)
        self.assertTrue(reference)
        for count in (2, 4, 0):
            with self.subTest(threads=count, output=output, replay_worker=replay_worker):
                self.assertTrue(run(count) == reference, "Worker changed reply bytes or order")
        return reference

    def test_invalid_thread_count(self):
        for value in ("-1", "1.5", "257", ""):
            proc = subprocess.run([ENGINE], input=b"", capture_output=True, timeout=15,
                                  env=environment(value))
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"GLOBALSIM_RACE_THREADS", proc.stderr)

    def test_mixed_protocol(self):
        first, custom, different, *others = self.specs
        same = dict(first, omitFrames=True, includePopularity=True)
        altered = dict(custom, skillData={}, dataSignature="same", omitFrames=True)
        reversed_gates = dict(different, horses=different["horses"][::-1], retainAllFrames=True)
        many = dict(same, seeds=[12, 5, 12, "bad"], threads=2)
        inputs = [same, dict(custom, dataSignature="same"), same, altered, reversed_gates, many,
                  dict(first, omitFrames="bad"), *others, dict(custom, omitFrames=True), same]
        packet = b"  \r\n{bad\n" + b"".join(map(wire, inputs))
        lines = self.check(packet).splitlines()
        self.assertEqual(len(lines), len(inputs) + 4)
        self.assertIn("error", json.loads(lines[0]))
        self.assertNotIn("error", json.loads(lines[1]))
        self.assertEqual(lines[1], lines[-1])
        self.check(packet, "binary-v1")
        self.check(packet, replay_worker=True)

    def test_seed_batches_match_individual_requests(self):
        request = dict(self.specs[0], omitFrames=True)
        request.pop("seed", None)
        seeds = ["bad", -15, 5, -15, None, 2**32, 12]
        singles = b"".join(wire(dict(request, seed=seed)) for seed in seeds)
        for output in ("json", "binary-v1"):
            def run(packet):
                return subprocess.run([ENGINE], input=packet, capture_output=True, check=True,
                                      timeout=60, env=environment(1, output)).stdout

            expected = run(singles)
            if output == "json":
                rows = [json.loads(line) for line in expected.splitlines()]
                self.assertIn("error", rows[0])
                self.assertEqual(rows[1]["seed"], -15)
                self.assertEqual(rows[1], rows[3])
            for workers in (1, 3):
                with self.subTest(output=output, workers=workers):
                    batch = dict(request, seeds=seeds, threads=workers)
                    self.assertTrue(run(wire(batch)) == expected)
                    self.assertTrue(run(wire(dict(batch, seed=None))) == expected)

    def test_benchmark_measures_complete_passes_after_warmup(self):
        first, _, other, *_ = self.specs
        fields = [dict(spec, retainAllFrames=False, omitFrames=True) for spec in (first, other)]
        trial = fields + [dict(fields[0], seed=fields[0]["seed"] + 1)]
        expected = subprocess.check_output([ENGINE], input=b"".join(map(wire, trial)),
                                           timeout=60, env=environment(1))
        replies = expected.splitlines(keepends=True)
        self.assertEqual(len(replies), 3)
        hashes = "".join(hashlib.sha256(line).hexdigest() for line in replies)
        digest = hashlib.sha256((hashes * 2).encode()).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            inputs = Path(directory) / "fields.jsonl"
            report = Path(directory) / "report.json"
            inputs.write_bytes(b"".join(map(wire, fields)))
            # The benchmark must override the caller's worker and output settings.
            raw = subprocess.check_output([
                sys.executable, ROOT / "tools/benchmark.py", "--inputs", inputs,
                "--engine", ENGINE, "--baseline", ENGINE, "--report", report,
                "--warmup", "1", "--requests", "3", "--repeats", "2",
            ], env=environment("invalid", "binary-v1", True), timeout=60)
            data = json.loads(report.read_bytes())
        self.assertEqual(data, json.loads(raw))
        self.assertEqual(data["identical_outputs"], 6)
        for name in ("engine", "baseline"):
            self.assertEqual(data[name]["reply_sequence_sha256"], digest)
            self.assertEqual(len(data[name]["trial_ms"]), 2)

    def test_startup_benchmark_uses_the_same_seed_sequence(self):
        raw = subprocess.check_output([
            sys.executable, ROOT / "tools/benchmark.py", "--engine", ENGINE,
            "--inputs", ROOT / "examples/global-race.jsonl", "--requests", "3",
            "--repeats", "2", "--compare-startup",
        ], env=environment("invalid", "binary-v1", True), timeout=60)
        data = json.loads(raw)
        self.assertEqual(data["identical_outputs"], 6)
        self.assertEqual(data["input_races"], 3)
        for mode in ("fresh", "persistent"):
            self.assertEqual(len(data[mode]["trial_ms"]), 2)
        self.assertEqual(data["fresh"]["launches"], 6)
        self.assertEqual(data["persistent"]["launches"], 2)
        self.assertEqual(data["fresh"]["reply_sequence_sha256"],
                         data["persistent"]["reply_sequence_sha256"])

    def test_can_read_first_reply_before_eof(self):
        child = subprocess.Popen([ENGINE], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, env=environment(4))
        timer = threading.Timer(20, child.kill)
        timer.start()
        try:
            with child:
                for i in range(3):
                    child.stdin.write(wire(dict(self.specs[0], omitFrames=True, seed=120 + i)))
                    child.stdin.flush()
                    row = json.loads(child.stdout.readline())
                    self.assertEqual(row["seed"], 120 + i)
                stdout, stderr = child.communicate(timeout=15)
                self.assertEqual(child.returncode, 0, stderr)
                self.assertEqual(stdout, b"")
        finally:
            timer.cancel()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True, type=Path)
    args, rest = parser.parse_known_args()
    ENGINE = args.engine.resolve()
    unittest.main(argv=[__file__, *rest])
