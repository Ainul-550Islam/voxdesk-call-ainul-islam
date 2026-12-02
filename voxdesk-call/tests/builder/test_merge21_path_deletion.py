import json
import pytest
from sqlalchemy import text
from app.builder.version_service import preview_draft_merge
from tests.builder.merge21_support import OURS, THEIRS, arguments, db as _db_fixture  # noqa: F401


@pytest.mark.asyncio
async def test_escaped_paths_and_null_vs_delete_through_database(merge21_db):
    await merge21_db.execute(text("UPDATE agent_versions SET config_snapshot=:v"), {"v": json.dumps({"a.b": 1})})
    await merge21_db.execute(text("UPDATE agent_drafts SET config=:v WHERE id=:id"), {"v": "{}", "id": OURS.hex})
    await merge21_db.execute(text("UPDATE agent_drafts SET config=:v WHERE id=:id"), {"v": json.dumps({"a.b": None}), "id": THEIRS.hex})
    r = await preview_draft_merge(merge21_db, **arguments())
    assert r["conflicts"][0]["path"] == "a%2Eb"
    assert not r["conflicts"][0]["ours_present"] and r["conflicts"][0]["theirs_present"]
    after = await preview_draft_merge(merge21_db, **arguments(resolutions={"a%2Eb": "ours"}, expected_preview_token=r["preview_token"]))
    assert after["clean"] and after["merged"] == {}
