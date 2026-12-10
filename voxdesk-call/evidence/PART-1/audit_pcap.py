"""Read-only PART-1 PCAP decision audit; never mount, delete or repair a route.

Writes compact source/reference/contract observations and controlled isolated
probes. The orphan module is never patched to make it importable. Only its two
response-schema AST classes and fallback boolean are evaluated separately.
"""
from __future__ import annotations
import ast
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from typing import Optional
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
for key in list(os.environ):
    if key.endswith(('_KEY', '_TOKEN', '_SECRET', '_PASSWORD')) or any(t in key for t in ('LIVE_', 'REAL_INTEGRATION', 'REAL_PROVIDER')) or key.startswith(('TWILIO_', 'TELNYX_', 'VONAGE_', 'OPENAI_', 'ANTHROPIC_', 'DEEPGRAM_', 'ELEVENLABS_', 'CARTESIA_', 'GOOGLE_API_', 'AZURE_OPENAI_', 'CC2_LIVE_')):
        os.environ.pop(key, None)
os.environ.update(VOXDESK_REAL_INTEGRATION='0', VOXDESK_LIVE_TESTS='0', LIVE_PROOF_ENABLED='0', VOXDESK_CHAOS_STACK='0', TZ='UTC')
from scripts.repo_stats import measurement_provenance
from scripts.verify_no_dead_routers import scan, summary

OUT = ROOT / 'artifacts/part1-pcap-audit'
OUT.mkdir(parents=True, exist_ok=True)

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def save(name, value):
    (OUT / name).write_text(json.dumps(value, indent=2) + '\n')

baseline = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
source = measurement_provenance(ROOT)['source_inputs_sha256']
assert baseline == 'a8c629a2c4ab6d6585dc5590892bd207e53a5c42'
assert source == '8f3da99c01bbb5c5d68d8f62f821df3e3f36642af879a0aa105e2fc471db17f1'
tracked = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
roots = ('app/', 'services/', 'dashboard/', 'dashboard-next/', 'sdk/', 'tests/', 'alembic/', 'scripts/', 'docs/', '.github/')
terms = ('PcapArtifact', 'pcap_routes', '/api/pcap', 'pcap_artifacts')
refs = []
read_count = 0
for rel in tracked:
    if not rel or not (rel.startswith(roots) or Path(rel).name.startswith('Makefile')):
        continue
    p = ROOT / rel
    if not p.is_file() or (p.suffix not in {'.py', '.go', '.rs', '.ts', '.tsx', '.js', '.jsx', '.json', '.yaml', '.yml', '.md', '.sh', '.toml', '.html'} and not p.name.startswith('Makefile')):
        continue
    if any(part in {'node_modules', '__pycache__', '.next'} for part in p.parts):
        continue
    text = p.read_text(errors='replace')
    read_count += 1
    for num, line in enumerate(text.splitlines(), 1):
        matched = [term for term in terms if term in line]
        if matched:
            refs.append({'path': rel, 'line': num, 'terms': matched, 'excerpt': line.strip()[:400] if len(line) < 1000 else '[long generated line omitted; matched terms only]'})
python_imports = []
for rel in tracked:
    p = ROOT / rel
    if not rel or p.suffix != '.py' or not p.is_file() or not rel.startswith(roots):
        continue
    tree = ast.parse(p.read_text(), filename=rel)
    for node in ast.walk(tree):
        modules = []
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ''] + [f'{node.module or ""}.{a.name}' for a in node.names]
        if any('pcap_routes' in m for m in modules):
            python_imports.append({'path': rel, 'line': node.lineno, 'modules': modules})
