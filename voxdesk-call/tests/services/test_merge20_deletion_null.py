from app.services.agent_version_merge_service import apply_resolutions, merge_three_way


def test_null_and_deletion_are_distinct_in_conflict_and_resolution():
    result = merge_three_way({"x": 1}, {}, {"x": None}, strategy="manual")
    c = result.conflicts[0]
    assert c.ours is None and c.theirs is None
    assert c.ours_present is False and c.theirs_present is True
    assert apply_resolutions(result, {"x": "ours"}).merged == {}
    assert apply_resolutions(result, {"x": "theirs"}).merged == {"x": None}
    assert result.merged == {"x": 1}


def test_absent_base_conflict_can_keep_absence():
    r = merge_three_way({}, {"x": 1}, {"x": 2}, strategy="manual")
    assert r.merged == {} and not r.clean and not r.conflicts[0].base_present
    assert apply_resolutions(r, {"x": "ours"}).merged == {"x": 1}


def test_two_deletions_are_clean():
    r = merge_three_way({"x": 1}, {}, {}, strategy="manual")
    assert r.clean and r.merged == {}
