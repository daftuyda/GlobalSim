"""Recheck a frozen validation pack using complete native-output fingerprints.

Every changed, previously failing or suspect case is sent to the pack's strict
validator. Original evidence is never overwritten. Each worker records its full
request order, including the input fingerprint before entering native code.
The bounded queue refills as batches finish. A stop-after-wave file stops new
submissions and lets already submitted batches finish.

The private dataset adapter supplies Pack and evaluate(pack, case, wire, packet).
Pack verifies its manifest, data, canonical input identities and comparator
dependencies; can_reuse permits only a previously verified pass with the same
complete packet digest and observation scope. Unknown or suspect observations
must not qualify. The adapter remains responsible for source-specific strict
comparisons; this runner does not widen their coverage or tolerances.
"""
import argparse
import atexit
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time


def sha_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def receipt(path):
    path = Path(path).resolve()
    return {'path': str(path), 'sha256': sha_file(path)}


def load_module(path, name):
    path = Path(path).resolve()
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2)+'\n', encoding='utf-8')


def continuous_results(pool, batches, capacity, timeout, stop_file):
    """Bound queued work; stop refilling on request/error and drain submitted work."""
    pending = {}
    inputs = iter(batches)
    stopped = False

    def refill():
        nonlocal stopped
        stopped = stopped or stop_file.exists()
        while not stopped and len(pending) < capacity:
            batch = next(inputs, None)
            if batch is None:
                break
            future = pool.submit(run_batch, batch)
            pending[future] = time.perf_counter()+timeout

    refill()
    while pending:
        now = time.perf_counter()
        if any(not future.done() and deadline <= now for future, deadline in pending.items()):
            raise TimeoutError('A submitted validation batch exceeded its deadline')
        remaining = max(0.0, min(pending.values())-now)
        done, _ = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
        if not done:
            raise TimeoutError('A submitted validation batch exceeded its deadline')
        for future in done:
            pending.pop(future)
            result = future.result()
            stopped = stopped or bool(result['counts'].get('errors'))
            yield result
        refill()


def initialize(config_path, config_sha):
    global CONFIG, ADAPTER, PACK, NATIVE, HANDLE, TEMPLATE, ORDINAL, HISTORY, CHAIN, ROWS, STATS, EVIDENCE, EVIDENCE_MODULE, DETAILS_SENT
    assert sha_file(config_path) == config_sha
    CONFIG = json.loads(Path(config_path).read_bytes())
    for key in tuple(os.environ):
        if key.startswith(('GLOBALSIM_', 'UMA_')):
            del os.environ[key]
    sys.path.insert(0, CONFIG['simTools'])
    for key in ('adapter', 'nativeAdapter', 'library', 'driver', 'evidenceAdapter'):
        item = CONFIG[key]
        assert sha_file(item['path']) == item['sha256'], key+' changed'
    assert sha_file(__file__) == CONFIG['driver']['sha256'], 'Executing driver differs from frozen copy'
    for item in CONFIG['bindings']:
        assert sha_file(item['path']) == item['sha256'], 'Native binding changed'
    ADAPTER = load_module(CONFIG['adapter']['path'], 'fast_pack_adapter')
    NATIVE = load_module(CONFIG['nativeAdapter']['path'], 'fast_native_adapter').NativeAuditRace
    PACK = ADAPTER.Pack(CONFIG['pack'], verified_manifest_sha=CONFIG['packManifestSha256'])
    HANDLE = TEMPLATE = EVIDENCE = None
    EVIDENCE_MODULE = load_module(CONFIG['evidenceAdapter']['path'], 'worker_evidence_adapter')
    ORDINAL = 0
    CHAIN = '0'*64
    directory = Path(CONFIG['output'])/'workers'
    HISTORY = (directory/f'{os.getpid()}-history.jsonl').open('x', encoding='utf-8', newline='\n')
    ROWS = (directory/f'{os.getpid()}-results.jsonl').open('x', encoding='utf-8', newline='\n')
    STATS = Counter()
    DETAILS_SENT = 0

    def close():
        if HANDLE is not None:
            HANDLE.close()
        PACK.close()
        if EVIDENCE is not None:
            EVIDENCE.close()
        HISTORY.close()
        ROWS.close()
    atexit.register(close)


