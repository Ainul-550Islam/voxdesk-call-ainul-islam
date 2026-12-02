import copy
import itertools
from app.services.agent_version_merge_service import merge_three_way


def test_inputs_and_serialized_results_do_not_alias():
    b = {"a": {"x": 0}}
    o = {"a": {"x": [1]}}
    t = {"a": {"x": [2]}}
    original = copy.deepcopy((b, o, t))
    r = merge_three_way(b, o, t, strategy="manual")
    wire = r.as_dict()
    wire["conflicts"][0]["ours"].append(99)
    wire["merged"]["a"]["x"] = 999
    assert (b, o, t) == original
    assert r.conflicts[0].ours == [1] and r.merged == b


def test_identical_sides_and_identity_for_small_json_documents():
    docs = [{}, {"a": None}, {"a": 0}, {"a": {"x": 1}}, {"a": [1, 2]}, {"a.b": 7}]
    for base, changed in itertools.product(docs, repeat=2):
        same = merge_three_way(base, changed, changed, strategy="manual")
        one = merge_three_way(base, changed, base, strategy="manual")
        assert same.clean and same.merged == changed
        assert one.clean and one.merged == changed


def test_conflict_order_is_deterministic():
    r = merge_three_way({"z": 0, "a": 0}, {"z": 1, "a": 1}, {"a": 2, "z": 2}, strategy="manual")
    assert [c.path for c in r.conflicts] == ["a", "z"]
