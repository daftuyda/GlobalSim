"""Check complete-packet hashing, resource reuse and native error recovery.

Inputs are JSON-lines requests including skillData and equipped speed or
acceleration skills, so the changed-definition control affects an actual race.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys

from check_worker_parity import isolation_cases
from native_audit import NativeAuditRace
from validation_runner import Worker


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--library', type=Path, required=True)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    specs = [json.loads(line) for line in args.inputs.read_text(encoding='utf-8-sig').splitlines() if line.strip()]
    assert specs, 'Provide at least one race input'
    cases = [(f'input-{index}', spec) for index, spec in enumerate(specs)]
    cases.extend((name, spec) for name, spec in isolation_cases(specs) if name in (
        'isolation-base', 'changed-data-same-signature', 'restored-data',
        'signature-only-change', 'reordered-runners'))
    checks = []
    with Worker([str(args.baseline.resolve())], sys.stderr) as worker, NativeAuditRace(args.library, specs[0]) as race:
        retained = []
        for dense in (False, True):
            hashes = {}
            for name, original in cases:
                spec = dict(original, retainAllFrames=dense)
                raw = json.dumps(spec, separators=(',', ':')).encode()
                race.prepare(raw)
                for seed in (spec['seed'], int(spec['seed']) ^ 7919, spec['seed']):
                    request = dict(spec, seed=seed)
                    expected = worker.exchange((json.dumps(request, separators=(',', ':'))+'\n').encode())
                    digest = hashlib.sha256(expected).digest()
                    assert race.run_digest(seed, digest) == (digest, len(expected), None)
                    assert race.run_digest(seed) == (digest, len(expected), None)
                    assert race.run_digest(seed, digest, capture=True) == (digest, len(expected), expected)
                    different = bytes([digest[0] ^ 1]) + digest[1:]
                    actual, size, packet = race.run_digest(seed, different)
                    assert (actual, size, packet) == (digest, len(expected), expected)
                    retained.append((packet, digest))
                    checks.append(dict(case=name, seed=seed, allFrames=dense, sha256=digest.hex()))
                hashes[name] = digest
            assert hashes['changed-data-same-signature'] != hashes['isolation-base'], 'Choose inputs where changed skills affect the race'
            assert hashes['restored-data'] == hashes['isolation-base']
        for packet, digest in retained:
            assert hashlib.sha256(packet).digest() == digest
        seed = specs[0]['seed']
        for expected in (b'', b'x'*31, '0'*64):
            try:
                race.run_digest(seed, expected)
            except ValueError:
                pass
            else:
                raise AssertionError('Invalid digest accepted')
        for raw in (b'{', b'\xff', b'{"skillData":null}', b'{}'):
            try:
                race.prepare(raw)
            except ValueError:
                pass
            else:
                raise AssertionError('Invalid preparation accepted')
            assert race._lib.globalsim_size(race._handle) == 0
            try:
                race.run_digest(seed)
            except ValueError:
                pass
            else:
                raise AssertionError('Failed preparation retained its previous race')
            race.prepare(specs[0])
            expected = worker.exchange((json.dumps(specs[0], separators=(',', ':'))+'\n').encode())
            assert race.run_digest(seed, capture=True)[2] == expected
        with ThreadPoolExecutor(1) as pool:
            try:
                pool.submit(race.run_digest, seed).result()
            except RuntimeError as error:
                assert 'creating thread' in str(error)
            else:
                raise AssertionError('Cross-thread handle accepted')
    try:
        race.run_digest(seed)
    except RuntimeError as error:
        assert 'closed' in str(error)
    else:
        raise AssertionError('Closed handle accepted')
    report = dict(passed=True, checkedRaces=len(checks), comparisons=checks,
        librarySha256=hashlib.sha256(args.library.read_bytes()).hexdigest(),
        baselineSha256=hashlib.sha256(args.baseline.read_bytes()).hexdigest(),
        inputsSha256=hashlib.sha256(args.inputs.read_bytes()).hexdigest(),
        ownedPacketsSurviveReprepare=True, invalidPreparationsRecover=True,
        rejectsCrossThreadAndClosedHandles=True)
    text = json.dumps(report, indent=2)+'\n'
    if args.report:
        args.report.write_text(text, encoding='utf-8')
    print(text, end='')


if __name__ == '__main__':
    main()
