import pytest
from app.services.agent_version_merge_service import MergeError, merge_three_way


def test_booleans_and_numbers_are_distinct():
    r = merge_three_way({"x": 0}, {"x": True}, {"x": 1}, strategy="manual")
    assert not r.clean and r.merged == {"x": 0}


def test_arrays_are_atomic():
    r = merge_three_way({"a": [1, 2]}, {"a": [3, 2]}, {"a": [1, 4]}, strategy="manual")
    assert not r.clean and r.conflicts[0].path == "a" and r.merged == {"a": [1, 2]}


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {"x": object()}, {1: "bad"}, (1, 2)])
def test_invalid_json_is_rejected(value):
    with pytest.raises(MergeError):
        merge_three_way({}, {"v": value}, {})


def test_non_object_document_is_rejected():
    with pytest.raises(MergeError):
        merge_three_way({}, [], {})
