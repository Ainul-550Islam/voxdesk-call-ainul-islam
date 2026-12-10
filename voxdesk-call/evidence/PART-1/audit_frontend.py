"""Read-only frontend retirement decision audit; no files regenerated or retired."""
from pathlib import Path
from collections import Counter
from dataclasses import asdict
import hashlib
import json
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT/'scripts')]
import yaml
import ui_parity as parity
import port_vite_pages as port
from scripts.repo_stats import measurement_provenance
OUT = ROOT/'artifacts/part1-frontend-audit'
OUT.mkdir(parents=True,exist_ok=True)
BASE = 'part-1-before-frontend-audit'
def git(*args):
    return subprocess.check_output(['git',*args],cwd=ROOT)
def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def save(name,data):
    (OUT/name).write_text(json.dumps(data,indent=2)+'\n')
source=measurement_provenance(ROOT)['source_inputs_sha256']
assert source=='9a9dbc788a0f00883255508444b9205977083997465ce93d5556c7791751933b'
tracked=git('ls-tree','-r','--name-only',BASE).decode().splitlines()
inventory={}
for prefix in ['dashboard/','dashboard-next/','dashboard-next/vite-port/']:
    files=[ROOT/p for p in tracked if p.startswith(prefix)]
    inventory[prefix]={'files':len(files),'bytes':sum(p.stat().st_size for p in files),'physical_lines':sum(len(p.read_bytes().splitlines()) for p in files),'suffix_counts':dict(Counter(p.suffix for p in files)),'paths':[str(p.relative_to(ROOT)) for p in files]}
save('inventory.json',inventory)
# Separate filesystem/build references from ordinary /dashboard URL paths.
pattern=re.compile(r'(?<![\w-])dashboard/(?:src|package(?:-lock)?\.json|vite\.config|tsconfig|tests|e2e|scripts|dist)|(?:cd\s+dashboard(?:\s|/|$))|working-directory:\s*[\x27\x22]?dashboard(?:[\x27\x22]?\s*$)|(?:[\x27\x22]dashboard[\x27\x22])')
refs=[];text_count=0
for rel in tracked:
    p=ROOT/rel
    if not p.is_file():continue
    data=p.read_bytes()
    if b'\0' in data:continue
    try:text=data.decode('utf-8')
    except UnicodeDecodeError:continue
    text_count+=1
    for num,line in enumerate(text.splitlines(),1):
        if pattern.search(line):
            category=('legacy_tree' if rel.startswith('dashboard/') else 'next_source_or_provenance' if rel.startswith('dashboard-next/') else 'historical_or_evidence' if rel.startswith(('reports/','evidence/','docs/archive/')) else 'tests' if rel.startswith('tests/') else 'workflow_or_build' if rel.startswith(('.github/','scripts/')) or Path(rel).name.startswith(('Makefile','Dockerfile','docker-compose')) else 'docs_or_config')
            refs.append({'path':rel,'line':num,'category':category,'excerpt':line.strip()[:400]})
save('references.json',{'baseline_tag':BASE,'text_files_read':text_count,'pattern':pattern.pattern,'matches':refs,'matched_lines':len(refs),'by_category':dict(Counter(r['category'] for r in refs)),'limits':'Filesystem/name exact-pattern scan; excludes binary/non-UTF8 and does not establish external/computed consumer absence. URL /dashboard alone is deliberately not treated as a legacy tree dependency.'})
routes=parity.read_vite_routes();frozen=json.loads((ROOT/'docs/ui_parity_routes.json').read_text())['routes']
rows,problems,provenance=parity.build_rows(write_snapshot=False)
live=[asdict(r) for r in routes]
assert live==frozen
assert len(rows)==116 and not problems
save('route-contracts.json',{'live_routes':live,'frozen_routes_equal_live':True,'route_count':len(rows),'counts':dict(Counter(r.state for r in rows)),'parity_problems':problems,'provenance':provenance,'rows':[asdict(r) for r in rows],'limits':'Structural mapping/existence, not browser/render/accessibility/API workflow or hash/deep-link compatibility proof.'})
# Do not equate port --check with byte-for-byte drift detection: inspect its actual contract.
marketing=port.read_routes()
roots=[port.find_component(r.component) for r in marketing]+[port.find_component(p.component) for p in port.CONSOLE_PAGES]
assert all(roots)
reachable=port.closure(roots)
comparisons=[]
for p in reachable:
    rel=p.relative_to(port.VITE_SRC).as_posix();text=p.read_text(encoding='utf-8',errors='replace')
    for a,b in port.ADAPTATIONS.get(rel,()):text=text.replace(a,b)
    expected=port.TS_NOCHECK+text;dest=port.target_path(p)
    comparisons.append({'source':str(p.relative_to(ROOT)),'destination':str(dest.relative_to(ROOT)),'destination_exists':dest.is_file(),'matches_generator_expected_bytes':dest.is_file() and dest.read_bytes()==expected.encode(),'source_sha256':sha(p),'destination_sha256':sha(dest) if dest.is_file() else None})