save('references.json', {'scope': 'all tracked supported text files in app/services/both frontends/sdk/tests/alembic/scripts/docs/.github and Makefiles, including tracked archived docs; excludes evidence/report dumps and untracked files', 'text_files_read': read_count, 'terms': terms, 'matches': refs, 'python_imports_of_orphan': python_imports, 'limitations': 'Static exact-name/string and AST scans do not prove absence of computed strings, reflection, external clients or deployments.'})
legacy_path = ROOT / 'app/api/pcap_routes.py'
legacy_tree = ast.parse(legacy_path.read_text())
routes = []
for node in legacy_tree.body:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and isinstance(dec.func.value, ast.Name) and dec.func.value.id == 'router' and dec.args and isinstance(dec.args[0], ast.Constant):
                routes.append({'method': dec.func.attr.upper(), 'path': '/api/pcap' + dec.args[0].value, 'handler': node.name, 'line': node.lineno})
from app.main import app
live = [{'path': r.path, 'methods': sorted(getattr(r, 'methods', []) or []), 'module': getattr(getattr(r, 'endpoint', None), '__module__', '')} for r in app.routes if getattr(r, 'path', '').startswith('/api/pcap') or getattr(getattr(r, 'endpoint', None), '__module__', '') == 'app.api.call_debug_routes']
assert not any(r['path'].startswith('/api/pcap') for r in live)
assert len([r for r in live if r['module'] == 'app.api.call_debug_routes']) == 4
schema = json.loads((ROOT / 'docs/api/openapi.json').read_text())
schema_paths = {p: sorted(k for k in ops if k in {'get', 'post', 'put', 'delete', 'patch'}) for p, ops in schema['paths'].items() if p.startswith('/api/pcap') or ('/pcap' in p and p.startswith('/api/calls/')) or p.startswith('/api/calls/debug-artifacts')}
imports = []
for p in sorted((ROOT / 'app/api').rglob('*.py')):
    parts = p.relative_to(ROOT).with_suffix('').parts
    if parts[-1] == '__init__':
        parts = parts[:-1]
    module = '.'.join(parts)
    try:
        importlib.import_module(module)
        imports.append({'module': module, 'status': 'imported'})
    except Exception as exc:
        imports.append({'module': module, 'status': 'failed', 'exception_type': type(exc).__name__, 'message': str(exc)[:500]})
failures = [r for r in imports if r['status'] == 'failed']
assert len(failures) == 1 and failures[0]['module'] == 'app.api.pcap_routes' and failures[0]['exception_type'] == 'ImportError'
from app.db import enterprise_models
from app.db.models import Base
from app.db.telephony_models import CallDebugArtifact
from alembic.config import Config
from alembic.script import ScriptDirectory
config = Config(str(ROOT/'alembic.ini')); config.set_main_option('script_location', str(ROOT/'alembic'))
scripts = ScriptDirectory.from_config(config)
assert not hasattr(enterprise_models, 'PcapArtifact')
assert 'pcap_artifacts' not in Base.metadata.tables
assert CallDebugArtifact.__tablename__ == 'call_debug_artifacts'
assert '0062_drop_pcap_artifacts' in [r.revision for r in scripts.walk_revisions()]
save('contracts.json', {'baseline_head': baseline, 'source_inputs_sha256': source, 'legacy_declared_routes': routes, 'runtime_related_routes': live, 'runtime_route_count': len(app.routes), 'published_openapi_related_paths': schema_paths, 'orphan_scan': scan(ROOT), 'route_module_summary': summary(ROOT), 'api_import_count': len(imports), 'api_import_failures': failures, 'api_imports': imports, 'model_checks': {'PcapArtifact_export_exists': hasattr(enterprise_models, 'PcapArtifact'), 'pcap_artifacts_in_loaded_metadata': 'pcap_artifacts' in Base.metadata.tables, 'canonical_model': 'app.db.telephony_models.CallDebugArtifact', 'canonical_table': CallDebugArtifact.__tablename__, 'alembic_heads': scripts.get_heads()}, 'database_scope': 'ORM metadata and migration graph only; no external/production database queried', 'legacy_physical_lines': len(legacy_path.read_text().splitlines()), 'source_hashes': {str(p.relative_to(ROOT)): sha(p) for p in [legacy_path, ROOT/'app/api/call_debug_routes.py', ROOT/'app/telephony/pcap.py', ROOT/'app/telephony/media_storage.py', ROOT/'alembic/versions/0062_drop_pcap_artifacts.py', ROOT/'alembic/versions/0076_call_debug_artifacts.py', ROOT/'alembic/versions/0091_call_debug_pcap_metadata.py']}})
# Do not inject a replacement model or import/mount the broken router. Evaluate
# its isolated response classes against the real media_storage return contract.
from pydantic import BaseModel, ConfigDict, ValidationError
from app.telephony import media_storage
media_storage.settings = SimpleNamespace(recording_url_ttl_seconds=120, jwt_secret='local-audit-only-not-a-provider-credential')
grant = media_storage.issue(uuid.UUID(int=1), uuid.UUID(int=2), now=1000)
classes = [n for n in legacy_tree.body if isinstance(n, ast.ClassDef) and n.name in {'_Strict', 'PcapDownloadOut'}]
namespace = {'BaseModel': BaseModel, 'ConfigDict': ConfigDict, 'Optional': Optional, '__name__': '__audit_schemas__'}
exec(compile(ast.Module(body=classes, type_ignores=[]), '<isolated-legacy-response-schemas>', 'exec'), namespace)
try:
    namespace['PcapDownloadOut'](id='audit-artifact', call_id='audit-call', download_token=grant, expires_at='audit-expiry')
    validation = {'accepted': True}
