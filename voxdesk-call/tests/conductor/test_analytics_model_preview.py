import unittest
from app.core.errors import BadRequestError
from app.services.conductor_analytics_service import propose_chart_preview


class AnalyticsModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_fake_model_receives_only_redacted_request_and_whitelists(self):
        seen = []
        async def model(payload):
            seen.append(payload)
            return {"title": "Calls", "metric": "total_calls", "dimension": "day", "chart_type": "bar", "filters": {}}
        result = await propose_chart_preview("Show calls for person@example.org using vdk_ABCDEF123456", proposer=model)
        self.assertNotIn("person@example.org", seen[0]["question"])
        self.assertNotIn("vdk_ABCDEF123456", seen[0]["question"])
        self.assertEqual(set(seen[0]), {"question", "allowed_metrics", "allowed_dimensions", "allowed_chart_types", "allowed_filters"})
        self.assertEqual(result["status"], "preview_only")

    async def test_fake_model_cannot_supply_raw_sql_or_skip_fields(self):
        for output in ({"sql": "SELECT * FROM calls"}, {"title": "x", "metric": "fake", "dimension": "day", "chart_type": "bar"}):
            async def model(_, output=output):
                return output
            with self.assertRaises(BadRequestError):
                await propose_chart_preview("Make a chart", proposer=model)
