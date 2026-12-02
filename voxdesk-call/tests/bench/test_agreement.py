import pytest
from bench.scoring.judges import binary_agreement


def test_perfect_opposite_and_chance_agreement():
    labels = ['pass', 'pass', 'fail', 'fail']
    assert binary_agreement(labels, labels)['kappa'] == pytest.approx(1.0)
    assert binary_agreement(labels, ['fail', 'fail', 'pass', 'pass'])['kappa'] == pytest.approx(-1.0)
    result = binary_agreement(labels, ['pass', 'fail', 'pass', 'fail'])
    assert result['observed_agreement'] == pytest.approx(0.5)
    assert result['kappa'] == pytest.approx(0.0) and result['n'] == 4


def test_empty_single_and_constant_marginals_have_undefined_kappa():
    assert binary_agreement([], [])['reason'] == 'no_pairs'
    assert binary_agreement(['pass'], ['fail'])['reason'] == 'insufficient_pairs'
    result = binary_agreement(['pass', 'pass'], ['pass', 'pass'])
    assert result['observed_agreement'] == 1 and result['kappa'] is None
    assert result['reason'] == 'constant_marginals'


def test_misaligned_or_bad_labels_fail():
    for a, b in ((['pass'], []), (['pass'], ['maybe']), ('pass', 'pass')):
        with pytest.raises(ValueError):
            binary_agreement(a, b)
