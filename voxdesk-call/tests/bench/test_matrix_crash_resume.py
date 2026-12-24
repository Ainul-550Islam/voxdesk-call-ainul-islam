import subprocess
import sys
from pathlib import Path
from bench.matrix_store import MatrixStore
from tests.bench.matrix_fixtures import plan_for


ROOT = Path(__file__).resolve().parents[2]


def test_process_crash_leaves_running_reservation_without_auto_retry(tmp_path):
    path = tmp_path / 'crash.sqlite'
    program = '''
import os, sys
from pathlib import Path
from bench.matrix_store import MatrixStore
from tests.bench.matrix_fixtures import plan_for
store = MatrixStore(Path(sys.argv[1]))
store.initialize(plan_for(budget=1))
assert store.claim_next() is not None
os._exit(23)
'''
    result = subprocess.run([sys.executable, '-c', program, str(path)], cwd=ROOT, check=False)
    assert result.returncode == 23
    store = MatrixStore(path)
    store.initialize(plan_for(budget=1))
    report = store.summary()
    assert report['counts']['running'] == 1 and report['counts']['pending'] == 1
    assert report['synthetic_units_consumed'] == 1
    assert store.claim_next() is None
