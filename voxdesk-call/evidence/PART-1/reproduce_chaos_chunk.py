import json,sys,subprocess
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from scripts import pytest_chunks as r
selected=json.loads(Path('artifacts/part1-remaining/selection.json').read_text())['selected_nodes']
chunk=r.chunk_nodes([n for n in selected if n.partition('::')[0] not in r._SUBPROCESS_HEAVY_FILES],200)[7]
args=[sys.executable,'/home/user/safe_part1_pytest.py',*chunk,'-q','--tb=short','--timeout=20','--junitxml=artifacts/part1-tail/chaos-original-order.xml']
if '--diagnose' in sys.argv:
 args+=['-p','cache_loop_diagnostic']; import os;os.environ['PYTHONPATH']='/home/user:'+os.environ.get('PYTHONPATH','')
raise SystemExit(subprocess.call(args))
