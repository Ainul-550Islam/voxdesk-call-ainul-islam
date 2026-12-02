import asyncio
import unittest
from app.ai_dialer.classifier import ClassifierRequest, ModelReply, classify
from app.ai_dialer.outcomes import OutcomeRule


class ClassifierTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.rules = (OutcomeRule("yes", "Yes", "prompt", prompt="Ask test@example.com if interested"),)
        self.seen = []
        self.usage = []

    async def transport(self, request):
        self.seen.append(request)
        return ModelReply('{"outcome_id":"yes"}', 11, 2, "private-ref")

    async def record(self, reply):
        self.usage.append((reply.input_tokens, reply.output_tokens))

    async def test_single_call_redaction_last_100_and_usage(self):
        transcript = ("discard me",) + ("hello +12025550123",) * 100
        self.assertEqual(await classify(self.rules, transcript, transport=self.transport, record_usage=self.record), "yes")
        self.assertEqual(len(self.seen), 1)
        request = self.seen[0]
        self.assertIsInstance(request, ClassifierRequest)
        self.assertEqual(request.temperature, 0)
        self.assertEqual(len(request.transcript), 100)
        self.assertNotIn("+12025550123", repr(request.transcript))
        self.assertNotIn("test@example.com", repr(request.prompts))
        self.assertEqual(self.usage, [(11, 2)])
        self.assertNotIn("private-ref", repr(ModelReply("{}", 1, 1, "private-ref")))

    async def test_bad_json_unknown_extra_or_duplicate_and_usage(self):
        for data in ('{"outcome_id":"unknown"}', '{"outcome_id":"yes","extra":1}',
                     '{"outcome_id":"yes","outcome_id":"yes"}', 'not json', '{"outcome_id":null}'):
            async def transport(request, data=data):
                return ModelReply(data, 1, 1)
            self.assertIsNone(await classify(self.rules, (), transport=transport, record_usage=self.record))
        self.assertEqual(len(self.usage), 5)

    async def test_failure_returns_other_and_cancellation_propagates(self):
        async def failed(request):
            raise RuntimeError("provider offline")
        self.assertIsNone(await classify(self.rules, (), transport=failed, record_usage=self.record))
        async def cancelled(request):
            raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await classify(self.rules, (), transport=cancelled, record_usage=self.record)
        async def bad_usage(reply):
            raise RuntimeError("meter down")
        self.assertIsNone(await classify(self.rules, (), transport=self.transport, record_usage=bad_usage))


if __name__ == "__main__":
    unittest.main()
