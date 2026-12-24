import json
from pathlib import Path
import subprocess
import sys
from tests.truth.gap22_support import review, report, tree

SCANNER = Path(__file__).resolve().parents[2] / "scripts/scan_declared_gaps.py"


def run(root, *args):
    return subprocess.run([sys.executable, str(SCANNER), '--root', str(root), *args],
                          capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")


def test_cli_hides_source_unless_explicitly_requested(tmp_path):
    _, doc, allow = tree(tmp_path, 'raise HTTPException(501, detail="PRIVATE-TEST-VALUE")\n')
    plain = run(tmp_path)
    assert plain.returncode == 1 and 'PRIVATE-TEST-VALUE' not in plain.stdout
    exposed = run(tmp_path, '--include-source')
    assert exposed.returncode == 1 and 'PRIVATE-TEST-VALUE' in exposed.stdout
    item = report(tmp_path, doc, allow)["findings"][0]
    review(doc, item, "A reviewed test-only exception")
    assert run(tmp_path).returncode == 0


def test_invalid_input_reports_incomplete(tmp_path):
    _, _, allow = tree(tmp_path, 'raise HTTPException(501)\n')
    allow.unlink()
    result = run(tmp_path)
    assert result.returncode == 2
    assert json.loads(result.stdout)['complete'] is False
