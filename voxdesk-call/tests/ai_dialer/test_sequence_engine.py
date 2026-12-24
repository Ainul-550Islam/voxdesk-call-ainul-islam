"""Offline tests for sequence decision proposals, not provider placement."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
from zoneinfo import ZoneInfo

from app.ai_dialer.sequence_engine import (
    AttemptContext, AttemptResult, DecisionError, StepKind, decide_next,
)
from app.ai_dialer.sequence_model import Attempt, Destination, Node


class SequenceEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
        self.ctx = AttemptContext(0, self.now - timedelta(minutes=5), self.now)
        self.call = Node("a", "Call", "call", (Attempt(0), Attempt(3600)))

    def test_double_dial_occurs_once_on_unanswered_call(self) -> None:
        first = decide_next(self.ctx, AttemptResult.NO_ANSWER, self.call)
        self.assertEqual(first.kind, StepKind.DOUBLE_DIAL)
        self.assertEqual(first.at, self.now)
        second = decide_next(replace(self.ctx, dial_count=2), AttemptResult.NO_ANSWER, self.call)
        self.assertEqual(second.kind, StepKind.RETRY)
        self.assertEqual(second.at, self.ctx.started_at + timedelta(hours=1))
        with self.assertRaises(DecisionError):
            decide_next(replace(self.ctx, dial_count=3), AttemptResult.NO_ANSWER, self.call)

    def test_skip_double_dial_conditions(self) -> None:
        variants = (
            replace(self.ctx, voicemail_left=True),
            replace(self.ctx, double_dial_enabled=False),
            replace(self.ctx, campaign_status="paused"),
            replace(self.ctx, campaign_status="stopped"),
            replace(self.ctx, manually_stopped=True),
        )
        for ctx in variants:
            with self.subTest(ctx=ctx):
                self.assertEqual(decide_next(ctx, AttemptResult.NO_ANSWER, self.call).kind, StepKind.RETRY)
        self.assertEqual(decide_next(self.ctx, AttemptResult.IVR, self.call).kind, StepKind.EVALUATE_METRICS_ONLY)
        self.assertEqual(decide_next(self.ctx, AttemptResult.INVALID_NUMBER, self.call).kind, StepKind.FAILED)
        self.assertEqual(decide_next(self.ctx, AttemptResult.CARRIER_REJECT, self.call).kind, StepKind.FAILED)

    def test_sms_does_not_double_dial(self) -> None:
        sms = Node("s", "SMS", "sms", (Attempt(0), Attempt(120)))
        self.assertEqual(decide_next(self.ctx, AttemptResult.NO_REPLY, sms).kind, StepKind.RETRY)
        with self.assertRaises(DecisionError):
            decide_next(replace(self.ctx, dial_count=2), AttemptResult.NO_REPLY, sms)
        with self.assertRaises(DecisionError):
            decide_next(self.ctx, AttemptResult.IVR, sms)
        with self.assertRaises(DecisionError):
            decide_next(self.ctx, AttemptResult.REPLIED, self.call)

    def test_last_attempt_no_response_route_and_end(self) -> None:
        ctx = replace(self.ctx, attempt_index=1, dial_count=2)
        self.assertEqual(decide_next(ctx, AttemptResult.NO_ANSWER, self.call).kind, StepKind.END)
        routed = replace(self.call, no_response=Destination("node", "followup"))
        self.assertEqual(decide_next(ctx, AttemptResult.NO_ANSWER, routed).node_key, "followup")
        invalid = replace(self.call, no_response=Destination("end_success"))
        with self.assertRaises(DecisionError):
            decide_next(ctx, AttemptResult.NO_ANSWER, invalid)

    def test_callback_precedes_normal_outcomes(self) -> None:
        when = self.now + timedelta(hours=1)
        ctx = replace(self.ctx, callback_requested=True, callback_at=when)
        step = decide_next(ctx, AttemptResult.ANSWERED, self.call)
        self.assertEqual((step.kind, step.at), (StepKind.CALLBACK, when))
        self.assertEqual(decide_next(ctx, AttemptResult.DO_NOT_CONTACT, self.call).kind, StepKind.DO_NOT_CALL)

    def test_callback_fallback_and_bad_times(self) -> None:
        ctx = replace(self.ctx, callback_requested=True)
        threshold = self.now + timedelta(hours=24)
        step = decide_next(ctx, AttemptResult.ANSWERED, self.call, next_in_window=lambda x: x + timedelta(hours=2))
        self.assertEqual(step.at, threshold + timedelta(hours=2))
        with self.assertRaises(DecisionError):
            decide_next(ctx, AttemptResult.ANSWERED, self.call)
        with self.assertRaises(DecisionError):
            decide_next(ctx, AttemptResult.ANSWERED, self.call, next_in_window=lambda x: x - timedelta(seconds=1))
        with self.assertRaises(DecisionError):
            decide_next(replace(ctx, callback_at=self.now), AttemptResult.ANSWERED, self.call)

    def test_elapsed_time_across_spring_dst_is_24_hours(self) -> None:
        zone = ZoneInfo("America/New_York")
        start = datetime(2026, 3, 7, 12, tzinfo=zone)
        ctx = AttemptContext(0, start, start, callback_requested=True)
        step = decide_next(ctx, AttemptResult.ANSWERED, self.call, next_in_window=lambda x: x)
        elapsed = step.at.astimezone(timezone.utc) - start.astimezone(timezone.utc)
        self.assertEqual(elapsed, timedelta(hours=24))
        self.assertEqual(step.at.hour, 13)
        day_node = Node("a", "Call", "call", (Attempt(0), Attempt(86400)))
        retry = decide_next(replace(ctx, callback_requested=False, dial_count=2),
                            AttemptResult.NO_ANSWER, day_node)
        self.assertEqual(retry.at.astimezone(timezone.utc) - start.astimezone(timezone.utc),
                         timedelta(hours=24))

    def test_bad_snapshot_fails_closed(self) -> None:
        for ctx in (
            replace(self.ctx, started_at=datetime(2026, 1, 1)),
            replace(self.ctx, attempt_index=-1),
            replace(self.ctx, attempt_index=99),
            replace(self.ctx, campaign_status="draft"),
            replace(self.ctx, started_at=self.now + timedelta(seconds=1)),
        ):
            with self.subTest(ctx=ctx):
                with self.assertRaises(DecisionError):
                    decide_next(ctx, AttemptResult.NO_ANSWER, self.call)


if __name__ == "__main__":
    unittest.main()
