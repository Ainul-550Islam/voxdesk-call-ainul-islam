import io
import unittest
from zipfile import ZIP_DEFLATED, ZipFile
from openpyxl import Workbook
from app.ai_dialer.enrollment import ImportRejected
from app.ai_dialer.upload_xlsx import parse_xlsx_import


def make_workbook(*, formula=False, extra_sheet=False, far_cell=False):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["phone", "name"])
    sheet.append(["+12025550123", "=1+1" if formula else "A"])
    if far_cell:
        sheet["CW2"] = "outside 100 columns"
    if extra_sheet:
        workbook.create_sheet("hidden-extra")
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def add_entry(data, name, content):
    output = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as source, ZipFile(output, "w", ZIP_DEFLATED) as dest:
        for item in source.infolist():
            dest.writestr(item.filename, source.read(item.filename))
        dest.writestr(name, content)
    return output.getvalue()


class XlsxSecurityTests(unittest.TestCase):
    def test_rejects_formula_multisheet_outside_columns_and_bad_zip(self):
        for data in (make_workbook(formula=True), make_workbook(extra_sheet=True),
                     make_workbook(far_cell=True), b"not a zip"):
            with self.subTest(size=len(data)), self.assertRaises(ImportRejected):
                parse_xlsx_import(data)

    def test_rejects_macro_external_link_traversal_and_missing_safe_parser(self):
        data = make_workbook()
        for name in ("xl/vbaProject.bin", "xl/externalLinks/externalLink1.xml", "../escape.xml"):
            with self.subTest(name=name), self.assertRaises(ImportRejected):
                parse_xlsx_import(add_entry(data, name, b"bad"))
        from unittest.mock import patch
        with patch("app.ai_dialer.upload_xlsx.DEFUSEDXML", False), self.assertRaises(ImportRejected):
            parse_xlsx_import(data)

    def test_forged_dimensions_do_not_hide_out_of_limit_cells(self):
        raw = make_workbook()
        output = io.BytesIO()
        with ZipFile(io.BytesIO(raw)) as source, ZipFile(output, "w", ZIP_DEFLATED) as dest:
            for item in source.infolist():
                data = source.read(item.filename)
                if item.filename == "xl/worksheets/sheet1.xml":
                    data = data.replace(b'r="A2"', b'r="A50002"')
                dest.writestr(item.filename, data)
        with self.assertRaises(ImportRejected):
            parse_xlsx_import(output.getvalue())

    def test_empty_header_and_extra_data_rejected(self):
        book = Workbook()
        book.active.append(["phone"])
        book.active.append(["+12025550123", "unexpected"])
        out = io.BytesIO()
        book.save(out)
        book.close()
        with self.assertRaises(ImportRejected):
            parse_xlsx_import(out.getvalue())


if __name__ == "__main__":
    unittest.main()
