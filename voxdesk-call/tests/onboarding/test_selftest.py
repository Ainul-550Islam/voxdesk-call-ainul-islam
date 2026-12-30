"""P19: self-test of a draft's approved facts. A wrong answer is scored wrong.

Pure tests cover question building and the scoring rule. DB tests cover the run lifecycle,
the honest-failure path (no live model), the job, the API and tenant isolation. The agent
is never a real model here: the simulation call is replaced with a stub.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db.onboarding_models import SelftestItem
from app.onboarding import selftest, service
from app.onboarding.site_setup import SiteSetupError

SITE = "https://bright.example"
HOME = """<html><head>
<script type="application/ld+json">{"@type":"Dentist","name":"Bright Smile Dental",
"telephone":"+8801712345678"}</script>
</head><body>
<p>Call us: +880 1712-345678</p>
<p>Open Sat-Thu 9am - 6pm</p>
</body></html>"""
SERVICES = """<html><body><ul><li>Teeth cleaning - ৳1,500</li></ul></body></html>"""


def _pages(pages):
    async def fetch(url: str):
        if url not in pages:
            raise SiteSetupError("site returned HTTP 404")
        return url, pages[url]

    return fetch


async def _approved_draft(db, tenant, monkeypatch, *, pick_kinds=("business_name", "phone")):
    """A draft read from the fake site, with the chosen kinds approved (status 'approved')."""
    draft = await service.create_draft(db, tenant_id=tenant.id, url=SITE + "/", actor_user_id=None)
    await db.commit()
    monkeypatch.setattr(service, "fetch_page", _pages({SITE + "/": HOME, SITE + "/services": SERVICES}))
    await service.read_draft(db, tenant_id=tenant.id, draft_id=draft.id)
    await db.commit()
    # The same phone can appear as JSON-LD and as visible text. One fact per kind keeps the
    # question count predictable; the owner approves which fact to test.
    picks = []
    for kind in pick_kinds:
        picks.append(next(i for i, f in enumerate(draft.facts) if f["kind"] == kind))
    await service.approve(db, tenant_id=tenant.id, draft_id=draft.id, fact_indices=picks, actor_user_id=None)
    await db.commit()
    return draft


# ------------------------------------------------------------ pure logic ---

def test_questions_come_only_from_approved_facts_and_name_their_source():
    facts = [
        {"kind": "phone", "key": "phone", "value": "+880 1712-345678", "source_url": SITE + "/", "quote": "x"},
        {"kind": "business_name", "key": "business_name", "value": "Bright Smile Dental",
         "source_url": SITE + "/", "quote": "x"},
        {"kind": "price_range", "key": "price_range", "value": "$$", "source_url": SITE + "/", "quote": "x"},
    ]
    questions, skipped = selftest.build_questions(facts, approved=[0, 2])
    assert [q.fact_index for q in questions] == [0]
    assert questions[0].question == "What is your phone number?"
    assert questions[0].source_url == SITE + "/"
    assert skipped == [2]  # no natural question for a price range, so it is reported, not guessed


def test_faq_question_and_answer_are_split_from_the_fact_value():
    facts = [{"kind": "faq", "key": "faq_1", "value": "Q: Do you open on Friday? A: No, Friday is closed.",
              "source_url": SITE + "/faq", "quote": "No, Friday is closed."}]
    (q,), _ = selftest.build_questions(facts, approved=[0])
    assert q.question == "Do you open on Friday?"
    assert q.expected == "No, Friday is closed."


@pytest.mark.parametrize(
    ("expected", "reply", "passed"),
    [
        ("+880 1712-345678", "Sure, call +880 1712-345678 any time.", True),   # formatting ignored
        ("+880 1712-345678", "Call +1 999 999 9999.", False),                  # wrong number fails
        ("Teeth cleaning - ৳1,500", "Teeth cleaning costs 1500 taka.", True),  # Bangla digits / punctuation ignored
        ("Teeth cleaning - ৳1,500", "Tooth filling costs 2000 taka.", False),  # wrong service fails
        ("Bright Smile Dental", "We are Bright Smile Dental.", True),
        ("Bright Smile Dental", "We are a clinic in Dhaka.", False),
        ("Open Sat-Thu 9am - 6pm", "", False),
    ],
)
def test_scoring_rule(expected, reply, passed):
    ok, reason = selftest.score_reply(expected, reply)
    assert ok is passed, reason
    assert reason


# -------------------------------------------------------------- DB flow ---

@pytest.mark.asyncio
async def test_a_wrong_answer_is_scored_wrong_and_points_at_its_source(db, tenant_a, monkeypatch):
    draft = await _approved_draft(db, tenant_a, monkeypatch, pick_kinds=("phone",))
    run = await selftest.create_run(
        db, tenant_id=tenant_a.id, draft_id=draft.id, agent_id="agent-1", agent_version_number=1,
        agent_kind="voice", actor_user_id=None,
    )
    await db.commit()

    async def wrong_answer(question: str) -> str:
        return "You can reach us on +1 999 999 9999."

    await selftest.execute_run(db, tenant_id=tenant_a.id, run_id=run.id, answerer=wrong_answer)
    await db.commit()
    _, items = await selftest.get_run(db, tenant_a.id, run.id)
    assert run.status == "done"
    assert run.total == 1 and run.passed == 0
    assert items[0].passed is False
    assert items[0].reason == "approved fact not in reply"
    assert items[0].source_url == SITE + "/"


@pytest.mark.asyncio
async def test_a_correct_answer_passes(db, tenant_a, monkeypatch):
    draft = await _approved_draft(db, tenant_a, monkeypatch)
    run = await selftest.create_run(
        db, tenant_id=tenant_a.id, draft_id=draft.id, agent_id="agent-1", agent_version_number=2,
        agent_kind="voice", actor_user_id=None,
    )
    await db.commit()

    async def right_answer(question: str) -> str:
        if "phone" in question:
            return "Call +880 1712-345678."
        return "We are Bright Smile Dental."

    await selftest.execute_run(db, tenant_id=tenant_a.id, run_id=run.id, answerer=right_answer)
    await db.commit()
    assert run.total == 2 and run.passed == 2


@pytest.mark.asyncio
async def test_a_draft_with_nothing_approved_cannot_be_tested(db, tenant_a, monkeypatch):
    draft = await service.create_draft(db, tenant_id=tenant_a.id, url=SITE + "/", actor_user_id=None)
    await db.commit()
    with pytest.raises(service.SiteSetupRefused, match="approve at least one fact"):
        await selftest.create_run(
            db, tenant_id=tenant_a.id, draft_id=draft.id, agent_id="agent-1",
            agent_version_number=1, agent_kind="voice", actor_user_id=None,
        )


@pytest.mark.asyncio
async def test_without_a_live_model_the_run_fails_instead_of_passing(db, tenant_a, monkeypatch):
    from app.services import simulation_service

    draft = await _approved_draft(db, tenant_a, monkeypatch, pick_kinds=("phone",))
    run = await selftest.create_run(
        db, tenant_id=tenant_a.id, draft_id=draft.id, agent_id="agent-1", agent_version_number=1,
        agent_kind="voice", actor_user_id=None,
    )
    await db.commit()

    async def mock_run(*args, **kwargs):
        return SimpleNamespace(
            is_mock_provider=True, status="passed", error_code=None, error_message=None,
            transcript_snapshot=[{"role": "assistant", "content": "Call +880 1712-345678."}],
        )

    monkeypatch.setattr(simulation_service, "execute_pinned_simulation_run", mock_run)
    await selftest.execute_run(db, tenant_id=tenant_a.id, run_id=run.id)
    await db.commit()
    assert run.status == "failed"
    assert "live model" in run.error
    assert run.passed == 0  # a mock reply is never scored as a pass


@pytest.mark.asyncio
async def test_default_path_goes_through_simulation_with_mock_fallback_off(db, tenant_a, monkeypatch):
    from app.services import simulation_service

    draft = await _approved_draft(db, tenant_a, monkeypatch, pick_kinds=("phone",))
    run = await selftest.create_run(
        db, tenant_id=tenant_a.id, draft_id=draft.id, agent_id="agent-9", agent_version_number=4,
        agent_kind="chat", actor_user_id=None,
    )
    await db.commit()
    calls = []

    async def fake_sim(session, tenant_id, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            is_mock_provider=False, status="passed", error_code=None, error_message=None,
            transcript_snapshot=[
                {"role": "user", "content": kwargs["input_turns"][0]["content"]},
                {"role": "assistant", "content": "Our number is +880 1712-345678."},
            ],
        )

    monkeypatch.setattr(simulation_service, "execute_pinned_simulation_run", fake_sim)
    await selftest.execute_run(db, tenant_id=tenant_a.id, run_id=run.id, agent_kind="chat")
    await db.commit()
    assert run.status == "done" and run.passed == 1
    assert calls[0]["agent_id"] == "agent-9"
    assert calls[0]["agent_version_number"] == 4
    assert calls[0]["allow_mock_fallback"] is False
    assert calls[0]["agent_kind"] == "chat"


@pytest.mark.asyncio
async def test_running_twice_does_not_score_twice(db, tenant_a, monkeypatch):
    draft = await _approved_draft(db, tenant_a, monkeypatch, pick_kinds=("phone",))
    run = await selftest.create_run(
        db, tenant_id=tenant_a.id, draft_id=draft.id, agent_id="a", agent_version_number=1,
        agent_kind="voice", actor_user_id=None,
    )
    await db.commit()

    async def answer(question: str) -> str:
        return "+880 1712-345678"

    await selftest.execute_run(db, tenant_id=tenant_a.id, run_id=run.id, answerer=answer)
    await selftest.execute_run(db, tenant_id=tenant_a.id, run_id=run.id, answerer=answer)
    await db.commit()
    rows = (await db.execute(select(SelftestItem).where(SelftestItem.run_id == run.id))).scalars().all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_another_tenant_cannot_run_or_read_a_selftest(db, tenant_a, tenant_b, monkeypatch):
    draft = await _approved_draft(db, tenant_a, monkeypatch, pick_kinds=("phone",))
    run = await selftest.create_run(
        db, tenant_id=tenant_a.id, draft_id=draft.id, agent_id="a", agent_version_number=1,
        agent_kind="voice", actor_user_id=None,
    )
    await db.commit()
    with pytest.raises(service.SiteSetupRefused, match="not found"):
        await selftest.execute_run(db, tenant_id=tenant_b.id, run_id=run.id, answerer=None)
    with pytest.raises(service.SiteSetupRefused, match="not found"):
        await selftest.get_run(db, tenant_b.id, run.id)


@pytest.mark.asyncio
async def test_selftest_job_runs_the_queued_run(db, sessionmaker_, tenant_a, monkeypatch):
    from app.onboarding import jobs as onboarding_jobs
    from app.services import simulation_service

    draft = await _approved_draft(db, tenant_a, monkeypatch, pick_kinds=("phone",))
    run = await selftest.create_run(
        db, tenant_id=tenant_a.id, draft_id=draft.id, agent_id="agent-1", agent_version_number=1,
        agent_kind="voice", actor_user_id=None,
    )
    await db.commit()

    async def fake_sim(session, tenant_id, **kwargs):
        return SimpleNamespace(
            is_mock_provider=False, status="passed", error_code=None, error_message=None,
            transcript_snapshot=[{"role": "assistant", "content": "+880 1712-345678"}],
        )

    monkeypatch.setattr(onboarding_jobs, "get_sessionmaker", lambda: sessionmaker_)
    monkeypatch.setattr(simulation_service, "execute_pinned_simulation_run", fake_sim)
    job = SimpleNamespace(tenant_id=tenant_a.id, payload={"run_id": str(run.id), "agent_kind": "voice"})
    result = await onboarding_jobs.handle_selftest_run(job)
    assert result == {"run_id": str(run.id), "status": "done", "total": 1, "passed": 1}


# ------------------------------------------------------------------ API ---

@pytest.mark.asyncio
async def test_api_start_and_read_a_selftest(client, db, owner_a, tenant_a, monkeypatch):
    from tests.conftest import auth_headers

    headers = await auth_headers(client, owner_a)
    draft = await _approved_draft(db, tenant_a, monkeypatch, pick_kinds=("phone",))
    started = await client.post(
        f"/api/site-setup/drafts/{draft.id}/selftest",
        json={"agent_id": "agent-1", "agent_version_number": 1},
        headers=headers,
    )
    assert started.status_code == 202, started.text
    run_id = started.json()["id"]
    assert started.json()["status"] == "queued"

    got = await client.get(f"/api/site-setup/selftests/{run_id}", headers=headers)
    assert got.status_code == 200
    assert got.json()["agent_version_number"] == 1


@pytest.mark.asyncio
async def test_api_refuses_bad_input_anonymous_and_cross_tenant(client, db, owner_a, owner_b, tenant_a, monkeypatch):
    from tests.conftest import auth_headers

    headers_a = await auth_headers(client, owner_a)
    headers_b = await auth_headers(client, owner_b)
    draft = await _approved_draft(db, tenant_a, monkeypatch, pick_kinds=("phone",))
    url = f"/api/site-setup/drafts/{draft.id}/selftest"

    assert (await client.post(url, json={"agent_id": "a", "agent_version_number": 1})).status_code in (401, 403)
    bad = await client.post(url, json={"agent_id": "a", "agent_version_number": 0}, headers=headers_a)
    assert bad.status_code == 422
    bad_kind = await client.post(url, json={"agent_id": "a", "agent_version_number": 1, "agent_kind": "sms"},
                                 headers=headers_a)
    assert bad_kind.status_code == 422

    started = await client.post(url, json={"agent_id": "a", "agent_version_number": 1}, headers=headers_a)
    run_id = started.json()["id"]
    assert (await client.get(f"/api/site-setup/selftests/{run_id}", headers=headers_b)).status_code == 404
    other = await client.post(url, json={"agent_id": "a", "agent_version_number": 1}, headers=headers_b)
    assert other.status_code == 422  # draft belongs to tenant A
