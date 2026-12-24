import json
import pytest
from scripts import scan_declared_gaps as scanner
from tests.truth.gap_draft_helpers import gap_doc, setup_gap_root


def report(root):
    return scanner.collect_report(root, gap_doc(root), root / "scripts/declared_gaps_allowlist.json")


def test_report_does_not_auto_approve_new_501(tmp_path):
    setup_gap_root(tmp_path)
    assert report(tmp_path)["ok"]
    (tmp_path / "app/example.py").write_text("status_code=501\n", encoding="utf-8")
    found = report(tmp_path)
    assert not found["ok"] and found["unlisted_count"] == 1
    identifier = found["findings"][0]["id"]
    gap_doc(tmp_path).write_text(f"<!-- declared-gap:{identifier} --> Endpoint unavailable.\n", encoding="utf-8")
    assert report(tmp_path)["findings"][0]["disposition"] == "documented"
    (tmp_path / "app/example.py").write_text("status_code=501\nstatus_code=501\n", encoding="utf-8")
    assert report(tmp_path)["unlisted_count"] == 1


def test_bad_inputs_do_not_return_a_complete_report(tmp_path):
    setup_gap_root(tmp_path)
    (tmp_path / "scripts/declared_gaps_allowlist.json").write_text(json.dumps({"schema": 1, "exceptions": [None]}), encoding="utf-8")
    with pytest.raises(scanner.ScanError):
        report(tmp_path)
