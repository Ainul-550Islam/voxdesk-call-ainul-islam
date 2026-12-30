"""P18 website instant setup API.

Reads need KNOWLEDGE_READ; every write (create, approve, publish) needs KNOWLEDGE_WRITE
and is recorded in the audit ledger by the service layer. Nothing is published until
an owner approves selected facts and then publishes them. P19 adds the self-test: run the
approved facts as questions against a chosen agent version and score the replies. Starting
a run needs KNOWLEDGE_WRITE; reading one needs KNOWLEDGE_READ.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import TenantContext, require_permission
from app.auth.permissions import Permission
from app.db.onboarding_models import SelftestItem, SelftestRun, SiteSetupDraft
from app.db.session import get_session
from app.onboarding import selftest, service
from app.onboarding.site_setup import SiteSetupError

router = APIRouter(prefix="/api/site-setup", tags=["site-setup"])


class DraftIn(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


class ApproveIn(BaseModel):
    fact_indices: list[int] = Field(min_length=1, max_length=200)


class FactOut(BaseModel):
    index: int
    kind: str
    key: str
    value: str
    source_url: str
    quote: str


class DraftOut(BaseModel):
    id: uuid.UUID
    source_url: str
    status: str
    error: str
    pages_visited: list[str]
    facts: list[FactOut]
    approved_facts: list[int]
    created_at: datetime
    published_at: datetime | None


class PublishOut(DraftOut):
    published_keys: list[str]


def _out(draft: SiteSetupDraft) -> DraftOut:
    return DraftOut(
        id=draft.id,
        source_url=draft.source_url,
        status=draft.status,
        error=draft.error or "",
        pages_visited=list(draft.pages_visited or []),
        facts=[
            FactOut(index=i, **{k: fact[k] for k in ("kind", "key", "value", "source_url", "quote")})
            for i, fact in enumerate(draft.facts or [])
        ],
        approved_facts=list(draft.approved_facts or []),
        created_at=draft.created_at,
        published_at=draft.published_at,
    )


def _refuse(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.post("/drafts", response_model=DraftOut, status_code=status.HTTP_202_ACCEPTED)
async def start_site_setup(
    payload: DraftIn,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> DraftOut:
    try:
        draft = await service.create_draft(
            session, tenant_id=ctx.tenant.id, url=payload.url, actor_user_id=ctx.user.id
        )
    except SiteSetupError as exc:
        raise _refuse(exc) from None
    await session.commit()
    return _out(draft)


@router.get("/drafts", response_model=list[DraftOut])
async def list_site_setup(
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_READ)),
    session: AsyncSession = Depends(get_session),
) -> list[DraftOut]:
    return [_out(d) for d in await service.list_drafts(session, ctx.tenant.id)]


@router.get("/drafts/{draft_id}", response_model=DraftOut)
async def get_site_setup(
    draft_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_READ)),
    session: AsyncSession = Depends(get_session),
) -> DraftOut:
    try:
        return _out(await service.get_draft(session, ctx.tenant.id, draft_id))
    except service.SiteSetupRefused:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="draft not found") from None


@router.post("/drafts/{draft_id}/approve", response_model=DraftOut)
async def approve_site_setup(
    draft_id: uuid.UUID,
    payload: ApproveIn,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> DraftOut:
    try:
        draft = await service.approve(
            session,
            tenant_id=ctx.tenant.id,
            draft_id=draft_id,
            fact_indices=payload.fact_indices,
            actor_user_id=ctx.user.id,
        )
    except service.SiteSetupRefused as exc:
        raise _refuse(exc) from None
    await session.commit()
    return _out(draft)


@router.post("/drafts/{draft_id}/publish", response_model=PublishOut)
async def publish_site_setup(
    draft_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> PublishOut:
    try:
        draft, updates = await service.publish(
            session, tenant_id=ctx.tenant.id, draft_id=draft_id, actor_user_id=ctx.user.id
        )
    except service.SiteSetupRefused as exc:
        raise _refuse(exc) from None
    await session.commit()
    base = _out(draft).model_dump()
    return PublishOut(**base, published_keys=sorted(updates))


# ----------------------------------------------------------- P19 self-test ---

class SelftestIn(BaseModel):
    agent_id: str = Field(min_length=1, max_length=128)
    agent_version_number: int = Field(ge=1)
    agent_kind: str = Field(default="voice", pattern="^(voice|chat)$")


class SelftestItemOut(BaseModel):
    fact_index: int
    question: str
    expected: str
    source_url: str
    reply: str
    passed: bool
    reason: str


class SelftestRunOut(BaseModel):
    id: uuid.UUID
    draft_id: uuid.UUID
    agent_id: str
    agent_version_number: int
    status: str
    total: int
    passed: int
    error: str
    created_at: datetime
    finished_at: datetime | None
    items: list[SelftestItemOut]


def _run_out(run: SelftestRun, items: list[SelftestItem]) -> SelftestRunOut:
    return SelftestRunOut(
        id=run.id,
        draft_id=run.draft_id,
        agent_id=run.agent_id,
        agent_version_number=run.agent_version_number,
        status=run.status,
        total=run.total,
        passed=run.passed,
        error=run.error or "",
        created_at=run.created_at,
        finished_at=run.finished_at,
        items=[
            SelftestItemOut(
                fact_index=i.fact_index,
                question=i.question,
                expected=i.expected,
                source_url=i.source_url,
                reply=i.reply,
                passed=i.passed,
                reason=i.reason,
            )
            for i in items
        ],
    )


@router.post(
    "/drafts/{draft_id}/selftest",
    response_model=SelftestRunOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_selftest(
    draft_id: uuid.UUID,
    payload: SelftestIn,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> SelftestRunOut:
    try:
        run = await selftest.create_run(
            session,
            tenant_id=ctx.tenant.id,
            draft_id=draft_id,
            agent_id=payload.agent_id,
            agent_version_number=payload.agent_version_number,
            agent_kind=payload.agent_kind,
            actor_user_id=ctx.user.id,
        )
    except service.SiteSetupRefused as exc:
        raise _refuse(exc) from None
    await session.commit()
    return _run_out(run, [])


@router.get("/selftests/{run_id}", response_model=SelftestRunOut)
async def get_selftest(
    run_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.KNOWLEDGE_READ)),
    session: AsyncSession = Depends(get_session),
) -> SelftestRunOut:
    try:
        run, items = await selftest.get_run(session, ctx.tenant.id, run_id)
    except service.SiteSetupRefused:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="self-test run not found") from None
    return _run_out(run, items)
