import math
import pytest
from bench.matrix_plan import build_plan
from tests.bench.matrix_fixtures import plan_for, scenarios


def test_order_independent_plan_hash_and_seed_scenario_binding():
    data = scenarios(3)
    first = plan_for(data, [1, 2], budget=9)
    second = plan_for(list(reversed(data)), [2, 1], budget=9)
    assert first.sha256 == second.sha256
    assert len(first.payload['cases']) == 6
    assert len({c['case_id'] for c in first.payload['cases']}) == 6
    altered = scenarios(3)
    altered[0]['goal'] = 'changed'
    assert plan_for(altered, [1, 2], budget=9).sha256 != first.sha256
    assert plan_for(data, [1, 2], budget=8).sha256 != first.sha256
    assert plan_for(data, [1, 2], budget=9, fingerprint='b' * 64).sha256 != first.sha256


@pytest.mark.parametrize('change', [
    {'budget_units': True}, {'budget_units': 0}, {'units_per_case': 0},
    {'max_turns': 26}, {'noisy_error_rate': math.nan},
    {'noisy_error_rate': math.inf}, {'engine_fingerprint': 'invalid'},
])
def test_rejects_invalid_parameters(change):
    args = {'budget_units': 10, 'units_per_case': 1, 'max_turns': 2,
            'noisy_error_rate': 0.0, 'engine_fingerprint': 'a' * 64}
    with pytest.raises(ValueError):
        build_plan(scenarios(), [1], **(args | change))


def test_duplicate_ids_duplicate_seeds_and_unsafe_names_rejected():
    item = scenarios(1)[0]
    for data, seeds in (([item, item], [1]), ([item], [1, 1]), ([{**item, 'id': '../private'}], [1]), ([item], [True])):
        with pytest.raises(ValueError):
            plan_for(data, seeds)
