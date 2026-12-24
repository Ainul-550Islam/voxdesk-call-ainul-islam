import pytest
from sqlalchemy import text
from app.builder.version_service import DraftMergeInputError, preview_draft_merge
from tests.builder.merge21_support import OURS, arguments, db as _db_fixture  # noqa: F401


@pytest.mark.asyncio
async def test_non_object_snapshot_is_refused(merge21_db):
    await merge21_db.execute(text("UPDATE agent_drafts SET config='[]' WHERE id=:id"), {"id": OURS.hex})
    with pytest.raises(DraftMergeInputError, match="objects"):
        await preview_draft_merge(merge21_db, **arguments())


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [
    {"base_version": True}, {"base_version": 0}, {"base_version": "1"},
    {"theirs_draft_id": OURS}, {"resolutions": {"a": "base"}},
])
async def test_invalid_input_rejected(merge21_db, override):
    with pytest.raises(DraftMergeInputError):
        await preview_draft_merge(merge21_db, **arguments(**override))
