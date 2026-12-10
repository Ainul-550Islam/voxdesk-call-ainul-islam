"""Evidence-only post-fix verification; no full-suite execution implied."""
from pathlib import Path
import hashlib,json,os,shutil,subprocess,sys,time
ROOT=Path('/home/user/voxdesk/voxdesk-call');sys.path.insert(0,str(ROOT))
from scripts.repo_stats import measurement_provenance
from scripts import pytest_chunks as runner
raw=ROOT/'artifacts/part1-verification';raw.mkdir(exist_ok=True)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def save(p,x):p.write_text(json.dumps(x,indent=2)+'\n')
env=dict(os.environ)
for key in list(env):
 if key.endswith(('_KEY','_TOKEN','_SECRET','_PASSWORD')) or any(t in key for t in ('LIVE_','REAL_INTEGRATION','REAL_PROVIDER')) or key.startswith(('TWILIO_','TELNYX_','VONAGE_','OPENAI_','ANTHROPIC_','DEEPGRAM_','ELEVENLABS_','CARTESIA_','GOOGLE_API_','AZURE_OPENAI_','CC2_LIVE_')):env.pop(key,None)
env.update(VOXDESK_REAL_INTEGRATION='0',VOXDESK_LIVE_TESTS='0',LIVE_PROOF_ENABLED='0',VOXDESK_CHAOS_STACK='0',TZ='UTC',PYTHONUNBUFFERED='1')
source=measurement_provenance(ROOT)['source_inputs_sha256'];populations=[]
for index in (1,2):
 t=time.monotonic();p=subprocess.run([sys.executable,'-m','pytest','--collect-only','-q','tests'],cwd=ROOT,env=env,text=True,capture_output=True,timeout=900)
 (raw/f'collection_{index}.txt').write_text(p.stdout+p.stderr)
 assert p.returncode==0, f'Collection failed: {index}'
 nodes=[m.group('node') for line in p.stdout.splitlines() if (m:=runner._NODE_LINE.match(line.strip()))]
 assert len(nodes)==len(set(nodes))==8163
 populations.append(nodes);print('COLLECTION',index,len(nodes),'seconds',round(time.monotonic()-t,2),flush=True)
assert populations[0]==populations[1]
assert source==measurement_provenance(ROOT)['source_inputs_sha256']
old=json.loads((ROOT/'evidence/PART-1/full-run-summary.json').read_text())
assert source!=old['source_inputs_sha256']
assert source==json.loads((ROOT/'docs/STATS.json').read_text())['provenance']['source_inputs_sha256']
assert not any(p.name!='2026-11-07' for p in (ROOT/'evidence/real-integrations').iterdir() if p.is_dir())
for p in (ROOT/'artifacts/real-integrations-skipped').glob('*/real_integrations.json'):
 d=json.loads(p.read_text());assert d['run_status']=='NO_PROVIDER_RAN';dest=raw/'after-side-effects'/p.parent.name/p.name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,dest)
checks={}
for filename,expected in [('before-matrix.xml',(0,1,1)),('after-matrix.xml',(1,0,1)),('cold-docs.xml',(1,0,0)),('regressions.xml',(26,0,15))]:
 parsed=runner.parse_junit_xml(raw/filename)
 assert (parsed['passed'],parsed['failed'],parsed['skipped'])==expected and not parsed['errors']
 checks[filename]={key:parsed[key] for key in ('tests','passed','failed','errors','skipped','time_seconds')}
checks['cold_docs_cache_removed_before_run']=(raw/'cold-cache-before/pytest-collection-stats.json').is_file()
assert checks['cold_docs_cache_removed_before_run']
shutil.copy2(ROOT/'.cache/pytest-collection-stats.json',raw/'postfix-collection-cache.json')
assert sha(ROOT/'evidence/PART-1/run_full_population.py')==json.loads((ROOT/'evidence/PART-1/full-run-inputs.json').read_text())['harness_sha256']
summary={'scope':'two verification failure fixes and their named regressions; NOT a new full-suite execution','before_source_inputs_sha256':old['source_inputs_sha256'],'after_source_inputs_sha256':source,'current_population_collected_twice':8163,'source_unchanged_during_verification':True,'checks':checks,'historical_full_run_counts_unchanged':old['counts'],'current_source_full_suite':'NOT_RUN','no_live_provider_execution':True,'canonical_provider_evidence_unmodified':True,'clock_note':'Conversation date 2026-12-02; raw sandbox UTC clock reports 2026-12-03. Raw JUnit/cache/STATS timestamps are preserved, not normalized.'}
save(raw/'verification.json',summary);save(ROOT/'evidence/PART-1/verification-summary.json',summary)
print(json.dumps(summary,indent=2))
