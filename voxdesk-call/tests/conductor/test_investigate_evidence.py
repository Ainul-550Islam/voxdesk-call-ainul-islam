import unittest
from unittest.mock import AsyncMock, patch
from app.core.errors import BadRequestError
from app.services import conductor_investigate_service as service
from tests.conductor.conductor_preview_fixture import fixture


class EvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine, self.sessions, self.ids = await fixture()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_real_evidence_verifier_reused_once_per_cited_call(self):
        i = self.ids
        async def model(_):
            return {"claims": [{"text": "One", "call_ids": [str(i["a"])]},
                               {"text": "Two", "call_ids": [str(i["a"])]}]}
        async with self.sessions() as session:
            with patch.object(service, "validate_and_resolve_evidence", new=AsyncMock(wraps=service.validate_and_resolve_evidence)) as check:
                result = await service.investigate_calls(session, service.CallFilter(i["tenant"], i["env"]), summarizer=model)
            self.assertEqual(check.await_count, 1)
            self.assertEqual(check.await_args.kwargs["source_id"], str(i["a"]))
            self.assertEqual(len(result["model_claims"]), 2)

    async def test_verifier_failure_propagates(self):
        i = self.ids
        async def model(_):
            return {"claims": [{"text": "One", "call_ids": [str(i["a"])]}]}
        async with self.sessions() as session:
            with patch.object(service, "validate_and_resolve_evidence", new=AsyncMock(side_effect=BadRequestError("deleted"))):
                with self.assertRaises(BadRequestError):
                    await service.investigate_calls(session, service.CallFilter(i["tenant"], i["env"]), summarizer=model)
