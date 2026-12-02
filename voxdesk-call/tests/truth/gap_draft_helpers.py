"""Small synthetic repository fixtures for declared-gap draft tests."""
from pathlib import Path


def setup_gap_root(root: Path, source: str = "value = 1\n") -> None:
    (root / "app").mkdir(parents=True)
    (root / "scripts").mkdir(parents=True)
    (root / "docs/DUE_DILIGENCE").mkdir(parents=True)
    (root / "app/example.py").write_text(source, encoding="utf-8")
    (root / "scripts/declared_gaps_allowlist.json").write_text('{"schema": 1, "exceptions": []}\n', encoding="utf-8")
    (root / "docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md").write_text("# Limitations\n", encoding="utf-8")


def gap_doc(root: Path) -> Path:
    return root / "docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md"
