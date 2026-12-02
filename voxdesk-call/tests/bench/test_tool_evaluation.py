from bench.run_bench import evaluate_tool_calls


def test_expected_order_and_typed_required_args():
    expected = [{'name': 'verify', 'required_args': {'ok': True}}, {'name': 'book', 'required_args': {'slot': 1}}]
    good = [{'name': 'verify', 'args': {'ok': True}}, {'name': 'book', 'args': {'slot': 1}}]
    assert evaluate_tool_calls(expected, good)['passed']
    wrong_type = [{'name': 'verify', 'args': {'ok': 1}}, good[1]]
    assert not evaluate_tool_calls(expected, wrong_type)['passed']
    assert not evaluate_tool_calls(expected, list(reversed(good)))['passed']


def test_duplicate_expected_mutation_is_not_silently_allowed():
    expected = [{'name': 'book', 'required_args': {'slot': 'one'}}]
    actual = [{'name': 'book', 'args': {'slot': 'one'}}, {'name': 'book', 'args': {'slot': 'one'}}]
    result = evaluate_tool_calls(expected, actual)
    assert not result['passed'] and result['unauthorized_extra_calls'] == ['book']


def test_known_read_only_extra_call_remains_allowed():
    result = evaluate_tool_calls([], [{'name': 'lookup_order', 'args': {}}])
    assert result['passed']
