from __future__ import annotations

import hashlib
import json
from pathlib import Path
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def test_fake_success_allowlist_is_empty() -> None:
    allowlist = ROOT / "scripts" / "fake_success_allowlist.txt"
    assert allowlist.exists()
    assert allowlist.read_text(encoding="utf-8").strip() == ""
    assert allowlist.stat().st_size == 0


def test_sboms_are_valid_cyclonedx_1_5() -> None:
    expected = {
        "python-backend.cdx.json": 40,
        "node-dashboard.cdx.json": 15,
        "go-services.cdx.json": 10,
        "rust-services.cdx.json": 50,
    }
    for filename, min_components in expected.items():
        path = ROOT / "sbom" / filename
        assert path.exists(), f"Missing SBOM {path}"
        doc = json.loads(path.read_text(encoding="utf-8"))
        assert doc["bomFormat"] == "CycloneDX"
        assert doc["specVersion"] == "1.5"
        assert len(doc.get("components", [])) >= min_components


def test_sales_and_due_diligence_docs_exist_and_obey_truth_rules() -> None:
    required_docs = [
        "LICENSE",
        "NOTICE",
        "SECURITY.md",
        "CHANGELOG.md",
        "THIRD_PARTY_LICENSES.md",
        "docs/QUICKSTART.md",
        "docs/OPS.md",
        "docs/DEMO/SCRIPT.md",
        "docs/api/openapi.json",
        "docs/api/index.html",
        "docs/DUE_DILIGENCE/ARCHITECTURE.md",
        "docs/DUE_DILIGENCE/GIT_HISTORY.md",
        "docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md",
        "docs/DUE_DILIGENCE/README.md",
        "docs/DUE_DILIGENCE/TEST_REPORT.md",
        "docs/SALES/FEATURE_MATRIX_VERIFIED.md",
        "docs/SALES/COMPETITIVE_COMPARISON.md",
        "docs/SALES/LISTING_COPY.md",
        "docs/SALES/PRICING_AND_TIERS.md",
    ]
    for rel in required_docs:
        p = ROOT / rel
        assert p.exists() and p.stat().st_size > 100, f"Missing or empty required file: {rel}"

    # CL-02 deliberately withdrew the exhaustive October parity table. Guard the
    # narrower sourced comparison, not the unsupported claims it replaced.
    import re
    import yaml

    comp = (ROOT / "docs" / "SALES" / "COMPETITIVE_COMPARISON.md").read_text(encoding="utf-8")
    assert "source-scoped comparison" in comp
    assert "**Vendor claims**" in comp
    assert "CL-02-vendor-sources.md" in comp
    assert "not an exhaustive vendor feature audit" in comp
    assert "Matrix #13 is PARTIAL" in comp
    assert "No vendor-parity claim." in comp
    for source in ("S1", "S2", "S3", "S4"):
        assert f"{source}: https://" in comp
    manifest = yaml.safe_load((ROOT / "tests/truth/feature_manifest.yaml").read_text(encoding="utf-8"))
    known_ids = {int(feature["id"]) for feature in manifest["features"]}
    cited_ids = {int(value) for value in re.findall(r"#(\d+)", comp)}
    assert cited_ids <= known_ids
    assert {13, 42, 43} <= cited_ids

    # Verify listing copy excludes the explicitly unproven rows from its traceability table
    listing = (ROOT / "docs" / "SALES" / "LISTING_COPY.md").read_text(encoding="utf-8")
    included = listing.split("## Included capabilities\n", 1)[1].split(
        "## Excluded or partial capabilities", 1
    )[0]
    listed_ids = {int(value) for value in re.findall(r"^- \*\*\[Matrix #(\d+)\]", included, re.M)}
    matrix = (ROOT / "docs/SALES/FEATURE_MATRIX_VERIFIED.md").read_text(encoding="utf-8")
    verified_ids = {
        int(value) for value in re.findall(
            r"^\| (\d+): .*?\| LIVE(?: \(offline\))? \| (?:LIVE_FAKE|LIVE_PROVIDER) \|", matrix, re.M
        )
    }
    assert listed_ids == verified_ids
    assert 38 in listed_ids
    assert listed_ids.isdisjoint({3, 13, 19, 35})

    # Verify known limitations discloses the unproven status classes
    lim = (ROOT / "docs" / "DUE_DILIGENCE" / "KNOWN_LIMITATIONS.md").read_text(encoding="utf-8")
    limitation_statuses = {
        int(fid): status for fid, status in re.findall(
            r"^\| (\d+) \| [^\n]+? \| `?(API_ONLY|PARTIAL|NOT_CONFIGURED|PLANNED)`? \|", lim, re.M
        )
    }
    assert limitation_statuses == {
        int(feature["id"]): feature["status"]
        for feature in manifest["features"] if feature["status"] != "LIVE"
    }

    # Verify git history documents all 6 commits and the NUL-byte incident
    hist = (ROOT / "docs" / "DUE_DILIGENCE" / "GIT_HISTORY.md").read_text(encoding="utf-8")
    assert "bc2803bc821ef06af51fa63ad894c7e541da412c" in hist
    assert "573df5850648234f90ab8f9b6aa4062da30ac8c0" in hist
    assert "dc85c3336f65fea8cc3c976b9c26b185bfa345b3" in hist


