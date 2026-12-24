"""Offline tests for exact declared-gap review records and fail-closed scans."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCANNER = Path(__file__).resolve().parents[2] / "scripts" / "scan_declared_gaps.py"


class DeclaredGapScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "app").mkdir()
        (self.root / "scripts").mkdir()
        (self.root / "docs" / "DUE_DILIGENCE").mkdir(parents=True)
        self.doc = self.root / "docs" / "DUE_DILIGENCE" / "KNOWN_LIMITATIONS.md"
        self.doc.write_text("# Known limitations\n", encoding="utf-8")
        self.allowlist = self.root / "scripts" / "declared_gaps_allowlist.json"
        self.allowlist.write_text('{"schema": 1, "exceptions": []}\n', encoding="utf-8")

    def run_scan(self) -> tuple[int, dict]:
        result = subprocess.run(
            [sys.executable, str(SCANNER), "--root", str(self.root)],
            text=True,
            capture_output=True,
            check=False, encoding="utf-8", errors="replace"
        )
        self.assertEqual(result.stderr, "")
        return result.returncode, json.loads(result.stdout)

    def test_clean_tree_passes(self) -> None:
        (self.root / "app" / "clean.py").write_text("value = 42\n", encoding="utf-8")
        code, result = self.run_scan()
        self.assertEqual(code, 0)
        self.assertTrue(result["complete"])
        self.assertEqual(result["findings_count"], 0)

    def test_all_five_rules_fail_when_unlisted(self) -> None:
        text = (
            'reason = "UNSUPPORTED_CAPABILITY"\n'
            'raise ValueError(status_code=501)\n'
            'code = HTTP_501_NOT_IMPLEMENTED\n'
            'raise NotImplementedError()\n'
            '# feature not implemented\n'
        )
        (self.root / "app" / "gaps.py").write_text(text, encoding="utf-8")
        code, result = self.run_scan()
        self.assertEqual(code, 1)
        self.assertEqual(result["unlisted_count"], 5)
        self.assertEqual(
            {item["rule"] for item in result["findings"]},
            {"unsupported_capability", "status_code_501", "http_501",
             "not_implemented_error", "not_implemented_text"},
        )

    def test_explained_marker_covers_only_that_exact_finding(self) -> None:
        target = self.root / "app" / "api.py"
        target.write_text("status_code=501\n", encoding="utf-8")
        code, first = self.run_scan()
        self.assertEqual(code, 1)
        identifier = first["findings"][0]["id"]
        self.doc.write_text(
            f"<!-- declared-gap:{identifier} --> This endpoint is unavailable.\n",
            encoding="utf-8",
        )
        code, result = self.run_scan()
        self.assertEqual(code, 0)
        self.assertEqual(result["findings"][0]["disposition"], "documented")
        target.write_text("status_code=501\nstatus_code = 501\n", encoding="utf-8")
        code, result = self.run_scan()
        self.assertEqual(code, 1)
        self.assertEqual(result["unlisted_count"], 1)

    def test_moving_finding_requires_new_review(self) -> None:
        target = self.root / "app" / "api.py"
        target.write_text("status_code=501\n", encoding="utf-8")
        _, result = self.run_scan()
        identifier = result["findings"][0]["id"]
        self.doc.write_text(f"<!-- declared-gap:{identifier} --> Reviewed.\n", encoding="utf-8")
        target.write_text("\nstatus_code=501\n", encoding="utf-8")
        code, result = self.run_scan()
        self.assertEqual(code, 1)
        self.assertNotEqual(result["findings"][0]["id"], identifier)

    def test_explicit_allowlist_and_bad_entries(self) -> None:
        (self.root / "app" / "api.py").write_text("status_code=501\n", encoding="utf-8")
        _, result = self.run_scan()
        identifier = result["findings"][0]["id"]
        self.allowlist.write_text(json.dumps({
            "schema": 1,
            "exceptions": [{"id": identifier, "reason": "Reviewed exception"}],
        }), encoding="utf-8")
        code, result = self.run_scan()
        self.assertEqual(code, 0)
        self.assertEqual(result["findings"][0]["disposition"], "allowlisted")
        self.allowlist.write_text(json.dumps({
            "schema": 1,
            "exceptions": [{"id": identifier, "reason": " "}],
        }), encoding="utf-8")
        code, result = self.run_scan()
        self.assertEqual(code, 2)
        self.assertFalse(result["complete"])

    def test_missing_doc_bad_marker_and_missing_allowlist_fail_closed(self) -> None:
        self.doc.unlink()
        self.assertEqual(self.run_scan()[0], 2)
        self.doc.write_text("<!-- declared-gap:broken --> Explanation\n", encoding="utf-8")
        self.assertEqual(self.run_scan()[0], 2)
        self.doc.write_text("# No markers\n", encoding="utf-8")
        self.allowlist.unlink()
        self.assertEqual(self.run_scan()[0], 2)

    def test_marker_without_explanation_fails_closed(self) -> None:
        self.doc.write_text(f"<!-- declared-gap:{'a' * 64} -->\n", encoding="utf-8")
        code, result = self.run_scan()
        self.assertEqual(code, 2)
        self.assertIn("missing explanation", result["error"])

    def test_unreadable_encoding_and_symlink_fail_closed(self) -> None:
        bad = self.root / "app" / "bad.py"
        bad.write_bytes(b"\xff")
        code, result = self.run_scan()
        self.assertEqual(code, 2)
        self.assertFalse(result["complete"])
        bad.unlink()
        outside = self.root / "outside.py"
        outside.write_text("value=1\n", encoding="utf-8")
        try:
            (self.root / "app" / "link.py").symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"cannot create symlinks here: {exc}")
        self.assertEqual(self.run_scan()[0], 2)

    def test_rejects_extra_allowlist_fields_and_duplicate_ids(self) -> None:
        identifier = "a" * 64
        entry = {"id": identifier, "reason": "Reviewed"}
        self.allowlist.write_text(json.dumps({
            "schema": 1, "exceptions": [entry, entry],
        }), encoding="utf-8")
        self.assertEqual(self.run_scan()[0], 2)
        self.allowlist.write_text(json.dumps({
            "schema": 1, "exceptions": [], "ignored": True,
        }), encoding="utf-8")
        self.assertEqual(self.run_scan()[0], 2)


if __name__ == "__main__":
    unittest.main()
