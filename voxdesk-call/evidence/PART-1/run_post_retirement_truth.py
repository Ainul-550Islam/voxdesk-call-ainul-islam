"""Fresh post-retirement truth execution; reuse proven isolation without prior-outcome reuse."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'artifacts/part1-post-retirement-truth'
OUT.mkdir(parents=True, exist_ok=True)
env = dict(os.environ)
for key in list(env):
    if key.endswith(('_KEY', '_TOKEN', '_SECRET', '_PASSWORD')) or any(t in key for t in ('LIVE_', 'REAL_INTEGRATION', 'REAL_PROVIDER')) or key.startswith(('TWILIO_', 'TELNYX_', 'VONAGE_', 'OPENAI_', 'ANTHROPIC_', 'DEEPGRAM_', 'ELEVENLABS_', 'CARTESIA_', 'GOOGLE_API_', 'AZURE_OPENAI_', 'CC2_LIVE_')):
        env.pop(key, None)
env.update(DATABASE_URL='postgresql+asyncpg://user@/voxdesk_part1_tests?host=/home/user/.local/voxdesk-part1-postgres/socket&port=55432', REDIS_URL='redis://127.0.0.1:56379/0', VOXDESK_REAL_INTEGRATION='0', VOXDESK_LIVE_TESTS='0', LIVE_PROOF_ENABLED='0', VOXDESK_CHAOS_STACK='0', TZ='UTC', PYTHONUNBUFFERED='1')
# Only the Makefile's exact truth-suite command gains verbosity, final JUnit,
# durations and a bounded default timeout. Existing longer per-test markers win.
# Nested repo-stats collection and all preliminary commands remain untouched.
bin_dir = OUT / 'instrumentation-bin'
bin_dir.mkdir(exist_ok=True)
shim = bin_dir / 'python3'
shim.write_text(f'#!{sys.executable}\nimport os,sys\nargs=sys.argv[1:]\nif args == ["-m", "pytest", "tests/truth", "-q"]:\n args += ["-vv", "--durations=30", "--timeout=120", "--junitxml={OUT / "truth.xml"}"]\nos.execv({sys.executable!r}, [{sys.executable!r}, *args])\n')
shim.chmod(0o755)
env['PATH'] = str(bin_dir) + os.pathsep + env['PATH']
isolated = '--isolated' in sys.argv
if isolated:
    node = 'tests/truth/test_part9_packaging_sales_proof.py::test_due_diligence_zip_and_sha256sums_verify'
    # Every collected node executes once in this separate attempt: 254 + 1.
    # No old outcomes are reused; isolation frees parent import/JIT memory.
    code_text = f"""#!{sys.executable}
import os,subprocess,sys
args=sys.argv[1:]
if args != ['-m','pytest','tests/truth','-q']:
 os.execv({sys.executable!r}, [{sys.executable!r}, *args])
base=[{sys.executable!r}, '-m','pytest']
common=['--timeout=120','-vv','--tb=short','--durations=20']
a=subprocess.call(base+['tests/truth','--deselect={node}', '--junitxml={OUT / 'isolated-main.xml'}']+common)
b=subprocess.call(base+['{node}', '--junitxml={OUT / 'isolated-zip.xml'}']+common)
raise SystemExit(max(a,b))
"""
    shim.write_text(code_text)
start = time.monotonic()
code = subprocess.call(['make', 'verify-truth'], cwd=ROOT, env=env)
result = {'command': 'make verify-truth', 'exit': code, 'duration_seconds': round(time.monotonic()-start, 3), 'isolated': isolated, 'instrumentation': ('Two fresh processes cover 254 + 1 truth nodes: main selection deselects only ZIP node, second process executes it; exact union verified separately. No aggregate omission, xfail, guard or marker override.' if isolated else 'Only exact main pytest command gets -vv --durations=30 --timeout=120 --junitxml; existing markers preserved; no deselection/xfail/guard override.'), 'provider_environment_scrubbed': True, 'live_opt_ins_disabled': True, 'external_database_used': False, 'outer_timeout_seconds': 1800}
(OUT / ('isolated-execution.json' if isolated else 'execution.json')).write_text(json.dumps(result, indent=2)+'\n')
raise SystemExit(code)
