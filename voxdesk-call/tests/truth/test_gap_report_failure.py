import pytest
from scripts import make_due_diligence_pack as pack, scan_declared_gaps as scanner
from tests.truth.gap_draft_helpers import gap_doc, setup_gap_root


def test_generation_fails_closed_and_preserves_document_if_allowlist_invalid(tmp_path):
    setup_gap_root(tmp_path, 'status_code=501\n')
    original = gap_doc(tmp_path).read_bytes()
    (tmp_path / 'scripts/declared_gaps_allowlist.json').write_text('{broken', encoding="utf-8")
    with pytest.raises(scanner.ScanError):
        pack.generate_known_limitations(tmp_path, [], repo_stats={})
    assert gap_doc(tmp_path).read_bytes() == original


def test_generation_fails_before_overwriting_invalid_manual_marker(tmp_path):
    setup_gap_root(tmp_path)
    gap_doc(tmp_path).write_text('<!-- declared-gap:broken --> incomplete\n', encoding="utf-8")
    original = gap_doc(tmp_path).read_bytes()
    with pytest.raises(scanner.ScanError):
        pack.generate_known_limitations(tmp_path, [], repo_stats={})
    assert gap_doc(tmp_path).read_bytes() == original


def test_generation_fails_for_unscannable_symlink(tmp_path):
    setup_gap_root(tmp_path)
    try:
        (tmp_path / 'app/alias.py').symlink_to(tmp_path / 'app/example.py')
    except OSError as exc:
        pytest.skip(f'cannot create symlinks here: {exc}')
    with pytest.raises(scanner.ScanError):
        pack.generate_known_limitations(tmp_path, [], repo_stats={})
