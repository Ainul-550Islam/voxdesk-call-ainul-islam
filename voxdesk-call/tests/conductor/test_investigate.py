import unittest
import uuid
from datetime import datetime, timezone

from app.core.errors import BadRequestError
from app.services.conductor_investigate_service import CallFilter, investigate_calls
from tests.conductor.conductor_preview_fixture import fixture


class InvestigateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine, self.sessions, self.ids = await fixture()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_tenant_environment_filter_and_limit(self):
        i = self.ids
        async with self.sessions() as session:
            result = await investigate_calls(session, CallFilter(i["tenant"], i["env"], agent_id=i["agent"], intent="sales", limit=1))
            self.assertEqual(result["sample_count"], 1)
            self.assertTrue(result["truncated"])
            ids = {cid for group in result["clusters"] for cid in group["call_ids"]}
            self.assertTrue(ids <= {str(i["a"]), str(i["b"])})
            filtered = await investigate_calls(session, CallFilter(i["tenant"], i["env"], disconnection_reason="busy", limit=10))
            self.assertEqual(filtered["clusters"], [{"category": "busy", "count": 1, "call_ids": [str(i["a"])]}])

    async def test_time_bounds_and_validation(self):
        i = self.ids
        async with self.sessions() as session:
            end = datetime(2025, 1, 1, tzinfo=timezone.utc)
            result = await investigate_calls(session, CallFilter(i["tenant"], i["env"], end=end))
            self.assertEqual(result["sample_count"], 0)
            for f in (CallFilter(i["tenant"], i["env"], start=datetime(2025, 1, 1)),
                      CallFilter(i["tenant"], i["env"], limit=101),
                      CallFilter(i["tenant"], i["env"], start=end, end=end)):
                with self.assertRaises(BadRequestError):
                    await investigate_calls(session, f)

    async def test_fake_model_citations_are_checked_without_transcript_to_model(self):
        i = self.ids
        seen = []
        async def model(payload):
            seen.append(payload)
            return {"claims": [{"text": "The sampled call may have failed.", "call_ids": [str(i["a"])]}]}
        async with self.sessions() as session:
            result = await investigate_calls(session, CallFilter(i["tenant"], i["env"]), summarizer=model)
        self.assertEqual(result["model_claims"][0]["call_ids"], [str(i["a"])])
        self.assertFalse(result["model_claims"][0]["truth_verified"])
        self.assertNotIn("private person", str(seen))
        self.assertNotIn("+12025550102", str(seen))

    async def test_unknown_and_cross_scope_citations_fail_closed(self):
        i = self.ids
        async with self.sessions() as session:
            for invalid in (str(uuid.uuid4()), str(i["c"]), str(i["d"])):
                async def model(_payload, invalid=invalid):
                    return {"claims": [{"text": "A claim", "call_ids": [invalid]}]}
                with self.assertRaises(BadRequestError):
                    await investigate_calls(session, CallFilter(i["tenant"], i["env"]), summarizer=model)
