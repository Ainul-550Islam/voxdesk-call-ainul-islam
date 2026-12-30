"""P21 durable job: send one call's summary to the tenant's verified owner destinations.

Enqueued once per finished call with ``max_attempts=1``: a retry could send the same
summary twice, so a failed send is recorded in the job result instead of retried.
Registered at import time (see app/jobs/registry.py).
"""

from __future__ import annotations

import uuid
from typing import Any

from app.db.rls import set_tenant_context
from app.db.session import get_sessionmaker
from app.digest import summaries
from app.jobs.models import PermanentJobError
from app.jobs.types import JobType, register_handler_function


async def handle_call_digest(job: Any) -> dict[str, Any]:
    tenant_id = getattr(job, "tenant_id", None)
    if not tenant_id:
        raise PermanentJobError("invalid_job", "job has no tenant_id")
    payload = getattr(job, "payload", None)
    if not isinstance(payload, dict):
        raise PermanentJobError("invalid_payload", "job payload must be an object")
    try:
        call_id = uuid.UUID(str(payload.get("call_id")))
    except (TypeError, ValueError) as exc:
        raise PermanentJobError("invalid_payload", "call_id must be a UUID") from exc
    maker = get_sessionmaker()
    async with maker() as session:
        await set_tenant_context(session, tenant_id)
        result = await summaries.send_call_digest(session, tenant_id=tenant_id, call_id=call_id)
        await session.commit()
    return {"call_id": str(call_id), **result}


register_handler_function(JobType.CALL_DIGEST, handle_call_digest)