except ValidationError as exc:
    validation = {'accepted': False, 'exception_type': type(exc).__name__, 'fields': [{'field': '.'.join(map(str,e['loc'])), 'type': e['type']} for e in exc.errors(include_input=False)]}
assert validation['accepted'] is False
fallback_if = next(n for n in ast.walk(legacy_tree) if isinstance(n, ast.If) and isinstance(n.test, ast.BoolOp) and 'token.startswith' in ast.unparse(n.test))
expr = compile(ast.Expression(body=fallback_if.test), '<actual-fallback-rejection-expression>', 'eval')
probes = [{'description': 'non-prefix string length 10', 'length':10, 'rejected': eval(expr, {}, {'token':'x'*10})}, {'description':'prefix-only string length 5', 'length':5, 'rejected': eval(expr, {}, {'token':'pcap_'})}, {'description':'short non-prefix string length 3', 'length':3, 'rejected':eval(expr, {}, {'token':'xxx'})}]
assert [p['rejected'] for p in probes] == [False, False, True]
save('dormant-contract-probes.json', {'scope': 'LOCAL_CONTRACT_PROBE, not exposed-route exploitation or mounted endpoint execution', 'no_missing_model_stub_or_mount': True, 'real_issuer_return_type':type(grant).__name__, 'real_grant_lifetime_seconds':grant.expires_at-1000, 'legacy_response_string_contract':validation, 'fallback_guard_line':fallback_if.lineno, 'fallback_guard_rejects':probes, 'limitations':'Fallback is conditional on verifier import failing; current module fails earlier on absent model and is unmounted. These are dormant code hazards if revived, not evidence of an active public vulnerability. Dummy in-process signing settings only; no existing secrets used or printed.'})
assert measurement_provenance(ROOT)['source_inputs_sha256'] == source
save('source-check.json', {'source_inputs_unchanged':True, 'source_inputs_sha256':source, 'baseline_head':baseline, 'runtime_route_count':len(app.routes), 'retirement_authorized':False, 'retirement_or_mount_performed':False})
print(json.dumps({'source_inputs_unchanged':True,'reference_matches':len(refs),'runtime_related_routes':len(live),'legacy_declared_routes':len(routes),'python_importers_of_orphan':len(python_imports),'api_modules_imported_or_attempted':len(imports),'api_import_failures':failures,'response_contract_probe':validation,'dormant_fallback_probe_rejections':[p['rejected'] for p in probes],'go_tool_available':bool(__import__('shutil').which('go'))},indent=2))