def history(event):
    global CHAIN
    value = dict(event, pythonPid=os.getpid(), ordinal=ORDINAL, previousSha256=CHAIN)
    raw = json.dumps(value, separators=(',', ':')).encode()
    CHAIN = hashlib.sha256(raw).hexdigest()
    HISTORY.write(raw.decode()+'\n')
    # A native process crash must not erase the identity of its last request.
    HISTORY.flush()


def save_evidence(identity, wire, packet, row, *, error=False):
    global EVIDENCE
    root = Path(CONFIG['output'])/'changed'
    if CONFIG['evidenceFormat'] == 'bundle':
        if EVIDENCE is None:
            root.mkdir(exist_ok=True)
            EVIDENCE = EVIDENCE_MODULE.EvidenceWriter(root/f'{os.getpid()}.gsb')
        row['evidence'] = EVIDENCE.append(identity, wire, packet, row, error=error)
    else:
        folder = root/identity
        folder.mkdir(parents=True, exist_ok=error)
        if not (folder/'input.json.gz').exists():
            (folder/'input.json.gz').write_bytes(gzip.compress(wire, compresslevel=1, mtime=0))
        if packet is not None and not (folder/'actual.bin.gz').exists():
            (folder/'actual.bin.gz').write_bytes(gzip.compress(packet, compresslevel=1, mtime=0))
        dump(folder/('error.json' if error else 'comparison.json'), row)


def run_batch(identities):
    global HANDLE, TEMPLATE, ORDINAL, DETAILS_SENT
    counts = Counter()
    details = []
    details_total = 0
    timings = Counter()
    started = time.perf_counter()
    for identity in identities:
        tick = time.perf_counter()
        case = PACK.get_case(identity)
        assert case is not None, 'Unknown case'
        wire = PACK.wire(case)
        input_sha = hashlib.sha256(wire).hexdigest()
        assert input_sha == bytes(case['input_sha']).hex(), 'Canonical input identity differs'
        baseline = PACK.baseline(case)
        unvalidated = bool(baseline.get('baselineUnvalidated') or baseline.get('pendingAdditionalSurfaces'))
        key = case['template_sha']
        timings['inputSeconds'] += time.perf_counter()-tick
        ORDINAL += 1
        row = dict(case=identity, inputSha256=input_sha, seed=case['seed'],
                   templateSha256=bytes(key).hex(), workerPid=os.getpid(), workerOrdinal=ORDINAL,
                   knownSuspect=bool(case['suspect']), baselineUnvalidated=unvalidated)
        if 'source_id' in case.keys():
            row['sourceId'] = case['source_id']
        packet = None
        history(dict(row, phase='before'))
        try:
            if key != TEMPLATE:
                prepare_start = time.perf_counter()
                template, _ = PACK.template(key)
                if HANDLE is None:
                    HANDLE = NATIVE(CONFIG['library']['path'], template)
                else:
                    HANDLE.prepare(template)
                TEMPLATE = key
                timings['prepareSeconds'] += time.perf_counter()-prepare_start
                counts['preparations'] += 1
            before = time.perf_counter()
            expected = bytes(case['output_sha']) if case['output_sha'] is not None else None
            # Suspect and failed cases retain this execution's packet even when
            # its digest matches their historical output.
            force = CONFIG.get('forceStrict', False) or unvalidated or expected is None or not PACK.can_reuse(case, expected)
            actual, size, packet = HANDLE.run_digest(case['seed'], expected, capture=force)
            timings['nativeAndHashSeconds'] += time.perf_counter()-before
            row.update(outputSha256=actual.hex(), outputBytes=size, identicalOutput=actual == expected)
            counts['outputBytesHashed'] += size
            if not CONFIG.get('forceStrict', False) and not unvalidated and PACK.can_reuse(case, actual):
                row.update(passed=True, reusedStrictPass=True,
                           validationScope=baseline.get('observationScope', baseline.get('coverageStatus', 'bound-observations')))
                for name in ('reportExact', 'recordedFramesExact', 'supportedAnnotationsExact'):
                    if name in baseline:
                        row[name] = baseline[name]
                counts['reusedStrictPass'] += 1
            else:
                assert packet is not None, 'Strict comparison requires the same execution packet'
                before = time.perf_counter()
                validation = ADAPTER.evaluate(PACK, case, wire, packet)
                timings['strictComparisonSeconds'] += time.perf_counter()-before
                row.update(passed=bool(validation['passed']), reusedStrictPass=False,
                           validation=validation,
                           validationScope=validation.get('observationScope', validation.get('coverageStatus', 'bound-observations')))
                for name in ('reportExact', 'recordedFramesExact', 'supportedAnnotationsExact'):
                    if name in validation:
                        row[name] = validation[name]
                counts['freshStrictChecks'] += 1
                if not row['passed'] or row['knownSuspect'] or actual != expected:
                    save_evidence(identity, wire, packet, row)
            counts['identicalOutputs'] += actual == expected
            counts['passed'] += row['passed']
            counts['failed'] += not row['passed']
            counts['suspectCases'] += row['knownSuspect']
            counts['fixedPriorFailure'] += not unvalidated and not bool(case['passed']) and row['passed']
            counts['regressedPriorPass'] += not unvalidated and bool(case['passed']) and not row['passed']
            counts['newlyValidatedPass'] += unvalidated and row['passed']
            counts['newlyObservedFailure'] += unvalidated and not row['passed']
        except Exception as error:
            row.update(passed=False, error=type(error).__name__+': '+str(error))
            save_evidence(identity, wire, packet, row, error=True)
            counts['errors'] += 1
        row['seconds'] = time.perf_counter()-tick
        counts['cases'] += 1
        history(dict(row, phase='after'))
        ROWS.write(json.dumps(row, separators=(',', ':'))+'\n')
        if not row['passed'] or row['knownSuspect']:
            details_total += 1
            # Bound diagnostic transfers over this worker's entire lifetime.
            # Full rows and evidence above are never sampled.
            if DETAILS_SENT < CONFIG['summaryDetailLimit']:
                details.append(row)
                DETAILS_SENT += 1
        if 'error' in row:
            break
    ROWS.flush()
    return dict(counts=dict(counts), timings=dict(timings), details=details, detailsTotal=details_total,
                workerPid=os.getpid(), lastOrdinal=ORDINAL, historyChain=CHAIN,
                wallSeconds=time.perf_counter()-started)


