"""Recorded matrix counts must not turn offline evidence into live claims."""

from pathlib import Path
import json

import pytest

from scripts.repo_stats import matrix_status_counts, _sync_pricing_snapshot
from scripts.make_due_diligence_pack import _parse_verified_matrix, generate_listing_copy


def test_count_offline_and_proven_status_separately(tmp_path):
    matrix = tmp_path / "matrix.md"
    matrix.write_text(
        "| 1: one | LIVE (offline) |\n| 2: two | LIVE |\n| 3: three | LIVE_PROVEN |\n| 4: four | API_ONLY |\n", encoding="utf-8"
    )
    assert matrix_status_counts(matrix) == {
        "API_ONLY": 1,
        "LIVE": 1,
        "LIVE (offline)": 1,
        "LIVE_PROVEN": 1,
    }


def test_unrecognized_status_and_duplicate_ids_fail_closed(tmp_path):
    matrix = tmp_path / "matrix.md"
    matrix.write_text("| 1: one | MAYBE_LIVE |\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown or malformed"):
        matrix_status_counts(matrix)
    matrix.write_text("| 1: one | LIVE |\n| 1: duplicate | API_ONLY |\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        matrix_status_counts(matrix)


def test_pricing_snapshot_labels_offline_and_counts_without_promotion(tmp_path):
    target = tmp_path / "docs/SALES/PRICING_AND_TIERS.md"
    target.parent.mkdir(parents=True)
    target.write_text(
        "<!-- >>> voxdesk:repo-stats >>> -->\nold\n<!-- <<< voxdesk:repo-stats <<< -->\n", encoding="utf-8"
    )
    _sync_pricing_snapshot(
        tmp_path,
        {
            "source_files": 1,
            "source_physical_lines": 2,
            "registered_routes": 3,
            "collected_pytest_nodes": 4,
            "junit_passed_tests": 5,
            "alembic_head": "0096_example",
            "feature_matrix": {
                "LIVE": 0,
                "LIVE (offline)": 1,
                "LIVE_PROVEN": 0,
                "API_ONLY": 0,
                "NOT_CONFIGURED": 0,
                "PLANNED": 0,
                "total": 1,
            },
        },
    )
    text = target.read_text(encoding="utf-8")
    assert "`0` `LIVE`, `1` `LIVE (offline)`" in text
    assert "not live-provider proof" in text


def test_listing_never_includes_offline_as_live_or_claims_webrtc(tmp_path):
    docs = tmp_path / "docs/SALES"
    docs.mkdir(parents=True)
    (docs / "FEATURE_MATRIX_VERIFIED.md").write_text(
        "| Feature | Test status | Evidence tier | Provider evidence | Evidence | Last verified date |\n"
        "| 1: Latency | LIVE (offline) | LIVE_FAKE | N/A | fixture | 2026-11-27 |\n", encoding="utf-8"
    )
    rows = _parse_verified_matrix(tmp_path)
    generate_listing_copy(
        tmp_path, rows, {"migration_head": "0096_example", "table_count": "unknown"}
    )
    text = (docs / "LISTING_COPY.md").read_text(encoding="utf-8")
    assert "**Included `LIVE` Capabilities**: `0`" in text
    assert "(`LIVE (offline)`)" in text
    assert "WebRTC SDKs" not in text
    assert "not database parity proof" in text


def test_checked_in_stats_are_explicitly_scoped_to_recorded_matrix():
    root = Path(__file__).resolve().parents[1]
    stats = json.loads((root / "docs/STATS.json").read_text(encoding="utf-8"))
    counts = matrix_status_counts(root / "docs/SALES/FEATURE_MATRIX_VERIFIED.md")
    assert stats["feature_matrix"]["total"] == sum(counts.values())
    for key in ("LIVE", "LIVE (offline)", "LIVE_PROVEN", "API_ONLY", "NOT_CONFIGURED", "PLANNED"):
        assert stats["feature_matrix"][key] == counts.get(key, 0)
    assert "snapshot" in stats["matrix_counts_note"]
