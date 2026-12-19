"""Append-only, process-local evidence bundles with independently checked records.

Completed records survive a process abort; a partial trailing record is reported
and can be recovered explicitly. Flush has the same process-crash guarantee as
the audit history; this is not a promise of durability after power loss.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import struct

MAGIC = b'GSEVID1\n'
SCHEMA = 'globalsim-audit-evidence-v1'
NAMES = {'input.json.gz', 'actual.bin.gz', 'comparison.json', 'error.json'}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def json_bytes(value):
    return (json.dumps(value, indent=2)+'\n').encode('utf-8')


class TruncatedEvidence(ValueError):
    pass


class EvidenceWriter:
    def __init__(self, path):
        self.path = Path(path)
        self.stream = self.path.open('xb')
        self.sequence = 0
        self.chain = '0'*64

    def append(self, identity, wire, packet, row, *, error=False):
        assert len(identity) == 64 and bytes.fromhex(identity).hex() == identity
        assert row['case'] == identity and sha(wire) == row['inputSha256']
        if packet is not None:
            assert sha(packet) == row['outputSha256'] and len(packet) == row['outputBytes']
        files = [('input.json.gz', wire, True)]
        if packet is not None:
            files.append(('actual.bin.gz', packet, True))
        files.append(('error.json' if error else 'comparison.json', json_bytes(row), False))
        entries, payloads = [], []
        for name, raw, compressed in files:
            payload = gzip.compress(raw, compresslevel=1, mtime=0) if compressed else raw
            entries.append(dict(name=name, bytes=len(payload), sha256=sha(payload),
                                rawBytes=len(raw), rawSha256=sha(raw)))
            payloads.append(payload)
        header = json.dumps(dict(schema=SCHEMA, case=identity, sequence=self.sequence+1,
                                 previousSha256=self.chain, artifacts=entries),
                            separators=(',', ':')).encode('utf-8')
        prefix = MAGIC+struct.pack('<I', len(header))+header
        digest = hashlib.sha256(prefix)
        offset = self.stream.tell()
        self.stream.write(prefix)
        for payload in payloads:
            digest.update(payload)
            self.stream.write(payload)
        record_sha = digest.digest()
        self.stream.write(record_sha)
        self.stream.flush()
        self.sequence += 1
        self.chain = record_sha.hex()
        digest.update(record_sha)
        return dict(file=self.path.name, offset=offset, bytes=self.stream.tell()-offset,
                    sha256=digest.hexdigest(), sequence=self.sequence)

    def close(self):
        self.stream.close()


class EvidenceReader:
    def __init__(self, path, *, recover_partial=False):
        self.path = Path(path)
        self.recover_partial = recover_partial
        self.partial_tail = False
        self.validated_bytes = 0
        self.chain = '0'*64
        self.records = 0

    def __iter__(self):
        self.partial_tail = False
        self.validated_bytes = 0
        self.chain = '0'*64
        self.records = 0
        with self.path.open('rb') as stream:
            def read_exact(length):
                raw = stream.read(length)
                if len(raw) != length:
                    raise TruncatedEvidence('Incomplete trailing evidence record')
                return raw
            while True:
                offset = stream.tell()
                magic = stream.read(len(MAGIC))
                if not magic:
                    return
                try:
                    if len(magic) != len(MAGIC):
                        raise TruncatedEvidence('Incomplete trailing evidence magic')
                    assert magic == MAGIC, 'Evidence magic changed'
                    size_raw = read_exact(4)
                    header_size = struct.unpack('<I', size_raw)[0]
                    assert 0 < header_size <= 1024*1024, 'Invalid evidence header length'
                    raw_header = read_exact(header_size)
                    header = json.loads(raw_header)
                    assert header['schema'] == SCHEMA
                    assert len(header['case']) == 64 and bytes.fromhex(header['case']).hex() == header['case']
                    assert header['sequence'] == self.records+1
                    assert header['previousSha256'] == self.chain, 'Evidence chain changed'
                    entries = header['artifacts']
                    names = [item['name'] for item in entries]
                    assert len(names) == len(set(names)) and set(names) <= NAMES
                    assert 'input.json.gz' in names
                    assert ('comparison.json' in names) != ('error.json' in names)
                    digest = hashlib.sha256(magic+size_raw+raw_header)
                    files = {}
                    for item in entries:
                        assert isinstance(item['bytes'], int) and 0 <= item['bytes'] <= 1024**3
                        payload = read_exact(item['bytes'])
                        digest.update(payload)
                        assert sha(payload) == item['sha256'], 'Evidence artifact changed'
                        files[item['name']] = payload
                    terminal = read_exact(32)
                    assert digest.digest() == terminal, 'Evidence record checksum changed'
                except TruncatedEvidence:
                    if not self.recover_partial:
                        raise
                    self.partial_tail = True
                    return
                row = json.loads(files.get('comparison.json', files.get('error.json')))
                assert row['case'] == header['case']
                by_name = {item['name']: item for item in entries}
                assert by_name['input.json.gz']['rawSha256'] == row['inputSha256']
                if 'actual.bin.gz' in files:
                    assert by_name['actual.bin.gz']['rawSha256'] == row['outputSha256']
                    assert by_name['actual.bin.gz']['rawBytes'] == row['outputBytes']
                self.records += 1
                self.chain = terminal.hex()
                self.validated_bytes = stream.tell()
                digest.update(terminal)
                locator = dict(file=self.path.name, offset=offset, bytes=stream.tell()-offset,
                               sha256=digest.hexdigest(), sequence=self.records)
                yield header, files, locator


def extract(bundle, output, *, identity=None, recover_partial=False):
    """Extract original gzip/JSON artifacts; never overwrite an existing case."""
    output = Path(output)
    reader = EvidenceReader(bundle, recover_partial=recover_partial)
    selected = []
    for header, files, locator in reader:
        if identity is not None and header['case'] != identity:
            continue
        for entry in header['artifacts']:
            payload = files[entry['name']]
            raw = gzip.decompress(payload) if entry['name'].endswith('.gz') else payload
            assert len(raw) == entry['rawBytes'] and sha(raw) == entry['rawSha256'], 'Decoded evidence differs'
        folder = output/header['case']
        folder.mkdir(parents=True, exist_ok=False)
        for name, payload in files.items():
            (folder/name).write_bytes(payload)
        (folder/'bundle-record.json').write_bytes(json_bytes(locator))
        selected.append(header['case'])
    if identity is not None:
        assert selected, 'Requested case not present in complete evidence records'
    return dict(extracted=selected, completeRecords=reader.records,
                validatedBytes=reader.validated_bytes, partialTail=reader.partial_tail)


def main():
    if not __debug__:
        raise SystemExit('Evidence verification requires assertions; do not use -O.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--case', dest='identity')
    parser.add_argument('--recover-partial', action='store_true',
                        help='Recover complete records before a process-aborted trailing record')
    args = parser.parse_args()
    print(json.dumps(extract(args.bundle, args.output, identity=args.identity,
                             recover_partial=args.recover_partial)))


if __name__ == '__main__':
    main()
