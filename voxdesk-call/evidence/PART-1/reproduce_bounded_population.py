"""Time-bounded, no-live-credentials full-population attempt on a disposable DB."""
import hashlib,json,os,subprocess,sys
from pathlib import Path
root=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(root))
from scripts.repo_stats import measurement_provenance
output=root/'artifacts/part1-continuation'
output.mkdir(parents=True,exist_ok=True)
env=dict(os.environ)
# Never inherit external provider credentials or opt-in flags into this test attempt.
for key in list(env):
    if key.endswith(('_API_KEY','_API_TOKEN','_ACCESS_TOKEN','_AUTH_TOKEN','_SECRET_KEY','_PASSWORD')):
        del env[key]
    if key.startswith(('TWILIO_','TELNYX_','VONAGE_','OPENAI_','ANTHROPIC_','DEEPGRAM_','ELEVENLABS_','CARTESIA_','GOOGLE_API_','AZURE_OPENAI_','LIVE_PROOF_','CC2_LIVE_','VOXDESK_REAL_')):
        del env[key]
env.update(DATABASE_URL='postgresql+asyncpg://user@/voxdesk_part1_tests?host=/home/user/.local/voxdesk-part1-postgres/socket&port=55432',REDIS_URL='redis://127.0.0.1:56379/0',VOXDESK_REAL_INTEGRATION='0',VOXDESK_LIVE_TESTS='0',LIVE_PROOF_ENABLED='0',VOXDESK_CHAOS_STACK='0',TZ='UTC',PYTHONUNBUFFERED='1')
provenance=measurement_provenance(root)
(root/'evidence/PART-1/continuation-population-inputs.json').write_text(json.dumps({'source_inputs_sha256':provenance['source_inputs_sha256'],'database':'fresh disposable clone of migrated local database; no external endpoints','external_provider_credentials':'removed from child environment','scope':'entire tests directory; no marker exclusions; live opt-ins disabled; bounded execution, unexecuted nodes must remain not_run','command':['python','scripts/pytest_chunks.py','--marker','','--chunk-size','300','--per-chunk-timeout','90','--per-test-timeout','20','--stop-after-seconds','300','--results-out','artifacts/part1-continuation/results.json','--junit-out','artifacts/part1-continuation/junit.xml','--junit-dir','artifacts/part1-continuation/chunks','--summary','artifacts/part1-continuation/summary.json']},indent=2)+'\n')
cmd=[sys.executable,'scripts/pytest_chunks.py','--marker','','--chunk-size','300','--per-chunk-timeout','90','--per-test-timeout','20','--stop-after-seconds','300','--results-out',str(output/'results.json'),'--junit-out',str(output/'junit.xml'),'--junit-dir',str(output/'chunks'),'--summary',str(output/'summary.json')]
result=subprocess.run(cmd,cwd=root,env=env)
after=measurement_provenance(root)
print('SOURCE_INPUTS_UNCHANGED='+str(provenance['source_inputs_sha256']==after['source_inputs_sha256']),flush=True)
raise SystemExit(result.returncode)
