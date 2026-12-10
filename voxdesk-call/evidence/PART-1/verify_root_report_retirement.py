"""Verify explicit root-report-only retirement; no product or test edits."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'artifacts/part1-report-retirement'
BASE = 'part-1-before-root-report-retirement'
def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)
def save(name, value):
    (OUT / name).write_text(json.dumps(value, indent=2) + '\n')
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

assert not (ROOT / 'FINAL_TEST_RESULTS.json').exists()
assert git('ls-files','--','FINAL_TEST_RESULTS.json') == b''
approval = json.loads((OUT/'approval.json').read_text())
assert approval['approval'] == 'EXPLICIT_USER_SELECTION'
original = git('show',f'{BASE}:voxdesk-call/FINAL_TEST_RESULTS.json')
assert hashlib.sha256(original).hexdigest() == approval['sha256_before']
assert len(original) == approval['bytes_removed'] == 329
# Compare every original blob, not only selected runtime paths.
reporting = {'evidence/PART-1/commands.jsonl','evidence/PART-1/REPORT.md','evidence/PART-1/OWNER_DECISIONS.md','evidence/PART-1/DELIVERY.md','evidence/BLOCKED/RI-03.md','evidence/BLOCKED/LP-10.md'}
unchanged = []
changes = []
for row in git('ls-tree','-rz',BASE).split(b'\0'):
    if not row:
        continue
    meta, name = row.split(b'\t')
    mode, typ, sha = meta.split()
    rel = os.fsdecode(name)
    p = ROOT / rel
    old = git('cat-file','blob',sha.decode())
    current = os.readlink(p).encode() if p.is_symlink() else p.read_bytes() if p.is_file() else None
    if current != old:
        changes.append(rel)
        assert rel == 'FINAL_TEST_RESULTS.json' or rel in reporting, rel
    else:
        unchanged.append(rel)
assert 'FINAL_TEST_RESULTS.json' in changes
prior = json.loads((OUT/'prior-artifacts.json').read_text())
for row in prior:
    p = ROOT / row['path']
    assert p.stat().st_size == row['bytes'] and digest(p) == row['sha256'], row['path']
from scripts.repo_stats import measurement_provenance, _source_files
source = measurement_provenance(ROOT)['source_inputs_sha256']
stats = json.loads((ROOT/'docs/STATS.json').read_text())
assert source == stats['provenance']['source_inputs_sha256'] == approval['source_inputs_sha256']
sources = _source_files(ROOT)
assert len(sources) == stats['source_files'] == 1959
assert sum(len(p.read_text(encoding='utf-8',errors='replace').splitlines()) for p in sources) == stats['source_physical_lines'] == 449540
from scripts.pytest_chunks import parse_junit_xml
parsed = parse_junit_xml(OUT/'guard.xml')
old = json.loads((ROOT/'artifacts/part1-report-audit/guard-results.json').read_text())
nodes = [{'nodeid':r['nodeid'],'status':r['status'],'duration_seconds':r['time_seconds']} for r in parsed['testcases']]
assert {n['nodeid'] for n in nodes} == {n['nodeid'] for n in old['nodes']}
assert len(nodes) == 2 and all(n['status']=='passed' for n in nodes)
counts = {k:sum(n['status']==k for n in nodes) for k in ('passed','failed','error','skipped','xfailed','xpassed','not_run')}
save('guard-results.json', {'scope':'Post-retirement standalone original guard/scanner tests; exact same identities as read-only audit; no original assertion/ROOT edits. Ancestor conftests and plugin autoload excluded, built-in tmp_path only. Not full truth or sale gate.','population':2,'collected':2,'recorded':2,'source_inputs_sha256':source,'counts':counts,'duration_seconds':parsed['time_seconds'],'nodes':nodes})
save('preservation.json', {'baseline_tag':BASE,'root_file_removed':True,'root_file_no_longer_tracked':True,'bytes_removed':329,'physical_lines_removed':7,'baseline_tracked_paths':len(unchanged)+len(changes),'unchanged_original_blobs':len(unchanged),'only_original_blob_changes':changes,'allowed_reporting_changes':sorted(reporting),'prior_artifact_files_verified_unchanged':len(prior),'source_inputs_sha256':source,'source_inputs_unchanged':True,'source_files':1959,'source_physical_lines':449540,'unchanged_stats_recorded_routes':stats['registered_routes'],'unchanged_stats_recorded_full_collection':stats['collected_pytest_nodes'],'no_new_full_collection_or_runtime_route_import':True,'canonical_summary_and_stats_unchanged':True,'no_test_guard_frontend_runtime_dependency_migration_config_edits':True,'no_provider_database_or_service_execution':True})
print(json.dumps({'root_file_removed':True,'prior_artifact_files_verified_unchanged':len(prior),'source_inputs_sha256':source,'guard_counts':counts,'source_files':1959,'source_physical_lines':449540,'baseline_original_blob_changes':changes},indent=2))
