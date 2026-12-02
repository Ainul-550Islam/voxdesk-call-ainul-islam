import unittest
import uuid
from app.core.errors import BadRequestError
from app.services import analytics_service, custom_dashboard_service
from app.services.conductor_analytics_service import validate_chart_spec


def valid():
    return {"title": "Calls over time", "metric": "total_calls", "dimension": "day", "chart_type": "line", "filters": {}}


class AnalyticsWhitelistTests(unittest.TestCase):
    def test_all_metric_dimension_and_chart_values_use_existing_whitelists(self):
        for field, options in (("metric", analytics_service.ALLOWED_METRICS), ("dimension", analytics_service.ALLOWED_GROUP_DIMENSIONS), ("chart_type", custom_dashboard_service.ALLOWED_CHART_TYPES)):
            for value in options:
                spec = {**valid(), field: value}
                result = validate_chart_spec(spec)
                self.assertEqual(result["widget"][field], value)
                self.assertFalse(result["persisted"])
                self.assertFalse(result["sql_executed"])
                self.assertFalse(result["approval_workflow_connected"])

    def test_unknown_fields_sql_and_filters_rejected(self):
        cases = [{**valid(), "metric": "drop table calls"}, {**valid(), "dimension": "other"},
                 {**valid(), "chart_type": "heatmap"}, {**valid(), "sql": "select * from calls"},
                 {**valid(), "filters": {"sql": "select"}}, {**valid(), "filters": {"number": "+12025550123"}},
                 {**valid(), "filters": {"agent_id": "other tenant"}}, {**valid(), "filters": {"booked": "false"}},
                 {**valid(), "filters": {"direction": "unknown"}}, {**valid(), "filters": {"status": "bad"}}]
        for spec in cases:
            with self.subTest(spec=spec):
                with self.assertRaises(BadRequestError):
                    validate_chart_spec(spec)

    def test_allowed_filters_are_typed_and_uuid_canonicalized(self):
        agent = uuid.uuid4()
        spec = {**valid(), "filters": {"agent_id": str(agent).upper(), "direction": "outbound", "booked": False, "status": "completed"}}
        got = validate_chart_spec(spec)["widget"]["filters"]
        self.assertEqual(got, {"agent_id": str(agent), "direction": "outbound", "booked": False, "status": "completed"})
