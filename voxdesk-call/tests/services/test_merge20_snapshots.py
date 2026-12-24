from app.services.agent_version_merge_service import merge_snapshots


def test_config_and_flow_conflicts_are_identified_separately():
    b = {"config": {"flow": {"x": 0}}, "flow": {"x": 0}}
    o = {"config": {"flow": {"x": 1}}, "flow": {"x": 1}}
    t = {"config": {"flow": {"x": 2}}, "flow": {"x": 2}}
    r = merge_snapshots(base_snapshot=b, ours_snapshot=o, theirs_snapshot=t, strategy="manual")
    assert not r["clean"]
    assert [(c["document"], c["path"]) for c in r["conflicts"]] == [("config", "flow.x"), ("flow", "flow.x")]
    assert r["merged"] == b


def test_flow_arrays_remain_atomic():
    r = merge_snapshots(base_snapshot={"flow": {"nodes": [1]}},
        ours_snapshot={"flow": {"nodes": [2]}}, theirs_snapshot={"flow": {"nodes": [3]}}, strategy="manual")
    assert not r["clean"] and r["conflicts"][0]["path"] == "flow.nodes"
