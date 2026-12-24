import json
import subprocess
import sys
from pathlib import Path
from tests.truth.gap_draft_helpers import setup_gap_root


SCANNER = Path(__file__).resolve().parents[2] / 'scripts/scan_declared_gaps.py'


def run(root, *args):
    result = subprocess.run([sys.executable, str(SCANNER), '--root', str(root), *args], capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")
    return result.returncode, result.stdout


def test_cli_omits_source_by_default_but_can_show_it_for_local_review(tmp_path):
    setup_gap_root(tmp_path, 'status_code=501 # sensitive_example\n')
    code, output = run(tmp_path)
    assert code == 1 and 'sensitive_example' not in output
    assert 'text' not in json.loads(output)['findings'][0]
    code, output = run(tmp_path, '--include-source')
    assert code == 1 and 'sensitive_example' in output


def test_incomplete_inputs_return_two_and_no_success(tmp_path):
    setup_gap_root(tmp_path)
    (tmp_path / 'scripts/declared_gaps_allowlist.json').unlink()
    code, output = run(tmp_path)
    assert code == 2
    assert json.loads(output)['complete'] is False
