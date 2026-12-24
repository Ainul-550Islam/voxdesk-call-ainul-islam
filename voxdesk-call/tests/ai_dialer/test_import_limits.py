import unittest
from app.ai_dialer.enrollment import ImportRejected, ImportStatus, MAX_CAMPAIGN_CONTACTS, parse_csv_import


class ImportLimitTests(unittest.TestCase):
    def test_good_invalid_and_duplicate_rows(self):
        rows = parse_csv_import(b"phone,name\n+12025550123,A\n+12025550123,B\ninvalid,C\n")
        self.assertEqual([x.status for x in rows], [ImportStatus.VALIDATING, ImportStatus.ENROLL_FAILED, ImportStatus.ENROLL_FAILED])
        self.assertEqual([x.reason for x in rows], [None, "duplicate", "Invalid phone number"])
        self.assertNotIn("+12025550123", repr(rows))
        existing = parse_csv_import(b"phone\n+12025550123\n", existing_phones=frozenset({"+12025550123"}))
        self.assertEqual(existing[0].reason, "duplicate")

    def test_whole_file_rejected_at_limits(self):
        data = b"phone\n" + b"+12025550123\n" * 50001
        with self.assertRaises(ImportRejected):
            parse_csv_import(data)
        with self.assertRaises(ImportRejected):
            parse_csv_import(b"phone\n+12025550123\n", max_bytes=10)
        with self.assertRaises(ImportRejected):
            parse_csv_import(b"phone\n+12025550123\n", existing_count=MAX_CAMPAIGN_CONTACTS)

    def test_invalid_format_or_unknown_existing_rejected(self):
        for data in (b"phone,phone\nx,y\n", b"phone\n\xff\n", b'phone\n"unterminated\n', b"name\nAlice\n", b"phone,name\n+12025550123\n"):
            with self.subTest(data=data), self.assertRaises(ImportRejected):
                parse_csv_import(data)
        with self.assertRaises(ValueError):
            parse_csv_import(b"phone\n", existing_phones=frozenset({"bad"}))


if __name__ == "__main__":
    unittest.main()
