from app.services.agent_version_merge_service import apply_resolutions, merge_three_way


def test_parent_replace_vs_child_edit_conflicts_at_parent():
    base = {"a": {"b": 1, "c": 4}}
    ours = {"a": "replacement"}
    theirs = {"a": {"b": 2, "c": 4}}
    result = merge_three_way(base, ours, theirs, strategy="manual")
    assert not result.clean
    assert result.merged == base
    assert [c.path for c in result.conflicts] == ["a"]
    assert apply_resolutions(result, {"a": "ours"}).merged == ours
    assert apply_resolutions(result, {"a": "theirs"}).merged == theirs


def test_delete_parent_vs_child_edit_is_conflict():
    result = merge_three_way({"a": {"b": 1}}, {}, {"a": {"b": 2}}, strategy="manual")
    assert not result.clean
    assert result.conflicts[0].ours_present is False
    assert apply_resolutions(result, {"a": "ours"}).merged == {}
    assert apply_resolutions(result, {"a": "theirs"}).merged == {"a": {"b": 2}}


def test_two_independent_nested_edits_merge():
    result = merge_three_way({"a": {"b": 1, "c": 1}}, {"a": {"b": 2, "c": 1}},
                             {"a": {"b": 1, "c": 2}}, strategy="manual")
    assert result.clean and result.merged == {"a": {"b": 2, "c": 2}}
