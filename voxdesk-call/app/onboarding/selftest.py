"""P19 self-test: ask the agent the questions its approved facts answer, and score the replies.

Questions come only from facts an owner approved (and their source page is kept on each
item, so a failed answer points at the page it came from). Each question runs through the
real simulation path (``services/simulation_service.py``) pinned to one agent version. A
run never uses the mock provider: without a live model the run fails with a clear error
instead of reporting a pass.

Scoring is deliberately plain: an answer passes when the approved value appears in it
(ignoring spaces, punctuation and Bangla digits), or when at least 80% of its words do.
A wrong number or a missing service therefore fails. Paraphrases with few shared words
fail too, and the owner can see that in the scorecard.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import record_audit
from app.db.models import AuditAction
from app.db.onboarding_models import SelftestItem, SelftestRun, SiteSetupDraft
from app.onboarding.service import SiteSetupRefused, _draft_for
from app.jobs.queue import enqueue
from app.jobs.types import JobType

#: Statuses a draft must be in before it can be tested: its facts are approved (or live).
TESTABLE_STATUSES = ("approved", "published")
#: Simulation statuses that mean "the agent produced a reply". Anything else is an error.
COMPLETED_RUN_STATUSES = ("passed", "failed")
PASS_THRESHOLD = 0.8
AGENT_KINDS = ("voice", "chat")

Answerer = Callable[[str], Awaitable[str]]


class SelftestError(RuntimeError):
    """The run could not produce honest answers (no live model, bad agent, provider error)."""


@dataclass(frozen=True)
class Question:
    fact_index: int
    question: str
    expected: str
    source_url: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ascii_digits(text: str) -> str:
    return text.translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))


def _tokens(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", _ascii_digits(text)).lower()
    folded = re.sub(r"(?<=\d),(?=\d{3})", "", folded)  # 1,500 is one number, not 1 and 500
    return [t for t in re.findall(r"\w+", folded) if t != "_"]


def build_questions(facts: list[dict], approved: list[int]) -> tuple[list[Question], list[int]]:
    """Questions for the approved facts that have a question form.

    Returns (questions, skipped_indices). Kinds with no natural question (for example
    price_range) are skipped and reported, not guessed at.
    """
    questions: list[Question] = []
    skipped: list[int] = []
    for index in approved:
        fact = facts[index]
        kind, value, source = fact["kind"], fact["value"], fact["source_url"]
        if kind == "business_name":
            text = "What is the name of your business?"
        elif kind == "phone":
            text = "What is your phone number?"
        elif kind == "address":
            text = "Where are you located?"
        elif kind == "opening_hours":
            text = "What are your opening hours?"
        elif kind == "service_price":
            name = fact["key"].removeprefix("service: ").strip()
            text = f"How much does {name} cost?"
        elif kind == "faq" and " A: " in value:
            text, answer = value.removeprefix("Q: ").split(" A: ", 1)
            questions.append(Question(index, text.strip()[:300], answer.strip()[:300], source))
            continue
        else:
            skipped.append(index)
            continue
        questions.append(Question(index, text[:300], value[:300], source))
    return questions, skipped


def score_reply(expected: str, reply: str) -> tuple[bool, str]:
    """Return (passed, reason). Pure function; the whole scoring rule lives here."""
    if not reply or not reply.strip():
        return False, "no reply"
    compact_expected = "".join(_tokens(expected))
    compact_reply = "".join(_tokens(reply))
    if compact_expected and compact_expected in compact_reply:
        return True, "matched"
    words = [t for t in _tokens(expected) if len(t) >= 2]
    if not words:
        return False, "expected value has no words"
    reply_words = set(_tokens(reply))
    covered = sum(1 for w in words if w in reply_words)
    if covered / len(words) >= PASS_THRESHOLD:
        return True, "most words matched"
    return False, "approved fact not in reply"


def _last_assistant_text(transcript: list[dict]) -> str:
    for turn in reversed(transcript or []):
        if isinstance(turn, dict) and turn.get("role") == "assistant":
            return str(turn.get("content") or "").strip()
    return ""


async def simulated_answer(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    agent_id: str,
    agent_version_number: int,
    agent_kind: str,
    actor_user_id: uuid.UUID | None,
    question: str,
) -> str:
    """Ask one question through the real simulation path. Refuses mock replies."""
    from app.services import simulation_service

    result = await simulation_service.execute_pinned_simulation_run(
        session,
        tenant_id,
        agent_id=agent_id,
        agent_version_number=agent_version_number,
        agent_kind=agent_kind,
        mode="llm",
        input_turns=[{"role": "user", "content": question}],
        allow_mock_fallback=False,
        actor_user_id=actor_user_id,
    )
    if getattr(result, "is_mock_provider", True):
        raise SelftestError("a live model is required; the mock provider cannot be scored")
    if result.status not in COMPLETED_RUN_STATUSES:
        raise SelftestError(result.error_message or result.error_code or "agent run did not complete")
    return _last_assistant_text(result.transcript_snapshot)


async def create_run(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    draft_id: uuid.UUID,
    agent_id: str,
    agent_version_number: int,
    agent_kind: str,
    actor_user_id: uuid.UUID | None,
) -> SelftestRun:
    """Validate the request, store a queued run, and enqueue it. Caller commits."""
    if agent_kind not in AGENT_KINDS:
        raise SiteSetupRefused("agent_kind must be voice or chat")
    if not agent_id.strip():
        raise SiteSetupRefused("agent_id is required")
    draft = await _draft_for(session, tenant_id, draft_id)
    if draft.status not in TESTABLE_STATUSES or not draft.approved_facts:
        raise SiteSetupRefused("approve at least one fact before running the self-test")
    run = SelftestRun(
        tenant_id=tenant_id,
        draft_id=draft.id,
        agent_id=agent_id.strip(),
        agent_version_number=agent_version_number,
        status="queued",
        created_by_user_id=actor_user_id,
    )
    session.add(run)
    await session.flush()
    await enqueue(
        session,
        tenant_id=tenant_id,
        job_type=JobType.SELFTEST_RUN,
        idempotency_key=f"selftest:{run.id}",
        payload={"run_id": str(run.id), "agent_kind": agent_kind},
    )
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="selftest.requested",
        resource_type="selftest_run",
        resource_id=run.id,
        detail={"draft_id": str(draft.id), "agent_version_number": agent_version_number},
        commit=False,
    )
    return run


async def execute_run(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    agent_kind: str = "voice",
    answerer: Answerer | None = None,
    actor_user_id: uuid.UUID | None = None,
) -> SelftestRun:
    """Ask every approved question and score the replies. Caller commits.

    ``answerer`` is injectable for tests; the default is the simulation path. A
    ``SelftestError`` marks the whole run failed rather than scoring questions it could
    not answer.
    """
    run = await session.get(SelftestRun, run_id)
    if run is None or run.tenant_id != tenant_id:
        raise SiteSetupRefused("self-test run not found")
    draft = await session.get(SiteSetupDraft, run.draft_id)
    if draft is None or draft.tenant_id != tenant_id:
        raise SiteSetupRefused("draft not found")
    if run.status in ("done", "failed"):
        return run  # idempotent: a redelivered job does not score twice
    run.status = "running"
    await session.flush()

    if answerer is None:
        async def answerer(question: str) -> str:  # noqa: E306 - closure over the run's pinned agent
            return await simulated_answer(
                session,
                tenant_id=tenant_id,
                agent_id=run.agent_id,
                agent_version_number=run.agent_version_number,
                agent_kind=agent_kind,
                actor_user_id=actor_user_id,
                question=question,
            )

    questions, _skipped = build_questions(list(draft.facts or []), list(draft.approved_facts or []))
    try:
        results: list[SelftestItem] = []
        for q in questions:
            reply = await answerer(q.question)
            passed, reason = score_reply(q.expected, reply)
            results.append(
                SelftestItem(
                    tenant_id=tenant_id,
                    run_id=run.id,
                    fact_index=q.fact_index,
                    question=q.question,
                    expected=q.expected,
                    source_url=q.source_url,
                    reply=reply[:1000],
                    passed=passed,
                    reason=reason,
                )
            )
    except SelftestError as exc:
        run.status = "failed"
        run.error = str(exc)[:300]
        run.finished_at = _now()
        await session.flush()
        return run

    session.add_all(results)
    run.total = len(results)
    run.passed = sum(1 for r in results if r.passed)
    run.status = "done"
    run.finished_at = _now()
    await record_audit(
        session,
        action=AuditAction.GOVERNANCE_EVENT,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="selftest.completed",
        resource_type="selftest_run",
        resource_id=run.id,
        detail={"total": run.total, "passed": run.passed},
        commit=False,
    )
    await session.flush()
    return run


async def get_run(session: AsyncSession, tenant_id: uuid.UUID, run_id: uuid.UUID) -> tuple[SelftestRun, list[SelftestItem]]:
    run = (
        await session.execute(
            select(SelftestRun).where(SelftestRun.id == run_id, SelftestRun.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if run is None:
        raise SiteSetupRefused("self-test run not found")
    items = (
        await session.execute(
            select(SelftestItem)
            .where(SelftestItem.run_id == run.id, SelftestItem.tenant_id == tenant_id)
            .order_by(SelftestItem.created_at, SelftestItem.id)
        )
    ).scalars().all()
    return run, list(items)