# The body builds the pack from scratch when `dist/` is empty: a full tree walk,
# SHA256 of every evidence file, and a `scripts/repo_stats.py` subprocess. Measured
# on a `git archive` export with no `dist/`: 21.85s alone, and over 300s when the same
# export ran it inside the full `make verify-truth` suite on a contended disk (the
# generator itself took 22.2s in that same tree). A budget that a busy machine can
# exceed is a flake generator, not a safety net, so this covers a cold build with room
# for contention; a genuine hang is still caught.
@pytest.mark.timeout(900)
def test_due_diligence_zip_and_sha256sums_verify(tmp_path: Path) -> None:
    import shutil

    root = ROOT
    if not sorted((ROOT / "dist").glob("due-diligence-*.zip")):
        # The generator rewrites docs, SBOMs and licence files in its own tree, so
        # build from a copy: running the tests must not modify the repository.
        root = tmp_path / "repo"
        shutil.copytree(ROOT, root, symlinks=True, ignore=shutil.ignore_patterns(
            ".git", "node_modules", ".next", "dist", "__pycache__", ".venv", "target", ".cache", ".pytest_cache"))
    dist_dir = root / "dist"
    zips = sorted(dist_dir.glob("due-diligence-*.zip"))
    created_on_fly = not zips
    try:
        if created_on_fly:
            # Run generator if dist/ was cleaned
            import subprocess
            import sys

            # --allow-missing: this test proves the pack is well formed and its
            # SHA256SUMS verify, not that every evidence artifact is present. The
            # evidence gate is exercised on its own by
            # tests/truth/test_due_diligence_pack_evidence_gate.py, and a refusal
            # here would be testing the wrong thing badly.
            subprocess.run(
                [sys.executable, str(root / "scripts" / "make_due_diligence_pack.py"), "--allow-missing"],
                cwd=root,
                check=True,
            )
            zips = sorted(dist_dir.glob("due-diligence-*.zip"))

        assert len(zips) >= 1
        zip_path = zips[-1]
        sha_file = dist_dir / "SHA256SUMS"
        assert sha_file.exists()

        lines = [ln.strip() for ln in sha_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(lines) >= 20
        first_digest, first_name = lines[0].split(None, 1)
        assert first_name == zip_path.relative_to(root).as_posix()
        assert first_digest == _sha256(zip_path)
        import subprocess

        subprocess.run(
            ["sha256sum", "-c", sha_file.relative_to(root).as_posix()],
            cwd=root,
            check=True,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace"
        )

        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            assert "SHA256SUMS" in names
            assert "PACK_MANIFEST.json" in names
            assert "docs/SALES/FEATURE_MATRIX_VERIFIED.md" in names
            assert "docs/DUE_DILIGENCE/README.md" in names
            assert "sbom/python-backend.cdx.json" in names
    finally:
        if created_on_fly:
            shutil.rmtree(dist_dir, ignore_errors=True)
