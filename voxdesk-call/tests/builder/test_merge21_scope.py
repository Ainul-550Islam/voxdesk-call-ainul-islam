import pytest
from sqlalchemy import text
from app.builder.version_service import DraftMergeNotFound, preview_draft_merge
from tests.builder.merge21_support import (AGENT, ENV, FOREIGN, OTHER_ENV, OTHER_TENANT, OURS, TENANT, arguments, db as _db_fixture)  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [
    {"tenant_id": OTHER_TENANT}, {"bound_environment_id": OTHER_ENV},
    {"ours_draft_id": FOREIGN}, {"base_version": 99},
])
async def test_scope_mismatch_is_not_found(merge21_db, override):
    with pytest.raises(DraftMergeNotFound, match="not found"):
        await preview_draft_merge(merge21_db, **arguments(**override))


@pytest.mark.asyncio
async def test_inconsistent_draft_tenant_is_not_visible(merge21_db):
    await merge21_db.execute(text("UPDATE agent_drafts SET tenant_id=:tenant WHERE id=:id"),
                     {"tenant": OTHER_TENANT.hex, "id": OURS.hex})
    with pytest.raises(DraftMergeNotFound):
        await preview_draft_merge(merge21_db, **arguments())


@pytest.mark.asyncio
async def test_archived_and_deleted_agent_not_visible(merge21_db):
    for field in ("archived_at", "deleted_at"):
        await merge21_db.execute(text(f"UPDATE agents SET {field}='2026-01-01' WHERE id=:id"), {"id": AGENT.hex})
        with pytest.raises(DraftMergeNotFound):
            await preview_draft_merge(merge21_db, **arguments())
        await merge21_db.execute(text(f"UPDATE agents SET {field}=NULL WHERE id=:id"), {"id": AGENT.hex})


@pytest.mark.asyncio
async def test_unbound_environment_context_is_tenant_scoped(merge21_db):
    result = await preview_draft_merge(merge21_db, **arguments(bound_environment_id=None))
    assert result["agent_id"] == str(AGENT)


@pytest.mark.asyncio
async def test_inconsistent_version_tenant_is_not_visible(merge21_db):
    await merge21_db.execute(text("UPDATE agent_versions SET tenant_id=:tenant WHERE agent_id=:id"),
                             {"tenant": OTHER_TENANT.hex, "id": AGENT.hex})
    with pytest.raises(DraftMergeNotFound):
        await preview_draft_merge(merge21_db, **arguments())


@pytest.mark.asyncio
async def test_draft_from_other_agent_same_tenant_is_not_visible(merge21_db):
    await merge21_db.execute(text("UPDATE agent_drafts SET tenant_id=:tenant WHERE id=:id"),
                             {"tenant": TENANT.hex, "id": FOREIGN.hex})
    with pytest.raises(DraftMergeNotFound):
        await preview_draft_merge(merge21_db, **arguments(theirs_draft_id=FOREIGN))
