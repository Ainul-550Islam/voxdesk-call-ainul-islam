"""Regression contracts for PART-1 claim downgrades and artifact scoping."""
from datetime import date
from pathlib import Path
import yaml
from scripts.generate_feature_matrix import render
from scripts.make_due_diligence_pack import generate_listing_copy

ROOT = Path(__file__).resolve().parents[2]


def test_conference_manifest_is_partial():
    features = yaml.safe_load((ROOT / 'tests/truth/feature_manifest.yaml').read_text(encoding="utf-8"))['features']
    assert next(f for f in features if f['id'] == 13)['status'] == 'PARTIAL'
    for identity in (42, 43):
        f = next(f for f in features if f['id'] == identity)
        assert f['evidence_junit'] == 'evidence/PART-1/PX-15-junit.xml'
        assert (ROOT / f['evidence_junit']).is_file()


def test_partial_status_cannot_grant_a_full_evidence_tier():
    f = {'id': 13, 'name': 'Transfer', 'status': 'PARTIAL',
         'evidence_tier': 'LIVE_FAKE', 'evidence_tests': ['tests/example.py::test_transfer']}
    text = render([f], {'tests/example.py::test_transfer': True}, '2026-12-02', reference_date=date(2026, 12, 2))
    assert '| PARTIAL | API_ONLY |' in text


def test_listing_never_advertises_partial_or_unproven_rows(tmp_path):
    (tmp_path / 'docs/SALES').mkdir(parents=True)
    base = {'id': '13', 'feature': 'Transfer', 'status': 'PARTIAL',
            'provider_evidence': 'API_ONLY', 'category': 'Tools',
            'last_green_run': '2026-12-02', 'notes': 'Three-way bridging unsupported.'}
    generate_listing_copy(tmp_path, [base], {})
    text = (tmp_path / 'docs/SALES/LISTING_COPY.md').read_text(encoding="utf-8")
    assert 'Included artifact-backed capabilities: 0 / 1' in text
    assert 'Transfer (PARTIAL)' in text
    assert 'LIVE_FAKE = tested with fake providers' in text
