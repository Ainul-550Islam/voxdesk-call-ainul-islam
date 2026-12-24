import pytest
from sqlalchemy import text
from app.builder.version_service import preview_draft_merge
from tests.builder.merge21_support import OURS, arguments, db as _db_fixture  # noqa: F401


@pytest.mark.asyncio
async def test_preview_merges_flow_and_reports_conflicts_without_writes(merge21_db):
    before = (await merge21_db.execute(text("SELECT config FROM agent_drafts WHERE id=:id"), {"id": OURS.hex})).scalar_one()
    result = await preview_draft_merge(merge21_db, **arguments())
    assert not result["clean"] and result["persisted"] is False
    assert result["merged"]["greeting"] == "hello"
    assert result["merged"]["flow"] == {"nodes": [{"id": "b"}], "mode": "flex"}
    assert [c["path"] for c in result["conflicts"]] == ["greeting"]
    assert len(result["preview_token"]) == 64
    after = (await merge21_db.execute(text("SELECT config FROM agent_drafts WHERE id=:id"), {"id": OURS.hex})).scalar_one()
    assert before == after


@pytest.mark.asyncio
async def test_explicit_resolution_uses_original_preview_token(merge21_db):
    first = await preview_draft_merge(merge21_db, **arguments())
    second = await preview_draft_merge(merge21_db, **arguments(resolutions={"greeting": "theirs"}, expected_preview_token=first["preview_token"]))
    assert second["clean"] and second["merged"]["greeting"] == "theirs"
    assert second["resolutions_applied"] == {"greeting": "theirs"}
    assert second["persisted"] is False and second["preview_token"] == first["preview_token"]