save('vendored-comparison.json',{'marketing_routes':len(marketing),'console_component_roots':len(port.CONSOLE_PAGES),'reachable_files':len(reachable),'forbidden_pattern_findings':port.check_copied_tree(reachable),'matches':sum(x['matches_generator_expected_bytes'] for x in comparisons),'mismatches':[x for x in comparisons if not x['matches_generator_expected_bytes']],'all_comparisons':comparisons,'note':'port_vite_pages.py --check checks forbidden patterns/missing components; it does NOT compare copied destination bytes. This independent comparison applies the current generator header/adaptations without writing. Differences need review, not blind regeneration.'})
# Resolve import/export/require literals that could cross into the original tree.
imports=[];cross=[]
imp=re.compile(r'(?:\bfrom\s*|\bimport\s*\(\s*|\brequire\s*\(\s*|\bimport\s*)[\x27\x22]([^\x27\x22]+)[\x27\x22]')
for rel in tracked:
    if not rel.startswith(('dashboard-next/','sdk/')) or Path(rel).suffix not in {'.js','.jsx','.ts','.tsx','.mjs','.cjs'}:continue
    for num,line in enumerate((ROOT/rel).read_text(errors='replace').splitlines(),1):
        if line.strip().startswith(('//','*')):continue
        for m in imp.finditer(line):
            value=m.group(1)
            if value.startswith('.'):
                resolved=(ROOT/rel).parent.joinpath(value).resolve()
                if resolved.is_relative_to(ROOT/'dashboard'):
                    cross.append({'path':rel,'line':num,'specifier':value,'resolved':str(resolved.relative_to(ROOT))})
            if 'vite-port' in value or 'dashboard/src' in value:imports.append({'path':rel,'line':num,'specifier':value})
save('import-boundaries.json',{'literal_cross_imports_from_next_or_sdk_into_original_dashboard':cross,'vendored_or_original_named_imports':imports,'limits':'Regex import-literal and relative-path scan, not complete JS AST/bundler execution; aliases/computed imports/external use not fully resolved.'})
compose={}
for file in ['docker-compose.yml','docker-compose.prod.yml','docker-compose.staging.yml']:
    doc=yaml.safe_load((ROOT/file).read_text());services=doc['services'];compose[file]={'service_names':sorted(services),'frontend_services':{k:{x:v[x] for x in ['build','image','ports','depends_on','command'] if x in v} for k,v in services.items() if k in ['web','dashboard','nginx']}}
save('deployment.json',{'compose':compose,'production_caddy_web_route':'reverse_proxy web:3000' in (ROOT/'Caddyfile').read_text(),'dev_nginx_default_upstream':'API, not a Next or Vite frontend; / requires optional API static export, Next configured standalone','vite_fixture_default':'Disabled; opt-in dev-only VOXDESK_ENABLE_PREVIEW_API_FIXTURES=true, labelled fixture headers; not live proof','vite_vs_next_manifest':{name:json.loads((ROOT/name/'package.json').read_text()) for name in ['dashboard','dashboard-next']},'builds_or_docker_stack_executed':False})
assert measurement_provenance(ROOT)['source_inputs_sha256']==source
save('source-check.json',{'baseline_tag':BASE,'source_inputs_sha256':source,'source_inputs_unchanged':True,'retirement_authorized':False,'retirement_or_support_policy_change_performed':False,'next_vite_port_preserved':True})
print(json.dumps({'inventory':{k:{a:v[a] for a in ['files','bytes','physical_lines']} for k,v in inventory.items()},'text_files_read':text_count,'reference_lines':len(refs),'route_states':dict(Counter(r.state for r in rows)),'frozen_snapshot_equal_live':True,'reachable_port_files':len(reachable),'generator_byte_matches':sum(x['matches_generator_expected_bytes'] for x in comparisons),'generator_byte_mismatches':sum(not x['matches_generator_expected_bytes'] for x in comparisons),'literal_next_sdk_cross_imports':len(cross),'retirement_authorized':False},indent=2))
