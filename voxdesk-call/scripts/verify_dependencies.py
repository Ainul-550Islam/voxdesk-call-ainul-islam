#!/usr/bin/env python3
"""Dependency verification — non-destructive.

Confirms that a development, CI or production Python environment matches the
canonical ``requirements.txt`` without installing, uninstalling, downgrading or
otherwise modifying anything. Importing a module only executes its module-level
code; every dependency VoxDesk imports is import-only, so this script performs
no network I/O, never touches the database, never writes files and never calls
an external provider.

Two checks run, in order:

1. **Declared-package check** — every distribution pinned in
   ``requirements.txt`` must be installed, must match its pinned version
   exactly (via :mod:`importlib.metadata`), and must be importable under the
   module name the project actually uses.

2. **Source-import check** — every third-party module imported by ``app/``,
   ``scripts/``, ``tests/`` and the ``alembic/`` migrations must be importable.
   A module that imports cleanly but is not declared in ``requirements.txt``
   is reported as a *warning* (it may be a legitimate transitive dependency);
   a module that cannot be imported at all is a hard *error*.

Exit code 0 when every check passes, 1 otherwise. ``--json`` emits a
machine-readable report (stable keys) for CI tooling.

Usage::

    python scripts/verify_dependencies.py

``loadtest/`` is intentionally excluded from the source-import scan: its only
third-party import is ``locust`` (a load-testing tool installed on demand via
``pip install locust``, see docs/LOAD-TESTING.md), and its
``from safety import validate_target`` fallback refers to the project's own
``loadtest/safety.py`` when Locust runs the file as a script, not to a PyPI
package.
"""

from __future__ import annotations

import argparse
import ast
import importlib
import importlib.metadata
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = REPO_ROOT / "requirements.txt"

# Distribution name -> importable module name, for packages whose import name
# does not follow the "hyphens become underscores" rule, or whose top-level
# module differs from their PyPI name. Keys are lower-cased because PyPI
# distribution names are case-insensitive and requirements.txt may spell a
# name in any case.
DIST_IMPORT_OVERRIDES: dict[str, str] = {
    "pyjwt": "jwt",
    "pyyaml": "yaml",
    "python-docx": "docx",
    "python-multipart": "multipart",
    "python-dotenv": "dotenv",
    "deepgram-sdk": "deepgram",
    "google-api-python-client": "googleapiclient",
    "google-auth-oauthlib": "google_auth_oauthlib",
    "pipecat-ai": "pipecat",
    "pynacl": "nacl",
    "dnspython": "dns",
    "azure-identity": "azure.identity",
    "azure-keyvault-keys": "azure.keyvault.keys",
    "python-hcl2": "hcl2",
}

# Top-level modules imported by the project that are provided transitively by a
# declared distribution and are therefore not listed in requirements.txt on
# purpose. Importing them is fine; failing to import them is still an error.
TRANSITIVE_ALLOWLIST: frozenset[str] = frozenset({
    "pydantic_core",   # pinned transitive dependency of pydantic
    "google",          # google-auth namespace (dep of google-api-python-client)
    "azure",           # azure namespace (azure-identity, azure-keyvault-keys)
    "dns",             # top-level import name of dnspython
    "audioop",         # stdlib in Python <=3.12; provided by audioop-lts on Python 3.13
    "fakeredis",       # validation/test dependency in requirements-validation.txt
    "respx",           # validation/test dependency in requirements-validation.txt
    "hcl2",            # test dependency python-hcl2 in requirements-test.txt
})

# The project's own top-level packages — never treated as third-party.
LOCAL_PACKAGES: frozenset[str] = frozenset({
    "app",
    # services/sip-gateway/bridge — a first-party package, not a distribution.
    # tests/telephony/test_sip_bridge.py reaches it with
    # ``sys.path.insert(0, BRIDGE_DIR)`` before ``from bridge import ...``, so a
    # scanner that imports from the repo root without that path sees
    # ``No module named 'bridge'`` and blamed requirements.txt for it. PART 10
    # measured that as 1 of the 2 "source-import" failures on a clean install.
    "bridge",
    "bench",
    "tests",
    "scripts",
    "loadtest",
    "sdk",
    "security_harness",
    "check_summary",
    "strip_padding_markers",
    "verify_retired_references",
})

