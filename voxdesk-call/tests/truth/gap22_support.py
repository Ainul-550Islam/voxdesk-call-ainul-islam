"""Isolated scanner fixture with an empty review registry."""
import json
from pathlib import Path
from scripts import scan_declared_gaps as scanner


def tree(root: Path, source: str = "") -> tuple[Path, Path, Path]:
    app = root / "app"
    docs = root / "docs/DUE_DILIGENCE"
    scripts = root / "scripts"
    for folder in (app, docs, scripts):
        folder.mkdir(parents=True)
    (app / "sample.py").write_text(source, encoding="utf-8")
    doc = docs / "KNOWN_LIMITATIONS.md"
    doc.write_text("# Limitations\n", encoding="utf-8")
    allow = scripts / "declared_gaps_allowlist.json"
    allow.write_text(json.dumps({"schema": 1, "exceptions": []}), encoding="utf-8")
    return app, doc, allow


def report(root: Path, doc: Path, allow: Path):
    return scanner.collect_report(root, doc, allow)


def review(doc: Path, item: dict, explanation: str = "Specific reviewed limitation") -> None:
    with doc.open("a", encoding="utf-8") as stream:
        stream.write(f"- <!-- declared-gap:{item['id']} --> {explanation}\n")