def main():
    if not __debug__:
        raise SystemExit('Validation requires Python assertions; do not use -O.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pack', type=Path, required=True)
    parser.add_argument('--adapter', type=Path, required=True)
    parser.add_argument('--library', type=Path, required=True)
    parser.add_argument('--native-adapter', type=Path, default=Path(__file__).with_name('native_audit.py'))
    parser.add_argument('--evidence-adapter', type=Path, default=Path(__file__).with_name('audit_evidence.py'))
    parser.add_argument('--evidence-format', choices=('bundle', 'files'), default='bundle')
    parser.add_argument('--sim-tools', type=Path, default=Path(__file__).parent)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=20)
    parser.add_argument('--batch-size', type=int, default=128)
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--summary-detail-limit', type=int, default=100,
        help='Maximum failure/suspect samples in summary.json; full result rows and evidence are always retained (0 disables samples)')
    parser.add_argument('--wave-timeout', type=int, default=180,
        help='Maximum seconds from batch submission to completion, including queue time')
    parser.add_argument('--force-strict', action='store_true', help='Compare every output with recorded observations, even when its complete packet is unchanged')
    args = parser.parse_args()
    assert 0 < args.workers <= 60 and args.batch_size > 0 and args.limit >= 0
    assert args.wave_timeout > 0, 'Batch timeout must be positive'
    assert args.summary_detail_limit >= 0, 'Summary detail limit must not be negative'
    started = time.perf_counter()
    adapter = load_module(args.adapter, 'coordinator_pack_adapter')
    with adapter.Pack(args.pack) as pack:
        membership = hashlib.sha256()
        selected_ids = set()
        batches = []
        current = []
        total = 0
        # Materialize only identifiers, not input blobs or decoded references.
        for case in pack.iter_cases(order='template'):
            if args.limit and total == args.limit:
                break
            identity = bytes(case['replay']).hex()
            assert identity not in selected_ids, 'Duplicate selected case'
            selected_ids.add(identity)
            membership.update(bytes(case['replay']))
            current.append(identity)
            total += 1
            if len(current) == args.batch_size:
                batches.append(current)
                current = []
        if current:
            batches.append(current)
        assert total
        args.output.mkdir(parents=True, exist_ok=False)
        (args.output/'workers').mkdir()
        (args.output/'reproduction').mkdir()
        frozen_driver = args.output/'reproduction'/Path(__file__).name
        frozen_driver.write_bytes(Path(__file__).read_bytes())
        frozen_evidence = args.output/'reproduction'/'audit_evidence.py'
        frozen_evidence.write_bytes(args.evidence_adapter.read_bytes())
        config = dict(createdUtc=datetime.now(timezone.utc).isoformat(),
            pack=str(args.pack.resolve()), packManifestSha256=pack.manifest_sha,
            selected=total, selectedMembershipSha256=membership.hexdigest(),
            adapter=receipt(args.adapter), nativeAdapter=receipt(args.native_adapter),
            library=receipt(args.library), driver=receipt(frozen_driver),
            evidenceAdapter=receipt(frozen_evidence), evidenceFormat=args.evidence_format,
            simTools=str(args.sim_tools.resolve()), output=str(args.output.resolve()),
            workers=args.workers, batchSize=args.batch_size, limit=args.limit,
            summaryDetailLimit=args.summary_detail_limit,
            forceStrict=args.force_strict, waveTimeout=args.wave_timeout,
            scheduler='bounded-continuous', maximumPendingBatches=args.workers*2,
            python=dict(executable=receipt(sys.executable), version=sys.version),
            bindings=[receipt(args.sim_tools/name) for name in ('native_engine.py', 'replay_protocol.py')])
        dump(args.output/'config.json', config)
        config_sha = sha_file(args.output/'config.json')
        setup_seconds = time.perf_counter()-started
        counts, timings = Counter(), Counter()
        details, worker_tails = [], {}
        details_total = 0
        run_start = time.perf_counter()
        pool = ProcessPoolExecutor(args.workers, initializer=initialize,
            initargs=(str(args.output/'config.json'), config_sha))
        crashed = False
        try:
            last_progress = run_start
            for result in continuous_results(pool, batches, args.workers*2, args.wave_timeout,
                                             args.output/'stop-after-wave'):
                counts.update(result['counts'])
                timings.update(result['timings'])
                details_total += result['detailsTotal']
                remaining_details = args.summary_detail_limit-len(details)
                details.extend(result['details'][:remaining_details])
                pid = str(result['workerPid'])
                if result['lastOrdinal'] > worker_tails.get(pid, {}).get('lastOrdinal', 0):
                    worker_tails[pid] = {k: result[k] for k in ('lastOrdinal', 'historyChain')}
                now = time.perf_counter()
                if now-last_progress >= 5 or counts['cases'] == total:
                    elapsed = now-run_start
                    progress = dict(selected=total, counts=dict(counts), seconds=elapsed,
                                    racesPerSecond=counts['cases']/elapsed)
                    dump(args.output/'progress.json', progress)
                    print(json.dumps(progress), flush=True)
                    last_progress = now
        except BaseException as error:
            crashed = True
            dump(args.output/'interrupted.json', dict(error=type(error).__name__+': '+str(error),
                counts=dict(counts), configSha256=config_sha,
                note='Incomplete audit. Per-worker before/after records identify the native requests in flight; retain this directory.'))
            # Process isolation preserves evidence if native code aborts/hangs.
            for process in list((getattr(pool, '_processes', None) or {}).values()):
                process.terminate()
            raise
        finally:
            pool.shutdown(wait=not crashed, cancel_futures=crashed)
        run_seconds = time.perf_counter()-run_start
        # Re-verify both executable dependencies and the immutable pack after
        # the run. No original capture file is needed for unchanged cases.
        assert sha_file(pack.manifest_path) == config['packManifestSha256'], 'Pack manifest changed during run'
        assert sha_file(args.output/'config.json') == config_sha, 'Run config changed during run'
        pack.verify()
        for item in [config[k] for k in ('adapter', 'nativeAdapter', 'library', 'driver', 'evidenceAdapter')]+config['bindings']:
            assert sha_file(item['path']) == item['sha256'], 'Dependency changed during run'
        artifacts = [receipt(path) for path in sorted((args.output/'workers').glob('*.jsonl'))]
        evidence_records = {}
        if args.evidence_format == 'bundle':
            evidence_module = load_module(config['evidenceAdapter']['path'], 'coordinator_evidence_adapter')
            changed_paths = sorted((args.output/'changed').glob('*.gsb'))
            for path in changed_paths:
                for header, files, locator in evidence_module.EvidenceReader(path):
                    identity = header['case']
                    assert identity not in evidence_records, 'Duplicate retained evidence case'
                    evidence_records[identity] = locator
        else:
            changed_paths = [path for path in sorted((args.output/'changed').glob('*/*')) if path.is_file()]
        changed_artifacts = [receipt(path) for path in changed_paths]
        actual_ids = set()
        result_evidence = {}
        result_details_total = 0
        sampled_details = {row['case']: json.dumps(row, sort_keys=True, separators=(',', ':')) for row in details}
        assert len(sampled_details) == len(details), 'Duplicate summary sample'
        for path in sorted((args.output/'workers').glob('*-results.jsonl')):
            with path.open('rb') as stream:
                for raw in stream:
                    assert raw.endswith(b'\n'), 'Partial result record'
                    result = json.loads(raw)
                    assert result['case'] in selected_ids and result['case'] not in actual_ids
                    actual_ids.add(result['case'])
                    result_details_total += not result['passed'] or result['knownSuspect']
                    if result['case'] in sampled_details:
                        assert not result['passed'] or result['knownSuspect'], 'Summary sample is not a failure or suspect'
                        assert json.dumps(result, sort_keys=True, separators=(',', ':')) == sampled_details[result['case']], 'Summary sample differs from its full result'
                    if 'evidence' in result:
                        result_evidence[result['case']] = result['evidence']
        assert len(actual_ids) == counts['cases']
        assert result_details_total == details_total, 'Full diagnostic case count differs'
        assert sampled_details.keys() <= actual_ids
        assert len(details) == min(args.summary_detail_limit, details_total), 'Summary sample count differs'
        assert result_evidence == evidence_records, 'Worker evidence locators differ from checked bundles'
        history_cases = set()
        for path in sorted((args.output/'workers').glob('*-history.jsonl')):
            chain, ordinal, pending = '0'*64, 0, None
            with path.open('rb') as stream:
                for raw in stream:
                    assert raw.endswith(b'\n'), 'Partial worker history'
                    entry = json.loads(raw)
                    assert entry['previousSha256'] == chain, 'Worker history chain changed'
                    chain = hashlib.sha256(raw[:-1]).hexdigest()
                    if entry['phase'] == 'before':
                        assert pending is None and entry['ordinal'] == ordinal+1
                        pending = entry
                    else:
                        assert pending is not None and entry['phase'] == 'after'
                        assert (entry['ordinal'],entry['case'],entry['inputSha256']) == (pending['ordinal'],pending['case'],pending['inputSha256'])
                        ordinal = entry['ordinal']
                        assert entry['case'] not in history_cases
                        history_cases.add(entry['case'])
                        pending = None
            assert pending is None
            pid = path.name.split('-')[0]
            tail = worker_tails.get(pid)
            if ordinal:
                assert tail == {'lastOrdinal': ordinal, 'historyChain': chain}
            else:
                assert tail is None and chain == '0'*64
        assert history_cases == actual_ids
        complete_membership = actual_ids == selected_ids
        summary = dict(complete=counts['cases'] == total and not counts['errors'], selected=total,
            counts=dict(counts), workerStageWallSeconds=dict(timings), details=details,
            detailsTotal=details_total, detailsIncluded=len(details), detailsTruncated=len(details) < details_total,
            summaryDetailLimit=args.summary_detail_limit,
            fullResultArtifacts=[item for item in artifacts if item['path'].endswith('-results.jsonl')],
            setupSeconds=setup_seconds, runSeconds=run_seconds, totalSeconds=time.perf_counter()-started,
            racesPerSecond=counts['cases']/run_seconds, configSha256=config_sha,
            workerTails=worker_tails, workerArtifacts=artifacts, changedArtifacts=changed_artifacts,
            forceStrict=args.force_strict, evidenceFormat=args.evidence_format,
            evidenceRecords=len(evidence_records),
            scope=('Full native packet hash; every output strictly compared with its bound observations.' if args.force_strict else
                   'Full native packet hash; identical trusted passes reused; all changed/failed/suspect outputs strictly compared.')+' Suspects remain flagged.',
            fullPackSelected=not args.limit, completeSelectedMembership=complete_membership)
        if summary['complete']:
            assert complete_membership
        dump(args.output/'summary.json', summary)
        print(json.dumps({k:v for k,v in summary.items() if k not in ('details','workerArtifacts','workerTails','changedArtifacts','fullResultArtifacts')}), flush=True)
        if counts['errors']:
            raise SystemExit(2)
        if not summary['complete']:
            raise SystemExit(3)


if __name__ == '__main__':
    main()