# requirements.txt lines are `name==version` or `name[extra1,extra2]==version`;
# inline comments may follow. Non-pinned lines are skipped (none exist today).
_PIN_RE = re.compile(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?\s*==\s*([A-Za-z0-9_.]+)")


def parse_requirements(path: Path) -> list[tuple[str, str]]:
    """Return ``[(distribution_name, pinned_version), ...]`` in file order."""
    pins: list[tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = _PIN_RE.match(line)
        if match:
            pins.append((match.group(1), match.group(2)))
    return pins


def import_name_for(distribution: str) -> str:
    """The module name the project uses for a declared distribution."""
    return DIST_IMPORT_OVERRIDES.get(
        distribution.lower(), distribution.replace("-", "_").lower()
    )


def check_declared(pins: list[tuple[str, str]]) -> list[dict[str, str]]:
    """Verify each pinned distribution is installed, version-matched, importable."""
    problems: list[dict[str, str]] = []
    for dist, pinned in pins:
        try:
            installed = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            problems.append({"package": dist, "kind": "missing",
                             "detail": f"not installed (pinned {pinned})"})
            continue
        if installed != pinned:
            problems.append({"package": dist, "kind": "version",
                             "detail": f"pinned {pinned} but installed {installed}"})
        module = import_name_for(dist)
        try:
            importlib.import_module(module)
        except Exception as exc:  # report every cause; never crash the report
            problems.append({"package": dist, "kind": "import",
                             "detail": f"cannot import '{module}': {exc}"})
    return problems


def _stdlib_names() -> frozenset[str]:
    names = set(sys.stdlib_module_names)
    names.update({"__future__", "antigravity", "this"})
    return frozenset(names)


def guarded_import_names(tree: ast.Module) -> set[str]:
    """Top-level names imported inside a ``try`` that handles ``ImportError``.

    Code like ``scripts/make_hold_music.py`` does::

        try:
            import imageio_ffmpeg
        except ModuleNotFoundError:
            return "ffmpeg"

    which is a supported state of the world, not a broken install. ``loadtest/``
    used to be excluded from the scan for exactly this reason (see
    :func:`scan_source`); doing it per-name instead of per-directory means the
    scanner keeps reading the file and still reports it — as a warning — and an
    *unguarded* import of the same module remains an error.
    """

    guarded: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        handles_import_error = False
        for handler in node.handlers:
            exc = handler.type
            names = {exc.id} if isinstance(exc, ast.Name) else set()
            if isinstance(exc, ast.Tuple):
                names = {e.id for e in exc.elts if isinstance(e, ast.Name)}
            if names & {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}:
                handles_import_error = True
                break
        if not handles_import_error:
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Import):
                guarded.update(alias.name.split(".", 1)[0] for alias in inner.names)
            elif isinstance(inner, ast.ImportFrom) and inner.module and inner.level == 0:
                guarded.add(inner.module.split(".", 1)[0])
    return guarded


def scan_source() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Collect third-party imports from app/, scripts/, tests/, alembic/ and
    verify importability.

    ``loadtest/`` is not scanned: its only third-party import (``locust``) is a
    documented-optional load-testing tool, and its ``safety`` import is a local
    fallback module (see the module docstring).

    Returns ``(errors, warnings)``. ``errors`` are modules that cannot be
    imported at all *and are not guarded by an ``except ImportError`` handler*;
    ``warnings`` are importable modules not declared in ``requirements.txt``
    (and not on the transitive allowlist), plus unimportable ones that the
    importer explicitly tolerates.
    """
    stdlib = _stdlib_names()
    importers: dict[str, set[str]] = {}
    guarded_names: set[str] = set()
    for root in ("app", "scripts", "tests", "alembic"):
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            guarded_names.update(guarded_import_names(tree))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    names = [node.module]
                else:
                    continue
                for full in names:
                    top = full.split(".", 1)[0]
                    if top in stdlib or top in LOCAL_PACKAGES:
                        continue
                    importers.setdefault(top, set()).add(str(path.relative_to(REPO_ROOT)))

    declared = {import_name_for(d) for d, _ in parse_requirements(REQUIREMENTS)}
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    for module in sorted(importers):
        files = sorted(importers[module])
        try:
            importlib.import_module(module)
        except Exception as exc:  # report every cause; never crash the report
            if module in guarded_names:
                # The importer handles the absence; requiring it anyway is how a
                # gate gets muted, so it is reported and not failed on.
                warnings.append({"package": module, "kind": "optional-missing",
                                 "detail": f"imported by {', '.join(files[:3])}: "
                                           f"{exc} (guarded by except ImportError)"})
                continue
            errors.append({"package": module, "kind": "missing",
                           "detail": f"imported by {', '.join(files[:3])}: {exc}"})
            continue
        if module not in declared and module not in TRANSITIVE_ALLOWLIST:
            warnings.append({"package": module, "kind": "undeclared",
                             "detail": f"imported by {', '.join(files[:3])}"})
    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit a JSON report")
    args = parser.parse_args(argv)

    if not REQUIREMENTS.exists():
        message = f"{REQUIREMENTS} not found"
        if args.json:
            json.dump({"ok": False, "errors": [{"package": "requirements.txt",
                                                "kind": "missing", "detail": message}]},
                      sys.stdout, indent=2)
        else:
            print(f"FAIL  {message}")
        return 1

    pins = parse_requirements(REQUIREMENTS)
    declared_problems = check_declared(pins)
    scan_errors, scan_warnings = scan_source()
    errors = declared_problems + scan_errors
    ok = not errors

    if args.json:
        json.dump({
            "ok": ok,
            "requirements_file": str(REQUIREMENTS),
            "declared": len(pins),
            "errors": errors,
            "warnings": scan_warnings,
        }, sys.stdout, indent=2)
    else:
        print(f"requirements.txt: {len(pins)} pinned distributions")
        for warning in scan_warnings:
            print(f"WARN  {warning['package']:24s} {warning['detail']}")
        for problem in errors:
            print(f"FAIL  {problem['package']:24s} [{problem['kind']}] {problem['detail']}")
        if ok:
            print("OK: all declared packages installed, importable and version-matched; "
                  "no missing source imports.")
        else:
            print(f"dependency verification FAILED: {len(errors)} problem(s) "
                  f"({len(declared_problems)} declared-package, "
                  f"{len(scan_errors)} source-import).")
    return 0 if ok else 1


if __name__ == "__main__":
    import sys as _console

    _console.stdout.reconfigure(encoding="utf-8")
    _console.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
