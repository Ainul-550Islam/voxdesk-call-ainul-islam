# File: tests/api/test_alert_keyword_routes.py — F17: keyword rules through the live routes
"""The two live routes that F17 touched, exercised over HTTP.

The pure matcher and the windowed evaluator are covered in
``tests/alerts/test_keyword_rules.py``. What is left to prove is the wiring:

* ``POST /api/calls/{id}/live-score`` reports *heard* words, and it keeps doing so
  when there are too few turns for a score and when one tenant's rule is broken.
* ``POST /api/calls/{id}/auto-actions/evaluate`` used to answer every ``alert``
  decision with ``skipped: no_handler_registered``. It now writes one
  ``AlertEvent`` per ``(rule, call)`` and still refuses to pretend it transferred
  anything.
* Neither route lets one tenant see, or fire, another tenant's words.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select

import app.db.models  # noqa: F401
from app.alerts import notifier
from app.db.models import CallStatus, UserRole
from app.db.monitoring_models import AlertRule
from tests.conftest import auth_headers, make_call, make_tenant, make_user


def _turn(text: str, speaker: str = "caller", **overrides) -> dict:
    return {"speaker": speaker, "text": text, "sentiment": 0.1, "latency_ms": 300.0, **overrides}


async def _headers(client, db, tenant) -> dict:
    user = await make_user(db, tenant, UserRole.OWNER)
    return await auth_headers(client, user)


async def _rule(db, tenant, *, keywords, name="cancel watch", enabled=True, **params):
    rule = AlertRule(
        tenant_id=tenant.id,
        name=f"{name}-{uuid.uuid4().hex[:6]}",
        metric="keyword",
        comparator="gte",
        threshold=1,
        window_minutes=15,
        cooldown_minutes=0,
        channels=["in_app"],
        enabled=enabled,
        params={"keywords": list(keywords), **params},
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return rule


async def _auto_rule(client, headers, *, keywords, action="alert", max_per_call=1, **config):
    resp = await client.post(
        "/api/calls/auto-actions",
        json={
            "name": f"kw-{uuid.uuid4().hex[:6]}",
            "trigger": "keyword",
            "action": action,
            "keywords": keywords,
            "action_config": config,
            "max_per_call": max_per_call,
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ------------------------------------------------------------- live scoring ---


async def test_the_live_score_reports_the_words_the_tenant_watches(client, db):
    tenant = await make_tenant(db, "Live Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    await _rule(db, tenant, keywords=["cancel", "refund"])

    resp = await client.post(
        f"/api/calls/{call.id}/live-score",
        json={
            "turns": [
                _turn("I want to cancel my appointment"),
                _turn("Of course, one moment.", speaker="agent"),
                _turn("and I want a refund"),
                _turn("Anything else?"),
            ]
        },
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["scored"] is True
    assert body["keyword_hits"] == ["cancel", "refund"]


async def test_an_agent_mentioning_the_word_does_not_count(client, db):
    tenant = await make_tenant(db, "Live Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    await _rule(db, tenant, keywords=["cancel"])

    resp = await client.post(
        f"/api/calls/{call.id}/live-score",
        json={"turns": [_turn("I cannot cancel that", speaker="agent"), _turn("fine"), _turn("ok")]},
        headers=headers,
    )

    assert resp.json()["keyword_hits"] == []


async def test_hits_are_still_reported_before_there_is_enough_for_a_score(client, db):
    tenant = await make_tenant(db, "Live Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    await _rule(db, tenant, keywords=["cancel"])

    resp = await client.post(
        f"/api/calls/{call.id}/live-score",
        json={"turns": [_turn("I want to cancel")]},
        headers=headers,
    )

    body = resp.json()
    assert body["scored"] is False
    assert body["reason"] == "insufficient_samples"
    assert body["keyword_hits"] == ["cancel"]


async def test_a_tenant_without_keyword_rules_gets_a_normal_score(client, db):
    tenant = await make_tenant(db, "Silent Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)

    resp = await client.post(
        f"/api/calls/{call.id}/live-score",
        json={"turns": [_turn("I want to cancel"), _turn("ok"), _turn("bye")]},
        headers=headers,
    )

    assert resp.status_code == 200
    assert resp.json()["keyword_hits"] == []


async def test_one_broken_rule_does_not_stop_the_score(client, db):
    tenant = await make_tenant(db, "Broken Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    broken = AlertRule(
        tenant_id=tenant.id,
        name="broken",
        metric="keyword",
        comparator="gte",
        threshold=1,
        window_minutes=15,
        cooldown_minutes=0,
        channels=["in_app"],
        enabled=True,
        params={"keywords": []},
    )
    db.add(broken)
    await db.commit()
    await _rule(db, tenant, keywords=["cancel"])

    resp = await client.post(
        f"/api/calls/{call.id}/live-score",
        json={"turns": [_turn("I want to cancel"), _turn("ok"), _turn("bye")]},
        headers=headers,
    )

    assert resp.status_code == 200
    assert resp.json()["keyword_hits"] == ["cancel"]


async def test_another_tenants_words_are_not_watched(client, db):
    other = await make_tenant(db, "Other Clinic")
    tenant = await make_tenant(db, "Mine Clinic")
    await _rule(db, other, keywords=["cancel"])
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)

    resp = await client.post(
        f"/api/calls/{call.id}/live-score",
        json={"turns": [_turn("I want to cancel"), _turn("ok"), _turn("bye")]},
        headers=headers,
    )

    assert resp.json()["keyword_hits"] == []


async def test_a_disabled_rule_is_not_watched(client, db):
    tenant = await make_tenant(db, "Paused Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    await _rule(db, tenant, keywords=["cancel"], enabled=False)

    resp = await client.post(
        f"/api/calls/{call.id}/live-score",
        json={"turns": [_turn("I want to cancel"), _turn("ok"), _turn("bye")]},
        headers=headers,
    )

    assert resp.json()["keyword_hits"] == []


# ------------------------------------------------------------ auto actions ---


async def test_the_evaluate_route_now_records_a_real_alert(client, db):
    tenant = await make_tenant(db, "Auto Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    await _auto_rule(client, headers, keywords=["cancel"], channels=["in_app"])

    resp = await client.post(
        f"/api/calls/{call.id}/auto-actions/evaluate",
        json={"text": "I want to cancel my appointment"},
        headers=headers,
    )

    body = resp.json()
    assert resp.status_code == 200, resp.text
    assert body["matched"] == 1
    assert body["decisions"][0]["action"] == "alert"
    assert body["decisions"][0]["status"] == "applied"
    events = (await db.execute(select(notifier.AlertEvent))).scalars().all()
    assert len(events) == 1
    assert events[0].tenant_id == tenant.id


async def test_evaluating_twice_does_not_page_twice(client, db):
    tenant = await make_tenant(db, "Auto Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    await _auto_rule(client, headers, keywords=["cancel"])

    first = await client.post(
        f"/api/calls/{call.id}/auto-actions/evaluate",
        json={"text": "I want to cancel"},
        headers=headers,
    )
    second = await client.post(
        f"/api/calls/{call.id}/auto-actions/evaluate",
        json={"text": "cancel it please"},
        headers=headers,
    )

    assert first.json()["decisions"][0]["status"] == "applied"
    # The rule's own budget (`max_per_call=1`) stops the second attempt before the
    # handler is even called. Both layers are real: the budget keeps the *decision*
    # from repeating, the handler's dedupe key keeps the *event* from repeating.
    assert second.json()["decisions"][0]["status"] == "skipped"
    assert second.json()["decisions"][0]["reason"] == "loop_guard"
    events = (await db.execute(select(notifier.AlertEvent))).scalars().all()
    assert len(events) == 1


async def test_a_budget_of_two_still_pages_only_once(client, db):
    """The handler's dedupe key is what protects a rule allowed to fire twice."""
    tenant = await make_tenant(db, "Loud Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    await _auto_rule(client, headers, keywords=["cancel"], max_per_call=2)

    first = await client.post(
        f"/api/calls/{call.id}/auto-actions/evaluate",
        json={"text": "I want to cancel"},
        headers=headers,
    )
    second = await client.post(
        f"/api/calls/{call.id}/auto-actions/evaluate",
        json={"text": "cancel it now"},
        headers=headers,
    )

    assert first.json()["decisions"][0]["status"] == "applied"
    assert second.json()["decisions"][0]["status"] == "skipped"
    assert second.json()["decisions"][0]["detail"]["reason"] == "already_alerted"
    events = (await db.execute(select(notifier.AlertEvent))).scalars().all()
    assert len(events) == 1


async def test_a_transfer_is_still_refused_rather_than_faked(client, db):
    tenant = await make_tenant(db, "Transfer Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    await _auto_rule(client, headers, keywords=["manager"], action="transfer", to="+15551234567")

    resp = await client.post(
        f"/api/calls/{call.id}/auto-actions/evaluate",
        json={"text": "I want to speak to a manager"},
        headers=headers,
    )

    decision = resp.json()["decisions"][0]
    assert decision["status"] == "skipped"
    # `reason` is why the rule matched; `detail` is why nothing happened.
    assert decision["reason"] == "keyword 'manager'"
    assert decision["detail"]["reason"] == "no_handler_registered"
    assert (await db.execute(select(notifier.AlertEvent))).scalars().all() == []


async def test_the_run_is_visible_in_the_calls_auto_action_history(client, db):
    tenant = await make_tenant(db, "History Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)
    await _auto_rule(client, headers, keywords=["cancel"])
    await client.post(
        f"/api/calls/{call.id}/auto-actions/evaluate",
        json={"text": "cancel"},
        headers=headers,
    )

    resp = await client.get(f"/api/calls/{call.id}/auto-actions", headers=headers)

    runs = resp.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["action"] == "alert"
    assert runs[0]["status"] == "applied"
    assert runs[0]["detail"]["event_id"]


async def test_an_alert_rule_belonging_to_another_tenant_does_not_fire(client, db):
    other = await make_tenant(db, "Other Clinic")
    tenant = await make_tenant(db, "Mine Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    mine = await _headers(client, db, tenant)
    theirs = await _headers(client, db, other)
    await _auto_rule(client, theirs, keywords=["cancel"])

    resp = await client.post(
        f"/api/calls/{call.id}/auto-actions/evaluate",
        json={"text": "I want to cancel"},
        headers=mine,
    )

    assert resp.json()["matched"] == 0
    assert (await db.execute(select(notifier.AlertEvent))).scalars().all() == []


async def test_evaluating_another_tenants_call_is_404(client, db):
    other = await make_tenant(db, "Other Clinic")
    tenant = await make_tenant(db, "Mine Clinic")
    call = await make_call(db, other, status=CallStatus.IN_PROGRESS)
    headers = await _headers(client, db, tenant)

    resp = await client.post(
        f"/api/calls/{call.id}/auto-actions/evaluate",
        json={"text": "cancel"},
        headers=headers,
    )

    assert resp.status_code == 404
