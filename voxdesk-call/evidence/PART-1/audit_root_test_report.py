"""Read-only audit of root FINAL_TEST_RESULTS.json; never retire or regenerate it."""
from __future__ import annotations
import ast
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
BASE = 'part-1-before-report-audit'
OUT = ROOT / 'artifacts/part1-report-audit'
OUT.mkdir(parents=True, exist_ok=True)

def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)
def sha(data):
    return hashlib.sha256(data).hexdigest()
def save(name, data):
    (OUT / name).write_text(json.dumps(data, indent=2) + '\n')

rel = 'FINAL_TEST_RESULTS.json'
p = ROOT / rel
before = p.read_bytes()
baseline = git('show', f'{BASE}:voxdesk-call/{rel}')
assert before == baseline
payload = json.loads(before)
stats = json.loads((ROOT/'docs/STATS.json').read_text())
from scripts.repo_stats import measurement_provenance
source = measurement_provenance(ROOT)['source_inputs_sha256']
assert source == stats['provenance']['source_inputs_sha256'] == '9a9dbc788a0f00883255508444b9205977083997465ce93d5556c7791751933b'
save('file-facts.json', {'baseline_tag': BASE, 'path': rel, 'bytes': len(before), 'physical_lines': len(before.splitlines()), 'sha256': sha(before), 'git_blob_oid': git('rev-parse',f'{BASE}:voxdesk-call/{rel}').decode().strip(), 'keys': sorted(payload), 'content': payload, 'population_is_collection_only': True, 'current_collected_nodes_from_stats_not_a_fresh_full_collection': stats['collected_pytest_nodes'], 'population_difference': stats['collected_pytest_nodes']-payload['population'], 'node_level_outcomes_present': 'tests' in payload or 'nodes' in payload, 'junit_or_execution_source_provenance_present': any(k in payload for k in ('artifacts','execution_source_inputs_sha256','source_inputs_sha256')), 'source_inputs_sha256':source, 'read_only':True})

# Use a fixed delivered baseline inventory; new audit notes cannot count themselves.
paths = git('ls-tree','-r','--name-only',BASE).decode().splitlines()
refs = []
texts = 0
binary_or_non_utf8 = []
for path in paths:
    f = ROOT/path
    if not f.is_file():
        continue
    data = f.read_bytes()
    if b'\0' in data:
        binary_or_non_utf8.append(path)
        continue
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        binary_or_non_utf8.append(path)
        continue
    texts += 1
    for line, value in enumerate(text.splitlines(),1):
        if 'final_test_results' not in value.lower():
            continue
        category = ('evidence_or_historical_reporting' if path.startswith(('evidence/','reports/')) else 'code_test_config' if path.endswith(('.py','.sh','.yml','.yaml','.toml','.json')) or '.github/' in path or Path(path).name.startswith('Makefile') else 'other_text')
        refs.append({'path':path,'line':line,'category':category,'excerpt':value.strip()[:500]})
save('references.json', {'inventory_tag':BASE, 'tracked_paths':len(paths),'text_files_read':texts,'non_text_skipped':binary_or_non_utf8,'match_lines':len(refs),'matches_by_category':dict(Counter(r['category'] for r in refs)),'matches':refs,'limitations':'Case-insensitive basename exact-text scan over all UTF-8 baseline tracked files. Does not prove absence of computed/reflected paths, untracked tooling, external consumers or deployed copies.'})

# Resolve simple file paths from the scripts that share this basename.
def resolve(node, values):
    if isinstance(node,ast.Constant) and isinstance(node.value,str): return node.value
    if isinstance(node,ast.Name): return values.get(node.id)
    if isinstance(node,ast.BinOp) and isinstance(node.op,ast.Div):
        left,right=resolve(node.left,values),resolve(node.right,values)
        if left is not None and right is not None:return left.rstrip('/')+'/'+right
    return None
contracts=[]
for path in sorted({r['path'] for r in refs if r['path'].startswith('scripts/') and r['path'].endswith('.py')}):
    tree=ast.parse((ROOT/path).read_text()); values={'ROOT':'<PRODUCT_ROOT>'};bindings=[]
    for node in tree.body:
        if isinstance(node,ast.Assign):
            value=resolve(node.value,values)
            for t in node.targets:
                if isinstance(t,ast.Name) and value is not None:
                    values[t.id]=value
                    if 'FINAL_TEST_RESULTS' in value.upper():bindings.append({'name':t.id,'line':node.lineno,'path':value})
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
            local=dict(values)
            for inner in ast.walk(node):
                if isinstance(inner,ast.Assign):
                    value=resolve(inner.value,local)
                    for t in inner.targets:
                        if isinstance(t,ast.Name) and value is not None:
                            local[t.id]=value
                            if 'FINAL_TEST_RESULTS' in value.upper():bindings.append({'function':node.name,'name':t.id,'line':inner.lineno,'path':value})
    contracts.append({'script':path,'resolved_test_result_bindings':bindings,'note':'Classifier-only references have no file-path binding.'})
