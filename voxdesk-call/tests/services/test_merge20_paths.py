from app.services.agent_version_merge_service import apply_resolutions, merge_three_way


def test_dotted_and_nested_keys_do_not_collide():
    base = {"a.b": 1, "a": {"b": 1}}
    ours = {"a.b": 2, "a": {"b": 1}}
    theirs = {"a.b": 3, "a": {"b": 2}}
    r = merge_three_way(base, ours, theirs, strategy="manual")
    assert [c.path for c in r.conflicts] == ["a%2Eb"]
    assert apply_resolutions(r, {"a%2Eb": "theirs"}).merged == {"a.b": 3, "a": {"b": 2}}


def test_percent_empty_and_literal_escape_paths_are_distinct():
    base = {"": 0, "%EMPTY": 0, "%2E": 0, ".": 0}
    r = merge_three_way(base, dict.fromkeys(base, 1), dict.fromkeys(base, 2), strategy="manual")
    assert {c.path for c in r.conflicts} == {"%EMPTY", "%25EMPTY", "%252E", "%2E"}
    choices = {c.path: "theirs" for c in r.conflicts}
    assert apply_resolutions(r, choices).merged == dict.fromkeys(base, 2)


def test_nested_empty_key_can_be_resolved():
    r = merge_three_way({"a": {"": 0}}, {"a": {"": 1}}, {"a": {"": 2}}, strategy="manual")
    assert r.conflicts[0].path == "a.%EMPTY"
    assert apply_resolutions(r, {"a.%EMPTY": "ours"}).merged == {"a": {"": 1}}
