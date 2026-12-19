"""Verify audit evidence round trips, corruption detection and crash recovery."""
import argparse,gzip,hashlib,json,subprocess,sys,tempfile
from pathlib import Path
from audit_evidence import EvidenceReader,EvidenceWriter,TruncatedEvidence,extract,MAGIC
ROOT=Path(__file__).resolve().parent
def digest(raw):return hashlib.sha256(raw).hexdigest()
def rejects(fn,kind=(AssertionError,ValueError)):
    try:fn()
    except kind:return
    raise AssertionError('Corrupt evidence accepted')
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='globalsim-bundle-check-') as temp:
        root=Path(temp);bundle=root/'worker-a.gsb';writer=EvidenceWriter(bundle)
        expected={};locators={}
        for index in range(4):
            wire=json.dumps({'seed':index}).encode();packet=None if index==3 else (b'complete-packet'+bytes([index]))*1000
            identity=digest(wire)
            row=dict(case=identity,inputSha256=digest(wire),passed=index==1,knownSuspect=index==1)
            if packet is not None:row.update(outputSha256=digest(packet),outputBytes=len(packet))
            if index>=2:row['error']='Injected malformed packet' if packet else 'Injected native error'
            locators[identity]=writer.append(identity,wire,packet,row,error=index>=2)
            expected[identity]=(wire,packet,row)
        writer.close()
        records=list(EvidenceReader(bundle));assert len(records)==4
        for header,files,locator in records:
            identity=header['case'];wire,packet,row=expected[identity]
            assert locator==locators[identity]
            assert digest(bundle.read_bytes()[locator['offset']:locator['offset']+locator['bytes']])==locator['sha256']
            assert files['input.json.gz']==gzip.compress(wire,compresslevel=1,mtime=0)
            assert gzip.decompress(files['input.json.gz'])==wire
            if packet is not None:assert gzip.decompress(files['actual.bin.gz'])==packet
            else:assert 'actual.bin.gz' not in files
            assert json.loads(files.get('comparison.json',files.get('error.json')))==row
        full=extract(bundle,root/'extracted');assert len(full['extracted'])==4 and not full['partialTail']
        chosen=next(iter(expected));one=extract(bundle,root/'one',identity=chosen);assert one['extracted']==[chosen]
        rejects(lambda:extract(bundle,root/'one',identity=chosen),FileExistsError)
        raw=bundle.read_bytes();second=records[1][2]['offset']
        for i,(where,change) in enumerate([(0,1),(len(MAGIC)+4+20,1),(second-40,1),(len(raw)-1,1)]):
            changed=bytearray(raw);changed[where]^=change;path=root/f'corrupt-{i}.gsb';path.write_bytes(changed)
            rejects(lambda:list(EvidenceReader(path)))
            rejects(lambda:list(EvidenceReader(path,recover_partial=True)))
        for length in [second+1,second+len(MAGIC)+1,second+100,len(raw)-1]:
            truncated=root/f'truncated-{length}.gsb';truncated.write_bytes(raw[:length])
            rejects(lambda:list(EvidenceReader(truncated)),TruncatedEvidence)
            reader=EvidenceReader(truncated,recover_partial=True);complete=list(reader)
            assert reader.partial_tail and len(complete)>=1
            assert reader.validated_bytes==complete[-1][2]['offset']+complete[-1][2]['bytes']
        sibling=root/'worker-b.gsb';writer=EvidenceWriter(sibling)
        wire,packet,row=expected[chosen];writer.append(chosen,wire,packet,row);writer.close()
        assert len(list(EvidenceReader(sibling)))==1 and len(list(EvidenceReader(bundle)))==4
        crash=root/'crashed.gsb'
        script="""import os,sys
from audit_evidence import EvidenceWriter
writer=EvidenceWriter(sys.argv[1])
writer.append(sys.argv[2],b'{"seed": 0}',b'packet',__import__('json').loads(sys.argv[3]))
writer.stream.write(b'GSE');writer.stream.flush()
os._exit(17)
"""
        wire=b'{"seed": 0}';row=dict(case=digest(wire),inputSha256=digest(wire),outputSha256=digest(b'packet'),outputBytes=6)
        run=subprocess.run([sys.executable,'-c',script,str(crash),row['case'],json.dumps(row)],cwd=ROOT)
        assert run.returncode==17
        reader=EvidenceReader(crash,recover_partial=True);assert len(list(reader))==1 and reader.partial_tail
        assert extract(crash,root/'crash-recovered',recover_partial=True)['partialTail']
        assert len(list(EvidenceReader(sibling)))==1
    report=dict(passed=True,roundTripCases=4,byteIdenticalGzip=True,fullSameRunPacketPreserved=True,
                checksumCorruptionRejected=4,partialTailsDetected=4,subprocessAbortRecovered=True,
                errorWithoutPacketPreserved=True,knownSuspectPreserved=True,siblingWorkerIsolated=True,
                existingExtractionNotOverwritten=True)
    if args.report:args.report.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))
if __name__=='__main__':main()
