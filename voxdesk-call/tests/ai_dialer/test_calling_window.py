from datetime import date, datetime, timezone
import unittest
from zoneinfo import ZoneInfo

from app.ai_dialer.calling_window import CallingWindow, TimezoneMode, Window, is_open, next_open, resolve_timezone


class CallingWindowTests(unittest.TestCase):
    def test_cutoff_multiple_windows_and_holiday(self):
        zone = ZoneInfo("America/New_York")
        monday = date(2026, 1, 5)
        schedule = CallingWindow({0: (Window(540, 720), Window(780, 1080)),
                                  1: (Window(540, 1080),)}, frozenset({monday}))
        self.assertFalse(is_open(schedule, datetime(2026, 1, 5, 15, tzinfo=timezone.utc), zone))
        self.assertEqual(next_open(schedule, datetime(2026, 1, 5, 15, tzinfo=timezone.utc), zone),
                         datetime(2026, 1, 6, 14, tzinfo=timezone.utc))
        day = CallingWindow({0: (Window(540, 720), Window(780, 1080))})
        self.assertTrue(is_open(day, datetime(2026, 1, 5, 16, 58, 59, tzinfo=timezone.utc), zone))
        self.assertFalse(is_open(day, datetime(2026, 1, 5, 16, 59, tzinfo=timezone.utc), zone))
        self.assertEqual(next_open(day, datetime(2026, 1, 5, 17, tzinfo=timezone.utc), zone),
                         datetime(2026, 1, 5, 18, tzinfo=timezone.utc))

    def test_gap_and_fold(self):
        zone = ZoneInfo("America/New_York")
        gap = CallingWindow({6: (Window(120, 225),)})
        self.assertEqual(next_open(gap, datetime(2026, 3, 8, 6, 59, tzinfo=timezone.utc), zone),
                         datetime(2026, 3, 8, 7, tzinfo=timezone.utc))
        fold = CallingWindow({6: (Window(60, 120),)})
        self.assertEqual(next_open(fold, datetime(2026, 11, 1, 5, 59, tzinfo=timezone.utc), zone),
                         datetime(2026, 11, 1, 6, tzinfo=timezone.utc))

    def test_timezone_and_invalid_inputs(self):
        self.assertEqual(resolve_timezone(TimezoneMode.CONTACT_LOCAL, fallback="UTC").key, "UTC")
        self.assertEqual(resolve_timezone(TimezoneMode.DYNAMIC_VARIABLE, fallback="UTC", dynamic_value="Asia/Dhaka").key, "Asia/Dhaka")
        with self.assertRaises(ValueError):
            resolve_timezone(TimezoneMode.FIXED, fallback="UTC", fixed="Not/AZone")
        with self.assertRaises(ValueError):
            Window(1, 60)
        with self.assertRaises(ValueError):
            Window(1380, 60)
        with self.assertRaises(ValueError):
            CallingWindow({0: (Window(540, 720), Window(600, 780))})
        with self.assertRaises(ValueError):
            is_open(CallingWindow({0: (Window(540, 720),)}), datetime(2026, 1, 5), ZoneInfo("UTC"))


if __name__ == "__main__":
    unittest.main()
