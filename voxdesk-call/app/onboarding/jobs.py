"""P18 + P19 durable jobs: read a website for a draft, and run a self-test. Registered at import time (see app/jobs/registry.py)."""

from __future__ import annotations

import uuid
from typing import Any

from app.db.rls import set_tenant_context
from app.db.session import get_sessionmaker
from app.jobs.models import PermanentJobError
from app.jobs.types import JobType, register_handler_function
from app.onboarding import selftest, service


def _payload(job: Any) -> dict[str, Any]:
    payload = getattr(job, "payload", None)
    if not isinstance(payload, dict):
        raise PermanentJobError("invalid_payload", "job payload must be an object")
    return payload


async def handle_site_setup(job: Any) -> dict[str, Any]:
    """Read the draft's website. A failed read is recorded on the draft and not retried."""
    tenant_id = getattr(job, "tenant_id", None)
    if not tenant_id:
        raise PermanentJobError("invalid_job", "job has no tenant_id")
    try:
        draft_id = uuid.UUID(str(_payload(job).get("draft_id")))
    except (TypeError, ValueError) as exc:
        raise PermanentJobError("invalid_payload", "draft_id must be a UUID") from exc
    maker = get_sessionmaker()
    async with maker() as session:
        await set_tenant_context(session, tenant_id)
        draft = await service.read_draft(session, tenant_id=tenant_id, draft_id=draft_id)
        status = draft.status
        fact_count = len(draft.facts or [])
        error = draft.error
        await session.commit()
    if status == "failed":
        raise PermanentJobError("site_read_failed", error or "site read failed")
    return {"draft_id": str(draft_id), "status": status, "facts": fact_count}


async def handle_selftest_run(job: Any) -> dict[str, Any]:
    """Run one self-test. A run that cannot be answered honestly is recorded as failed."""
    tenant_id = getattr(job, "tenant_id", None)
    if not tenant_id:
        raise PermanentJobError("invalid_job", "job has no tenant_id")
    payload = _payload(job)
    try:
        run_id = uuid.UUID(str(payload.get("run_id")))
    except (TypeError, ValueError) as exc:
        raise PermanentJobError("invalid_payload", "run_id must be a UUID") from exc
    agent_kind = str(payload.get("agent_kind") or "voice")
    maker = get_sessionmaker()
    async with maker() as session:
        await set_tenant_context(session, tenant_id)
        run = await selftest.execute_run(
            session, tenant_id=tenant_id, run_id=run_id, agent_kind=agent_kind
        )
        status, total, passed, error = run.status, run.total, run.passed, run.error
        await session.commit()
    if status == "failed":
        raise PermanentJobError("selftest_failed", error or "self-test could not run")
    return {"run_id": str(run_id), "status": status, "total": total, "passed": passed}


register_handler_function(JobType.SITE_SETUP, handle_site_setup)
register_handler_function(JobType.SELFTEST_RUN, handle_selftest_run)
