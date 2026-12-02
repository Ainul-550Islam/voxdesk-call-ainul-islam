"""Offline tests for outcome precedence, privacy handoff and comparison."""
from __future__ import annotations

import asyncio
import unittest

from app.ai_dialer.outcomes import (
    MetricCondition, OutcomeConfigurationError, OutcomeRule, evaluate,
    metric_matches, validate_contact_updates,
)


class OutcomeEvaluationTests(unittest.IsolatedAsyncioTestCase):
    async def test_node_metrics_win_before_global_and_prompt(self) -> None:
        calls = []
        async def classifier(rules, transcript):
            calls.append((rules, transcript))
            return "prompt"
        node = (OutcomeRule("node", "Node", "metrics", (MetricCondition("score", ">", 2),)),)
        global_rules = (
            OutcomeRule("prompt", "Prompt", "prompt", prompt="Classify"),
            OutcomeRule("global", "Global", "metrics", (MetricCondition("score", ">", 1),)),
        )
        result = await evaluate(node, global_rules, {"score": 3}, [], classifier=classifier, redact=lambda s: s)
        self.assertEqual((result.id, result.source), ("node", "metrics"))
        self.assertEqual(calls, [])

    async def test_one_classifier_call_redacts_and_uses_last_100(self) -> None:
        calls = []
        async def classifier(rules, transcript):
            calls.append((rules, transcript))
            return "global"
        node = (OutcomeRule("node", "Node", "prompt", prompt="one"),)
        global_rules = (OutcomeRule("global", "Global", "prompt", prompt="two"),)
        result = await evaluate(node, global_rules, {}, [str(i) for i in range(120)],
                                classifier=classifier, redact=lambda s: "redacted:" + s)
        self.assertEqual((result.id, result.source), ("global", "prompt"))
        self.assertEqual(len(calls), 1)
        self.assertEqual([x.id for x in calls[0][0]], ["node", "global"])
        self.assertEqual(len(calls[0][1]), 100)
        self.assertEqual(calls[0][1][0], "redacted:20")

    async def test_other_on_error_unknown_or_missing_redactor(self) -> None:
        calls = []
        async def classifier(rules, transcript):
            calls.append(True)
            return "not-listed"
        rules = (OutcomeRule("prompt", "Prompt", "prompt", prompt="Classify"),)
        self.assertEqual((await evaluate(rules, (), {}, [], classifier=classifier, redact=lambda s: s)).id, "other")
        self.assertEqual((await evaluate(rules, (), {}, [], classifier=classifier)).id, "other")
        self.assertEqual(len(calls), 1)
        async def broken(rules, transcript):
            raise RuntimeError("offline test")
        self.assertEqual((await evaluate(rules, (), {}, [], classifier=broken, redact=lambda s: s)).id, "other")

    async def test_cancellation_is_not_swallowed(self) -> None:
        async def cancelled(rules, transcript):
            raise asyncio.CancelledError()
        rules = (OutcomeRule("prompt", "Prompt", "prompt", prompt="Classify"),)
        with self.assertRaises(asyncio.CancelledError):
            await evaluate(rules, (), {}, [], classifier=cancelled, redact=lambda s: s)

    async def test_dnc_fast_path_and_ivr_no_prompt(self) -> None:
        async def forbidden(rules, transcript):
            self.fail("classifier must not be called")
        prompt = (OutcomeRule("prompt", "Prompt", "prompt", prompt="Classify"),)
        result = await evaluate(prompt, (), {}, [], classifier=forbidden, redact=lambda s: s, do_not_contact=True)
        self.assertEqual(result.id, "do_not_call")
        result = await evaluate(prompt, (), {}, [], classifier=forbidden, redact=lambda s: s, ivr_reached=True)
        self.assertEqual(result.id, "unanswered")
        metric = (OutcomeRule("ivr", "IVR", "metrics", (MetricCondition("reason", "=", "ivr_reached"),)),)
        result = await evaluate(metric, prompt, {"reason": "IVR_REACHED"}, [], ivr_reached=True)
        self.assertEqual(result.id, "ivr")

    async def test_invalid_rules_are_rejected(self) -> None:
        duplicate = (OutcomeRule("x", "One", "prompt", prompt="one"),
                     OutcomeRule("x", "Two", "prompt", prompt="two"))
        with self.assertRaises(OutcomeConfigurationError):
            await evaluate(duplicate, (), {}, [])
        with self.assertRaises(OutcomeConfigurationError):
            await evaluate((OutcomeRule("x", "X", "metrics"),), (), {}, [])
        with self.assertRaises(OutcomeConfigurationError):
            await evaluate((OutcomeRule("x", "X", "metrics", (MetricCondition("", "=", 1),)),), (), {}, [])

    def test_metric_comparisons(self) -> None:
        variables = {"city": "Dhaka", "count": "100.5", "missing_value": None, "money": "$5,000"}
        examples = (
            (MetricCondition("city", "=", "DHAKA"), True),
            (MetricCondition("city", "≠", "Chittagong"), True),
            (MetricCondition("city", "contains", "HAK"), True),
            (MetricCondition("city", "not_contains", "XYZ"), True),
            (MetricCondition("count", ">", 100), True),
            (MetricCondition("count", "≥", 100.5), True),
            (MetricCondition("count", "<", 101), True),
            (MetricCondition("count", "≤", 100.5), True),
            (MetricCondition("money", ">", 100), False),
            (MetricCondition("absent", "≠", "x"), False),
            (MetricCondition("missing_value", "not_exists"), True),
            (MetricCondition("city", "exists"), True),
        )
        for condition, expected in examples:
            with self.subTest(condition=condition):
                self.assertEqual(metric_matches(condition, variables), expected)

    def test_protected_fields_cannot_be_written(self) -> None:
        self.assertEqual(validate_contact_updates({"company": "A"}, {"company"}), {"company": "A"})
        for field in ("phone", "phone_e164", "agent_memory", "custom_memory"):
            with self.subTest(field=field):
                with self.assertRaises(OutcomeConfigurationError):
                    validate_contact_updates({field: "x"}, {field})


if __name__ == "__main__":
    unittest.main()