assert all('<PRODUCT_ROOT>/artifacts/FINAL_TEST_RESULTS.json'==b['path'] for c in contracts for b in c['resolved_test_result_bindings'])
save('path-contracts.json',{'contracts':contracts,'all_resolved_producer_consumer_paths_under_artifacts':True,'root_reader_in_code':'Only the explicit file-absence guard; inventory classifier recognises the basename but does not open it.','current_canonical_summary':'reports/TEST_EVIDENCE_SUMMARY.json','no_validated_script_execution':'No legacy validation/provider generator was executed; this is AST path resolution only.'})

# Independent read-only snapshots of ALL assertions, including those masked by
# the failing one. This does not change or rerun the guard with a fake filesystem.
mod_path=ROOT/'tests/truth/test_repo_size_budget.py'
spec=importlib.util.spec_from_file_location('audit_original_size_guard',mod_path)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
func=next(n for n in ast.parse(mod_path.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=='test_repository_respects_size_and_artifact_budget')
values=dict(vars(module));predicates=[]
def evaluate(node):return eval(compile(ast.Expression(node),str(mod_path), 'eval'),values)
def walk(statements):
    for node in statements:
        if isinstance(node,ast.Assign):
            assert len(node.targets)==1 and isinstance(node.targets[0],ast.Name)
            values[node.targets[0].id]=evaluate(node.value)
        elif isinstance(node,ast.Assert):
            predicates.append({'line':node.lineno,'expression':ast.unparse(node.test),'satisfied':bool(evaluate(node.test)),'loop_path':str(values.get('compacted',''))})
        elif isinstance(node,ast.For):
            assert isinstance(node.target,ast.Name)
            for v in evaluate(node.iter):values[node.target.id]=v;walk(node.body)
        else:raise AssertionError(f'unexpected guard statement: {type(node).__name__}')
walk(func.body)
failures=[r for r in predicates if not r['satisfied']]
assert len(failures)==1 and failures[0]['line']==26
save('guard-predicates.json',{'scope':'Independent predicate inventory at the unchanged real root; NOT a patched-test pass or deletion simulation. Original pytest guard still fails.','predicates':predicates,'unsatisfied':failures,'report':values['report']})

history=[]
for commit in git('log','--follow','--format=%H','--',rel).decode().splitlines():
    data=git('show',f'{commit}:voxdesk-call/{rel}')
    item={'commit':commit,'subject':git('show','-s','--format=%s',commit).decode().strip(),'author_date':git('show','-s','--format=%aI',commit).decode().strip(),'bytes':len(data),'physical_lines':len(data.splitlines()),'sha256':sha(data)}
    try:
        old=json.loads(data);item['json_keys']=sorted(old) if isinstance(old,dict) else None
        item['tests_entries']=len(old['tests']) if isinstance(old,dict) and isinstance(old.get('tests'),list) else None
    except (ValueError,TypeError):item['json_parsed']=False
    history.append(item)
save('history.json',{'scope':'Exact path history metadata/hashes only; no historical multi-megabyte dump duplicated','revisions':history,'historical_part10_claims_deletion':True,'part10_report_digest_prefix':'d740f92ae62c8fe9','current_digest_matches_claimed_deleted_digest':sha(before).startswith('d740f92ae62c8fe9')})
assert p.read_bytes()==before
save('source-check.json',{'baseline_tag':BASE,'root_report_unchanged':True,'root_report_sha256':sha(before),'source_inputs_sha256':source,'source_inputs_unchanged':measurement_provenance(ROOT)['source_inputs_sha256']==source,'retirement_authorized':False,'retirement_or_move_performed':False,'root_report_excluded_from_source_stats_and_source_fingerprint':True,'database_provider_or_runtime_import_execution':False})
print(json.dumps({'report_bytes':len(before),'report_sha256':sha(before),'baseline_paths':len(paths),'text_files_read':texts,'reference_match_lines':len(refs),'code_test_config_references':[r for r in refs if r['category']=='code_test_config'],'root_population':payload['population'],'latest_collected_population':stats['collected_pytest_nodes'],'guard_assertions_evaluated':len(predicates),'unsatisfied':failures,'historical_revisions':len(history),'all_resolved_legacy_paths_under_artifacts':True,'retirement_authorized':False},indent=2))
