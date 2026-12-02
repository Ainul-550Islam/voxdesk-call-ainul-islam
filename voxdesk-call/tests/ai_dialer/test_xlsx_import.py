import io
import unittest
from openpyxl import Workbook
from app.ai_dialer.enrollment import ImportStatus
from app.ai_dialer.upload_xlsx import parse_xlsx_import


def workbook_bytes(rows):
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


class XlsxImportTests(unittest.TestCase):
    def test_string_phone_duplicate_and_invalid(self):
        data = workbook_bytes([["phone", "name"], ["+12025550123", "A"],
                               ["+12025550123", "B"], ["bad", "C"], [12025550123, "D"]])
        rows = parse_xlsx_import(data)
        self.assertEqual([row.status for row in rows], [ImportStatus.VALIDATING, ImportStatus.ENROLL_FAILED,
                                                        ImportStatus.ENROLL_FAILED, ImportStatus.ENROLL_FAILED])
        self.assertEqual([row.reason for row in rows], [None, "duplicate", "Invalid phone number", "Invalid phone number"])
        self.assertNotIn("+12025550123", repr(rows))

    def test_existing_contact_marked_duplicate(self):
        data = workbook_bytes([["phone"], ["+12025550123"]])
        self.assertEqual(parse_xlsx_import(data, existing_phones=frozenset({"+12025550123"}))[0].reason, "duplicate")


if __name__ == "__main__":
    unittest.main()
