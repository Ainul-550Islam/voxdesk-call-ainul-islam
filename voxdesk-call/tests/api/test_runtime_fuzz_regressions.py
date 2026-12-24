"""Regressions found by driving every route of a live server with schema-built requests.

Each of these answered ``500 internal_error`` before the fix. A request a client got
wrong, or for something that is not theirs, must be a 4xx; and the on-demand security
harness must not wipe the process-wide brute-force counters it is probing.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

from app.core import rate_limit
from tests.conftest import auth_headers

pytestmark = pytest.mark.asyncio


async def test_accepting_an_invitation_while_signed_in_is_a_client_error(client: AsyncClient, owner_a) -> None:
    # get_optional_context() called get_context() without the DB session, so every
    # signed-in accept crashed with "'Depends' object has no attribute 'bind'".
    headers = await auth_headers(client, owner_a)
    response = await client.post(
        f"/api/organizations/{uuid.uuid4()}/invitations/accept",
        json={"invitation_token": "x" * 32},
        headers=headers,
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "invitation_invalid"


async def test_a_review_for_an_unknown_environment_is_not_found(client: AsyncClient, owner_a) -> None:
    headers = await auth_headers(client, owner_a)
    response = await client.post(
        "/api/reviews",
        json={"environment_id": str(uuid.uuid4()), "case_type": "x", "agent_type": "x", "reason": "x"},
        headers=headers,
    )
    assert response.status_code == 404, response.text


async def test_salesforce_connect_with_a_disallowed_host_is_a_validation_error(client: AsyncClient, owner_a) -> None:
    headers = await auth_headers(client, owner_a)
    response = await client.post(
        "/api/integrations/salesforce/connect",
        json={"instance_url": "https://example.com/hook", "access_token": "x" * 10},
        headers=headers,
    )
    assert response.status_code == 422, response.text


async def test_connecting_an_unknown_integration_provider_is_a_client_error(client: AsyncClient, owner_a) -> None:
    headers = await auth_headers(client, owner_a)
    response = await client.post("/api/v1/integrations/not-a-provider/connect", json={}, headers=headers)
    assert response.status_code == 400, response.text
    assert "Unsupported" in response.json()["detail"]["message"]


async def test_redriving_an_unknown_siem_dead_letter_is_not_found(client: AsyncClient, owner_a) -> None:
    headers = await auth_headers(client, owner_a)
    response = await client.post(
        f"/api/tenants/{owner_a.tenant_id}/compliance/siem/dead-letters/{uuid.uuid4()}/redrive",
        headers=headers,
    )
    assert response.status_code == 404, response.text


async def test_the_security_harness_runs_in_a_server_and_keeps_live_rate_limit_state(
    client: AsyncClient, owner_a
) -> None:
    rate_limit.reset_identity_limiter()
    who = f"victim-{uuid.uuid4()}"
    assert await rate_limit.allow_identity_action(action="mfa_verify", who=who, limit=1)
    assert not await rate_limit.allow_identity_action(action="mfa_verify", who=who, limit=1)

    headers = await auth_headers(client, owner_a)
    response = await client.post(f"/api/tenants/{owner_a.tenant_id}/compliance/security/harness/run", headers=headers)
    assert response.status_code == 200, response.text

    # The probe used to reset the shared limiter, handing an attacker a fresh budget.
    assert not await rate_limit.allow_identity_action(action="mfa_verify", who=who, limit=1)


async def test_agent_health_needs_a_signed_in_user_and_a_real_agent(client: AsyncClient, owner_a) -> None:
    # It used to answer "healthy" to anyone, for any id, without looking the agent up.
    unknown = uuid.uuid4()
    assert (await client.get(f"/api/v1/agents/{unknown}/health")).status_code == 401
    headers = await auth_headers(client, owner_a)
    assert (await client.get(f"/api/v1/agents/{unknown}/health", headers=headers)).status_code == 404
