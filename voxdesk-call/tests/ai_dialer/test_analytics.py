from datetime import date, datetime, timezone
import unittest
from zoneinfo import ZoneInfo

from app.ai_dialer.analytics import Bucket, ContactSnapshot, DialEvent, summarize


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.end = datetime(2026, 2, 1, tzinfo=timezone.utc)
        self.contacts = [ContactSnapshot("c1", "completed", "n1", datetime(2026, 1, 8, tzinfo=timezone.utc)),
                         ContactSnapshot("c2", "enrolled", "n2"),
                         ContactSnapshot("c3", "enroll_failed")]
        self.events = [DialEvent("a1", "c1", datetime(2026, 1, 7, 23, tzinfo=timezone.utc), False),
                       DialEvent("a2", "c1", datetime(2026, 1, 8, 1, tzinfo=timezone.utc), True),
                       DialEvent("a3", "c2", self.end, False)]

    def summarize(self, **kwargs):
        opts = dict(start=self.start, end=self.end, bucket=Bucket.DAY, zone=ZoneInfo("UTC"))
        opts.update(kwargs)
        return summarize(self.contacts, self.events, **opts)

    def test_counts_contacts_and_dials_distinctly(self):
        result = self.summarize()
        self.assertEqual((result.dialed, result.connected, result.converted, result.conversion_rate), (1, 1, 1, 1.0))
        self.assertEqual(result.dials_over_time, ((date(2026, 1, 7), 1), (date(2026, 1, 8), 1)))
        self.assertIn(("All contacts", "enroll_failed", 1), result.disposition_edges)

    def test_local_buckets_and_filters(self):
        result = self.summarize(zone=ZoneInfo("America/New_York"), bucket=Bucket.WEEK, phone_number_id="n1")
        self.assertEqual(result.dials_over_time, ((date(2026, 1, 5), 2),))
        self.assertEqual(result.conversions_over_time, ((date(2026, 1, 5), 1),))
        self.assertIsNone(self.summarize(contact_id="c3").conversion_rate)

    def test_bad_inputs_do_not_silently_disappear(self):
        with self.assertRaises(ValueError):
            summarize(self.contacts, [DialEvent("x", "missing", self.start, False)], start=self.start, end=self.end, bucket=Bucket.MONTH, zone=ZoneInfo("UTC"))
        with self.assertRaises(ValueError):
            summarize(self.contacts, [self.events[0], self.events[0]], start=self.start, end=self.end, bucket=Bucket.DAY, zone=ZoneInfo("UTC"))
        with self.assertRaises(ValueError):
            self.summarize(start=datetime(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
