"""Verify the explicitly approved one-file retirement, without mutating runtime code."""
from pathlib import Path
import hashlib
import importlib
import json
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
for key in list(os.environ):
    if key.endswith(('_KEY', '_TOKEN', '_SECRET', '_PASSWORD')) or any(t in key for t in ('LIVE_', 'REAL_INTEGRATION', 'REAL_PROVIDER')) or key.startswith(('TWILIO_', 'TELNYX_', 'VONAGE_', 'OPENAI_', 'ANTHROPIC_', 'DEEPGRAM_', 'ELEVENLABS_', 'CARTESIA_', 'GOOGLE_API_', 'AZURE_OPENAI_', 'CC2_LIVE_')):
        os.environ.pop(key, None)
os.environ.update(VOXDESK_REAL_INTEGRATION='0', VOXDESK_LIVE_TESTS='0', LIVE_PROOF_ENABLED='0', VOXDESK_CHAOS_STACK='0', TZ='UTC')
from scripts.repo_stats import measurement_provenance
from scripts.verify_no_dead_routers import scan, summary
from scripts.pytest_chunks import parse_junit_xml

BASE = 'part-1-before-pcap-retirement'
OUT = ROOT / 'artifacts/part1-pcap-retirement'
OUT.mkdir(parents=True, exist_ok=True)
def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)
def save(name, data):
    (OUT / name).write_text(json.dumps(data, indent=2) + '\n')

retired = 'app/api/pcap_routes.py'
assert not (ROOT / retired).exists()
preserved = []
# Compare every original runtime/frontend/test/migration/config blob, not just selected PCAP files.
for rel in git('ls-tree', '-r', '--name-only', BASE, '--', 'app', 'services', 'dashboard', 'dashboard-next', 'sdk', 'tests', 'alembic', 'scripts', '.github').decode().splitlines():
    if rel == retired:
        continue
    p = ROOT / rel
    before = git('show', f'{BASE}:voxdesk-call/{rel}')
    current = os.readlink(p).encode() if p.is_symlink() else p.read_bytes()
    assert before == current, rel
    preserved.append(rel)
from app.main import app
live = [{'path': r.path, 'methods': sorted(getattr(r, 'methods', []) or []), 'module': getattr(getattr(r, 'endpoint', None), '__module__', '')} for r in app.routes if getattr(r, 'path', '').startswith('/api/pcap') or getattr(getattr(r, 'endpoint', None), '__module__', '') == 'app.api.call_debug_routes']
prior = json.loads((ROOT / 'artifacts/part1-pcap-audit/contracts.json').read_text())
assert live == prior['runtime_related_routes']
assert len(app.routes) == prior['runtime_route_count'] == 1662
schema = json.loads((ROOT / 'docs/api/openapi.json').read_text())
paths = {p: sorted(k for k in ops if k in {'get', 'post', 'put', 'delete', 'patch'}) for p, ops in schema['paths'].items() if p.startswith('/api/pcap') or ('/pcap' in p and p.startswith('/api/calls/')) or p.startswith('/api/calls/debug-artifacts')}
assert paths == prior['published_openapi_related_paths']
imports = []
for p in sorted((ROOT / 'app/api').rglob('*.py')):
    parts = p.relative_to(ROOT).with_suffix('').parts
    if parts[-1] == '__init__':
        parts = parts[:-1]
    module = '.'.join(parts)
    importlib.import_module(module)
    imports.append(module)
assert len(imports) == 188
assert scan(ROOT, strict=True) == []
source = measurement_provenance(ROOT)['source_inputs_sha256']
assert source == json.loads((ROOT / 'docs/STATS.json').read_text())['provenance']['source_inputs_sha256']
save('contracts.json', {'baseline_tag': BASE, 'source_inputs_sha256': source, 'runtime_related_routes': live, 'runtime_route_count': len(app.routes), 'published_openapi_related_paths': paths, 'api_import_count': len(imports), 'api_import_failures': [], 'api_imports': imports, 'route_module_summary': summary(ROOT), 'strict_orphan_findings': [], 'unchanged_blob_count': len(preserved), 'unchanged_blobs': preserved, 'database_scope': 'No new PostgreSQL migration proof or external database query; all migration blobs preserved exactly.'})
for name, old, expected in [('canonical', 'canonical-with-redis', (72, 0, 2)), ('guards', 'blocker-guards', (4, 1, 0))]:
    parsed = parse_junit_xml(OUT / f'{name}.xml')
    prior_parsed = parse_junit_xml(ROOT / f'artifacts/part1-pcap-audit/{old}.xml')
    assert {r['nodeid'] for r in parsed['testcases']} == {r['nodeid'] for r in prior_parsed['testcases']}
    assert (parsed['passed'], parsed['failed'], parsed['skipped']) == expected
    assert parsed['errors'] == 0
    nodes = [{'nodeid': r['nodeid'], 'status': r['status'], 'duration_seconds': r['time_seconds']} for r in parsed['testcases']]
    counts = {k: sum(n['status'] == k for n in nodes) for k in ('passed', 'failed', 'error', 'skipped', 'xfailed', 'xpassed', 'not_run')}
    save(f'{name}-results.json', {'scope': f'post-retirement {name} subset; exact identities match corresponding pre-retirement subset', 'population': len(nodes), 'collected': len(nodes), 'recorded': len(nodes), 'source_inputs_sha256': source, 'counts': counts, 'duration_seconds': parsed['time_seconds'], 'nodes': nodes})
print(json.dumps({'source_inputs_sha256': source, 'preserved_blobs': len(preserved), 'api_imports': len(imports), 'related_operations': len(live), 'route_modules': summary(ROOT), 'canonical': '72 passed / 2 skipped', 'guards': '4 passed / 1 failed (tracked FINAL_TEST_RESULTS.json remains outside authorized scope)'}, indent=2))
