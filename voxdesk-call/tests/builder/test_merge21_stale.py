import json
import pytest
from sqlalchemy import text
from app.builder.version_service import DraftMergeInputError, DraftMergeStale, preview_draft_merge
from tests.builder.merge21_support import OURS, OURS_CONFIG, arguments, db as _db_fixture  # noqa: F401


@pytest.mark.asyncio
async def test_changed_draft_rejects_old_resolution(merge21_db):
    first = await preview_draft_merge(merge21_db, **arguments())
    updated = {**OURS_CONFIG, "greeting": "new"}
    await merge21_db.execute(text("UPDATE agent_drafts SET config=:v WHERE id=:id"), {"v": json.dumps(updated), "id": OURS.hex})
    with pytest.raises(DraftMergeStale):
        await preview_draft_merge(merge21_db, **arguments(resolutions={"greeting": "ours"}, expected_preview_token=first["preview_token"]))


@pytest.mark.asyncio
async def test_unknown_resolution_and_missing_token_rejected(merge21_db):
    first = await preview_draft_merge(merge21_db, **arguments())
    with pytest.raises(DraftMergeInputError, match="require"):
        await preview_draft_merge(merge21_db, **arguments(resolutions={"greeting": "ours"}))
    with pytest.raises(DraftMergeInputError, match="current conflict"):
        await preview_draft_merge(merge21_db, **arguments(resolutions={"not-a-conflict": "ours"}, expected_preview_token=first["preview_token"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("token", ["", "not-a-token", "😀" * 64, "f" * 63, "F" * 64])
async def test_invalid_token_is_rejected(merge21_db, token):
    with pytest.raises(DraftMergeInputError, match="token"):
        await preview_draft_merge(merge21_db, **arguments(expected_preview_token=token))
