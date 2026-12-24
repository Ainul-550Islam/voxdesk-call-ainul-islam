from datetime import date
from scripts.generate_feature_matrix import render


NODE = 'tests/example.py::test_action'


def feature(tier='LIVE_FAKE'):
    return {'id': 1, 'name': 'Example', 'status': 'LIVE', 'evidence_tests': [NODE], 'evidence_tier': tier}


def test_fake_is_offline_and_never_unqualified_live():
    text = render([feature()], {NODE: True}, '2026-11-20', reference_date=date(2026, 11, 20))
    assert '| LIVE (offline) | LIVE_FAKE |' in text
    assert '| LIVE | LIVE_FAKE |' not in text


def test_provider_declared_but_missing_proof_is_offline():
    text = render([feature('LIVE_PROVIDER')], {NODE: True}, '2026-11-20', reference_date=date(2026, 11, 20))
    assert '| LIVE (offline) | LIVE_FAKE |' in text


def test_unverified_and_future_evidence_do_not_establish_live():
    missing = render([feature()], {}, '2026-11-20', reference_date=date(2026, 11, 20))
    future = render([feature()], {NODE: True}, '2026-11-21', reference_date=date(2026, 11, 20))
    assert '| API_ONLY |' in missing
    assert '| API_ONLY |' in future
    assert 'Stale or future' in future


def test_low_evidence_tier_never_shows_live():
    for tier in ('PLANNED', 'NOT_CONFIGURED', 'API_ONLY'):
        text = render([feature(tier)], {NODE: True}, '2026-11-20', reference_date=date(2026, 11, 20))
        assert f'| {tier} | {tier} |' in text
        assert '| LIVE |' not in text
