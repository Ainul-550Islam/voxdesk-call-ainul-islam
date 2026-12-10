"""Evidence-only sale attempt: unchanged Make recipes, isolated complete truth command.

No keep-going, ignored failure, test assertion/marker edit, old outcome reuse,
provider opt-in, source fix, deployment or external database.
"""
from pathlib import Path
import subprocess
import os
import sys
import time
import json
import re
import signal
import shutil

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.repo_stats import measurement_provenance
from scripts.pytest_chunks import _NODE_LINE

OUT = ROOT / 'artifacts/part1-sale-gate-final'
OUT.mkdir(parents=True, exist_ok=True)
assert not (OUT / 'execution.json').exists(), 'Preserve existing attempts, do not overwrite.'
EXPECTED = '6643bba29f1c574bb4d4ccd1f777276af9b313999a4a3443dec0b9d430db959f'
assert measurement_provenance(ROOT)['source_inputs_sha256'] == EXPECTED

def save(name, data):
    (OUT / name).write_text(json.dumps(data, indent=2) + '\n')

def redact(text):
    return re.sub(r'(?i)((?:api[_-]?key|access[_-]?token|password|secret)\s*[=:]\s*)[^\s,;\'\"]+', r'\1[REDACTED]', text)

env = dict(os.environ)
for key in list(env):
    if key.endswith(('_KEY', '_TOKEN', '_SECRET', '_PASSWORD')) or any(s in key for s in ('LIVE_', 'REAL_INTEGRATION', 'REAL_PROVIDER')) or key.startswith(('TWILIO_', 'TELNYX_', 'VONAGE_', 'OPENAI_', 'ANTHROPIC_', 'DEEPGRAM_', 'ELEVENLABS_', 'CARTESIA_', 'GOOGLE_API_', 'AZURE_OPENAI_', 'CC2_LIVE_')):
        env.pop(key, None)
env.update(DATABASE_URL='postgresql+asyncpg://user@/voxdesk_part1_tests?host=/home/user/.local/voxdesk-part1-postgres/socket&port=55432', REDIS_URL='redis://127.0.0.1:56379/0', VOXDESK_REAL_INTEGRATION='0', VOXDESK_LIVE_TESTS='0', LIVE_PROOF_ENABLED='0', VOXDESK_CHAOS_STACK='0', TZ='UTC', PYTHONUNBUFFERED='1')
save('available-tools.json', {k: shutil.which(k) for k in ['python3', 'ruff', 'node', 'npm', 'go', 'cargo', 'docker', 'mkdocs', 'make', 'cc']})
collections = []
for i in (1, 2):
    p = subprocess.run([sys.executable, '-m', 'pytest', 'tests/truth', '--collect-only', '-q'], cwd=ROOT, env=env, capture_output=True, text=True, timeout=900)
    (OUT / f'truth-collection-{i}.txt').write_text(redact(p.stdout + p.stderr))
    assert p.returncode == 0, 'Collection failed; see transcript.'
    nodes = [m.group('node') for line in p.stdout.splitlines() if (m := _NODE_LINE.match(line.strip()))]
    assert len(nodes) == len(set(nodes)) == 255
    collections.append(nodes)
assert collections[0] == collections[1]
save('truth-selection.json', {'nodes': collections[0], 'twice_collected_equal': True})

bindir = OUT / 'instrumentation-bin'
bindir.mkdir(exist_ok=True)
shim = bindir / 'python3'
heavy = ['tests/truth/test_docs_numbers_match_code.py', 'tests/truth/test_part9_packaging_sales_proof.py']
groups = [[n for n in collections[0] if n.partition('::')[0] not in heavy]]
groups += [[n for n in collections[0] if n.partition('::')[0] == f] for f in heavy]
assert len(set(n for group in groups for n in group)) == sum(map(len, groups)) == 255
save('truth-groups.json', {'groups': groups, 'sizes': list(map(len, groups)), 'policy': 'All current identities once, docs and packaging files independently isolated; no outcome reuse.'})
shim.write_text(f'''#!{sys.executable}
import os,subprocess,sys,json,time
from pathlib import Path
args=sys.argv[1:]
if args != ['-m','pytest','tests/truth','-q']:
 os.execv({sys.executable!r}, [{sys.executable!r}, *args])
out=Path({str(OUT)!r})
groups=json.loads((out/'truth-groups.json').read_text())['groups']
records=[]
for i,nodes in enumerate(groups,1):
 xml=out/f'truth-group-{{i}}.xml'
 cmd=[{sys.executable!r},'-m','pytest',*nodes,'--timeout=120','-vv','--tb=short','--durations=20',f'--junitxml={{xml}}']
 start=time.monotonic()
 p=subprocess.Popen(cmd)
 try: code=p.wait(timeout=1080)
 except subprocess.TimeoutExpired:
  p.terminate()
  try:p.wait(timeout=10)
  except subprocess.TimeoutExpired:p.kill();p.wait()
  code=124
 records.append({{'group':i,'nodes':len(nodes),'exit_code':code,'junit_exists':xml.is_file(),'seconds':round(time.monotonic()-start,3)}})
 (out/'truth-processes.json').write_text(json.dumps(records,indent=2))
 # Fail closed on a signal, timeout, failure, missing JUnit or any other nonzero.
 if code != 0 or not xml.is_file():
  raise SystemExit(1)
raise SystemExit(0)
''')
compile(shim.read_text(), str(shim), 'exec')  # validate emitted shim before invoking Make
shim.chmod(0o755)
env['PATH'] = str(bindir) + os.pathsep + env['PATH']
print('Executing make verify-sale; exact truth command alone isolated into complete native/docs-file/packaging-file selections.', flush=True)
start = time.monotonic()
p = subprocess.Popen(['make', 'verify-sale'], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
timed_out = False
try:
    output, _ = p.communicate(timeout=1800)
    code = p.returncode
except subprocess.TimeoutExpired:
    timed_out = True
    os.killpg(p.pid, signal.SIGTERM)
    try:
        output, _ = p.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        output, _ = p.communicate()
    code = 124
(OUT / 'make-verify-sale.txt').write_text(redact(output))
unchanged = measurement_provenance(ROOT)['source_inputs_sha256'] == EXPECTED
save('execution.json', {'command': 'make verify-sale', 'exit_code': code, 'timed_out': timed_out, 'timeout_seconds': 1800, 'duration_seconds': round(time.monotonic()-start, 3), 'source_inputs_sha256': EXPECTED, 'source_inputs_unchanged': unchanged, 'instrumentation': 'Only exact python3 -m pytest tests/truth -q command is replaced by fresh disjoint main/docs-file/packaging-file processes; all 255 twice-collected identities must independently reconcile. Nonzero/signal or missing JUnit is fail-closed. Other Make recipes untouched; no -k or ignored failures.', 'provider_environment_scrubbed': True, 'live_opt_ins_disabled': True, 'external_db_provider_push_deployment': False, 'no_prior_outcomes_loaded': True})
print(redact(output[-4500:]), flush=True)
print('MAKE_VERIFY_SALE_EXIT=' + str(code), flush=True)
print('SOURCE_INPUTS_UNCHANGED=' + str(unchanged), flush=True)
raise SystemExit(code if unchanged else 1)
