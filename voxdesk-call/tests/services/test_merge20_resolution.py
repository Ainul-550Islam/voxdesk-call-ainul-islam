from app.services.agent_version_merge_service import apply_resolutions, merge_three_way


def test_strategies_only_select_preview_not_resolution():
    for strategy, value in (("ours", 1), ("theirs", 2), ("manual", 0)):
        r = merge_three_way({"x": 0}, {"x": 1}, {"x": 2}, strategy=strategy)
        assert not r.clean and r.merged == {"x": value} and len(r.conflicts) == 1


def test_partial_and_unknown_resolutions_remain_unresolved():
    r = merge_three_way({"a": 0, "b": 0}, {"a": 1, "b": 1}, {"a": 2, "b": 2}, strategy="manual")
    applied = apply_resolutions(r, {"a": "theirs", "unknown": "ours", "b": "bad"})
    assert applied.merged == {"a": 2, "b": 0}
    assert [c.path for c in applied.conflicts] == ["b"]
    assert not applied.clean and len(r.conflicts) == 2


def test_unrelated_automatic_changes_survive_resolution():
    r = merge_three_way({"x": 0, "y": 0}, {"x": 1, "y": 5}, {"x": 2, "y": 0}, strategy="manual")
    assert apply_resolutions(r, {"x": "theirs"}).merged == {"x": 2, "y": 5}
