from scripts import make_due_diligence_pack as pack, scan_declared_gaps as scanner
from tests.truth.gap_draft_helpers import gap_doc, setup_gap_root


def test_report_never_prints_matched_source_text_or_auto_approves(tmp_path):
    setup_gap_root(tmp_path, 'status_code=501 # SECRET_VALUE_DO_NOT_PUBLISH\n')
    report = scanner.collect_report(tmp_path, gap_doc(tmp_path), tmp_path / 'scripts/declared_gaps_allowlist.json')
    identifier = report['findings'][0]['id']
    pack.generate_known_limitations(tmp_path, [], repo_stats={})
    generated = gap_doc(tmp_path).read_text(encoding="utf-8")
    assert 'SECRET_VALUE_DO_NOT_PUBLISH' not in generated
    assert identifier in generated and 'unlisted' in generated
    assert '<!-- declared-gap:' not in generated
    assert scanner.collect_report(tmp_path, gap_doc(tmp_path), tmp_path / 'scripts/declared_gaps_allowlist.json')['unlisted_count'] == 1


def test_manual_review_survives_regeneration_without_duplicate_markers(tmp_path):
    setup_gap_root(tmp_path, 'status_code=501\n')
    report = scanner.collect_report(tmp_path, gap_doc(tmp_path), tmp_path / 'scripts/declared_gaps_allowlist.json')
    identifier = report['findings'][0]['id']
    marker = f'<!-- declared-gap:{identifier} --> Endpoint not available.'
    gap_doc(tmp_path).write_text('# Existing\n' + marker + '\n', encoding="utf-8")
    pack.generate_known_limitations(tmp_path, [], repo_stats={})
    pack.generate_known_limitations(tmp_path, [], repo_stats={})
    generated = gap_doc(tmp_path).read_text(encoding="utf-8")
    assert generated.count(marker) == 1
    assert scanner.collect_report(tmp_path, gap_doc(tmp_path), tmp_path / 'scripts/declared_gaps_allowlist.json')['ok']
