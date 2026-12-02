from uuid import UUID
from app.builder.version_service import _preview_token
from tests.builder.merge21_support import AGENT, OURS, TENANT, THEIRS


def token(**updates):
    args = dict(tenant_id=TENANT, agent_id=AGENT, base_version=1, ours_id=OURS, theirs_id=THEIRS,
                base={"a": 1, "b": 2}, ours={"flow": {"nodes": [1]}}, theirs={})
    args.update(updates)
    return _preview_token(**args)


def test_token_is_canonical_and_bound_to_identity_order_and_content():
    baseline = token()
    assert baseline == token(base={"b": 2, "a": 1})
    assert baseline != token(ours={"flow": {"nodes": [2]}})
    assert baseline != token(ours_id=THEIRS, theirs_id=OURS)
    assert baseline != token(tenant_id=UUID(int=123))
    assert baseline != token(base_version=2)
