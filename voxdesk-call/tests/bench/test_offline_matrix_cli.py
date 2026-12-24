import json
import subprocess
import sys
from pathlib import Path
import yaml
from tests.bench.matrix_fixtures import scenarios


ROOT = Path(__file__).resolve().parents[2]


def test_cli_real_offline_reference_case_and_resume(tmp_path):
    folder = tmp_path / 'scenarios'
    folder.mkdir()
    (folder / 'one.yaml').write_text(yaml.safe_dump({'scenarios': scenarios(2)}), encoding="utf-8")
    db = tmp_path / 'state.sqlite'
    args = [sys.executable, '-m', 'bench.matrix', '--database', str(db),
            '--scenarios-dir', str(folder), '--simulated-budget-units', '1', '--max-new-cases', '1']
    first = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=True, encoding="utf-8", errors="replace")
    second = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=True, encoding="utf-8", errors="replace")
    a, b = json.loads(first.stdout), json.loads(second.stdout)
    assert a == b
    assert a['counts']['finished'] == 1 and a['counts']['pending'] == 1
    assert a['provider_fakes'] and a['budget_kind'] == 'simulated_units_not_currency'
    assert not a['complete']


def test_cli_does_not_offer_live_or_external_flags(tmp_path):
    result = subprocess.run([sys.executable, '-m', 'bench.matrix', '--database', str(tmp_path / 'x.sqlite'),
                             '--simulated-budget-units', '1', '--live'], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 2
    assert not (tmp_path / 'x.sqlite').exists()
