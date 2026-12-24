from scripts.make_due_diligence_pack import _parse_verified_matrix, generate_listing_copy


def test_offline_label_is_not_promoted_to_live_in_pack(tmp_path):
    sales = tmp_path / 'docs/SALES'
    sales.mkdir(parents=True)
    (sales / 'FEATURE_MATRIX_VERIFIED.md').write_text(
        '| Feature | Test status | Evidence tier | Provider evidence | Evidence | Last verified date |\n'
        '|---|---|---|---|---|---|\n'
        '| 1: Example | LIVE (offline) | LIVE_FAKE | N/A | `tests/f.py::test_x` | 2026-11-20 |\n', encoding="utf-8"
    )
    rows = _parse_verified_matrix(tmp_path)
    assert rows[0]['status'] == 'LIVE (offline)'
    assert rows[0]['evidence_tier'] == 'LIVE_FAKE'
    assert rows[0]['provider_evidence'] == 'N/A'
    generate_listing_copy(tmp_path, rows, {'table_count': 0, 'migration_head': 'unknown'})
    copy = (sales / 'LISTING_COPY.md').read_text(encoding="utf-8")
    assert '**[Matrix #1] Example (`LIVE`)**' not in copy
    assert 'Example (`LIVE (offline)`)' in copy
    assert '100% technical accuracy' not in copy
