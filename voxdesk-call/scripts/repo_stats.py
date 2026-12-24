"""Measure source, live route registration, pytest collection, and JUnit results.

``python scripts/repo_stats.py`` prints the measured statistics JSON.
``python scripts/repo_stats.py --write-readme`` writes both ``docs/STATS.json``
(the single source of truth for repository numbers across ``README.md``,
``docs/SALES/PRICING_AND_TIERS.md``, and ``docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md``)
and ``README.md``.
``python scripts/repo_stats.py --write-stats`` writes ``docs/STATS.json`` only.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.pytest_collection_stats import measure_collected_pytest_nodes  # noqa: E402

SOURCE_ROOTS = ('app', 'services', 'dashboard-next', 'sdk')
SOURCE_SUFFIXES = {'.py', '.ts', '.tsx', '.js', '.rs', '.go', '.cpp', '.h', '.hpp'}
SOURCE_SKIP_PARTS = {'node_modules', 'target', 'build', 'dist', 'vendor', '__pycache__', '.next'}

STATS_PATH = ROOT / 'docs' / 'STATS.json'
MATRIX_PATH = ROOT / 'docs' / 'SALES' / 'FEATURE_MATRIX_VERIFIED.md'
MATRIX_ROW = re.compile(r'^\|\s*(\d+):\s+(.+?)\s*\|\s*(LIVE \(offline\)|LIVE_PROVEN|LIVE|API_ONLY|PLANNED|NOT_CONFIGURED|PARTIAL)\s*\|')

JUNIT_PATHS: tuple[tuple[str, str], ...] = (
    ('feature_evidence', 'evidence/junit/feature_evidence.xml'),
    ('batch07_platform', 'evidence/batch07/batch07-platform-junit.xml'),
    ('batch07_truth', 'evidence/batch07/batch07-truth-junit.xml'),
    ('batch07_live', 'evidence/batch07/batch07-live-junit.xml'),
)


def _source_files(root: Path = ROOT) -> list[Path]:
    """Find source files while pruning dependencies and generated build trees."""
    source: list[Path] = []
    for directory in SOURCE_ROOTS:
        base = root / directory
        if not base.is_dir():
            continue
        for current, child_dirs, filenames in os.walk(base):
            child_dirs[:] = sorted(name for name in child_dirs if name not in SOURCE_SKIP_PARTS)
            for filename in filenames:
                path = Path(current) / filename
                if path.suffix in SOURCE_SUFFIXES:
                    source.append(path)
    return source


def _parse_junit_file(path: Path) -> dict[str, int]:
    totals = {'tests': 0, 'passed': 0, 'failures': 0, 'errors': 0, 'skipped': 0}
    if not path.is_file():
        return totals
    try:
        tree = ET.parse(path)
    except ET.ParseError:
        return totals
    root_elem = tree.getroot()
    suites = [root_elem] if root_elem.tag == 'testsuite' else list(root_elem.findall('.//testsuite'))
    for suite in suites:
        tests = int(suite.attrib.get('tests', 0))
        failures = int(suite.attrib.get('failures', 0))
        errors = int(suite.attrib.get('errors', 0))
        skipped = int(suite.attrib.get('skipped', 0))
        totals['tests'] += tests
        totals['failures'] += failures
        totals['errors'] += errors
        totals['skipped'] += skipped
        totals['passed'] += max(0, tests - failures - errors - skipped)
    return totals


def measure_junit_passed(root: Path = ROOT) -> dict[str, object]:
    suites: dict[str, dict[str, int]] = {}
    total_passed = 0
    total_failed = 0
    total_skipped = 0
    for key, rel in JUNIT_PATHS:
        parsed = _parse_junit_file(root / rel)
        suites[key] = parsed
        total_passed += parsed['passed']
        total_failed += parsed['failures'] + parsed['errors']
        total_skipped += parsed['skipped']
    return {
        'passed_tests': total_passed,
        'failed_tests': total_failed,
        'skipped_tests': total_skipped,
        'suites': suites,
    }


def _measure_alembic_head(root: Path = ROOT) -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(root / 'alembic.ini'))
    cfg.set_main_option('script_location', str(root / 'alembic'))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    if len(heads) != 1:
        raise RuntimeError(f'expected single Alembic head, got {heads!r}')
    return heads[0]


def measure(root: Path = ROOT) -> dict[str, object]:
    source = _source_files(root)
    collected_pytest_nodes = measure_collected_pytest_nodes(root)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        from app.main import app
    return {
        'source_files': len(source),
        'source_physical_lines': sum(
            len(path.read_text(encoding='utf-8', errors='replace').splitlines()) for path in source
        ),
        'registered_routes': len(app.routes),
        'collected_pytest_nodes': collected_pytest_nodes,
        'passed_tests': 'not measured by collection',
    }


def matrix_status_counts(path: Path = MATRIX_PATH) -> dict[str, int]:
    """Count feature statuses straight out of the generated matrix."""
    if not path.exists():
        return {}
    counts: Counter[str] = Counter()
    seen: set[str] = set()
    candidate = re.compile(r'^\|\s*(\d+):\s+(.+?)\s*\|')
    for line in path.read_text(encoding='utf-8').splitlines():
        if not candidate.match(line):
            continue
        match = MATRIX_ROW.match(line)
        if match is None:
            raise ValueError('feature matrix contains an unknown or malformed status')
        feature_id = match.group(1)
        if feature_id in seen:
            raise ValueError(f'duplicate feature matrix id: {feature_id}')
        seen.add(feature_id)
        counts[match.group(3)] += 1
    return dict(sorted(counts.items()))


def _gate_statuses(root: Path, junit_info: dict[str, object], matrix_counts: dict[str, int]) -> dict[str, str]:
    """Do not infer whole-gate passes from partial or historical artifacts.

    G0 is granted only from a fresh, source-matching complete truth-gate record
    with rechecked evidence hashes. G1–G9 remain NOT_RUN until their full gate
    contracts and producers exist. Hashes provide integrity, not attestation.
    Arguments remain for API compatibility.
    """
    del junit_info, matrix_counts
    statuses = {f'G{number}': 'NOT_RUN' for number in range(10)}
    try:
        from scripts.run_gates import current_failed_g0_record, valid_g0_record
    except ModuleNotFoundError:
        # The gate producer is not part of this checkout, so nothing can be granted.
        return statuses
    if valid_g0_record(root):
        statuses['G0'] = 'VERIFIED'
    elif current_failed_g0_record(root):
        statuses['G0'] = 'FAILED'
    return statuses


def measurement_provenance(root: Path) -> dict[str, object]:
    files = []
    for directory in (*SOURCE_ROOTS, 'tests', 'scripts'):
        for path in (root / directory).rglob('*'):
            if (path.is_file() and path.suffix in SOURCE_SUFFIXES | {'.yaml', '.yml', '.sh'}
                    and not set(path.relative_to(root).parts) & SOURCE_SKIP_PARTS):
                files.append(path)
    files += [root / p for p in ('Makefile', 'pytest.ini', 'requirements.txt', 'requirements-test.txt') if (root / p).is_file()]
    digest = hashlib.sha256()
    for path in sorted(set(files)):
        digest.update(str(path.relative_to(root)).encode() + b'\0' + hashlib.sha256(path.read_bytes()).digest())
    artifacts = {}
    for _, rel in JUNIT_PATHS:
        path = root / rel
        if not path.is_file():
            continue
        tree = ET.parse(path).getroot()
        artifacts[rel] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                          'suite_timestamps': sorted({suite.get('timestamp', 'unknown') for suite in tree.iter('testsuite')}),
                          'scope': 'artifact execution totals; not a deduplicated fresh full-suite result'}
    return {
        'source_inputs_sha256': digest.hexdigest(),
        'source_input_files': len(set(files)),
        'methods': {
            'source_files': 'File count under app, services, dashboard-next, sdk; SOURCE_SUFFIXES only; generated/vendor/build directories pruned.',
            'source_physical_lines': 'splitlines() count over the exact same source-file set, not logical LOC.',
            'registered_routes': 'len(app.main.app.routes), including mounts, WebSockets and duplicate registrations; not static decorators or unique HTTP paths.',
            'collected_pytest_nodes': 'Successful full pytest --collect-only via scripts.pytest_collection_stats; fingerprinted cache; collection is not execution.',
            'junit_totals': 'Sum of testsuite counters in each named JUNIT_PATHS artifact; separate timestamps and hashes below; may repeat tests across runs.',
            'alembic_head': 'Alembic ScriptDirectory.get_heads(); exactly one required.',
            'feature_matrix': 'Status-column counts in generated FEATURE_MATRIX_VERIFIED.md; internal LIVE means fake-provider test status, not provider proof.',
            'gates': 'NOT_RUN until a complete gate execution is separately substantiated; artifact existence alone never grants a gate pass.',
        },
        'artifacts': artifacts,
    }


def build_stats_document(
    root: Path = ROOT,
    measured: dict[str, object] | None = None,
) -> dict[str, object]:
    stats = measure(root) if measured is None else dict(measured)
    junit_info = measure_junit_passed(root)
    matrix_counts = matrix_status_counts(root / 'docs' / 'SALES' / 'FEATURE_MATRIX_VERIFIED.md')
    total_features = sum(matrix_counts.values())
    existing_date = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    return {
        'schema': 'voxdesk.repo_stats/v1',
        'generated_date': existing_date,
        'provenance': measurement_provenance(root),
        'source_files': int(stats['source_files']),
        'source_physical_lines': int(stats['source_physical_lines']),
        'registered_routes': int(stats['registered_routes']),
        'collected_pytest_nodes': int(stats['collected_pytest_nodes']),
        'junit_passed_tests': int(junit_info['passed_tests']),
        'junit_failed_tests': int(junit_info['failed_tests']),
        'junit_skipped_tests': int(junit_info['skipped_tests']),
        'junit_suites': junit_info['suites'],
        'junit_provenance_note': (
            'Counts are parsed from existing JUnit artifacts, which may be historical; '
            'regenerating repository statistics does not rerun or attest those tests.'
        ),
        'alembic_head': _measure_alembic_head(root),
        'feature_matrix': {
            'total': total_features,
            'LIVE': int(matrix_counts.get('LIVE', 0)),
            'LIVE (offline)': int(matrix_counts.get('LIVE (offline)', 0)),
            'LIVE_PROVEN': int(matrix_counts.get('LIVE_PROVEN', 0)),
            'API_ONLY': int(matrix_counts.get('API_ONLY', 0)),
            'NOT_CONFIGURED': int(matrix_counts.get('NOT_CONFIGURED', 0)),
            'PLANNED': int(matrix_counts.get('PLANNED', 0)),
            'PARTIAL': int(matrix_counts.get('PARTIAL', 0)),
        },
        'gates': _gate_statuses(root, junit_info, matrix_counts),
        'matrix_counts_note': (
            f'Counts read from FEATURE_MATRIX_VERIFIED.md as a dated snapshot (reference date {existing_date}); '
            'no provider proof or full gate pass inferred.'
        ),
    }


def write_stats_json(root: Path = ROOT, measured: dict[str, object] | None = None) -> dict[str, object]:
    doc = build_stats_document(root, measured=measured)
    out = root / 'docs' / 'STATS.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
    return doc


def refresh_alembic_head_only(root: Path = ROOT) -> dict[str, object]:
    """Refresh just the measured migration head without inventing new counts.

    Other statistics remain explicitly historical, because route and pytest
    collection measurements require the full runtime. Reset all gate statuses
    to NOT_RUN: a head-only scan is not a complete gate execution. Preserve the
    previous last_truth_run as historical information, not as a current pass.
    """
    stats_path = root / 'docs' / 'STATS.json'
    doc = json.loads(stats_path.read_text(encoding='utf-8'))
    if not isinstance(doc, dict) or doc.get('schema') != 'voxdesk.repo_stats/v1':
        raise ValueError('invalid or unsupported STATS.json')
    doc['alembic_head'] = _measure_alembic_head(root)
    doc['gates'] = _gate_statuses(root, {}, {})
    doc['alembic_head_measured_utc'] = datetime.now(timezone.utc).isoformat()
    doc['partial_refresh_note'] = (
        'Only the Alembic head was re-measured; source, routes, tests and JUnit '
        'statistics retain their original generated_date. Gate passes require new complete runs.'
    )
    stats_path.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
    return doc


def refresh_final_status(root: Path = ROOT) -> None:
    """Render a conservative status from the current measured statistics."""
    doc = json.loads((root / 'docs' / 'STATS.json').read_text(encoding='utf-8'))
    gates = doc.get('gates', {})
    lines = [
        '# VoxDesk — Current Status', '',
        'This file is generated from `docs/STATS.json` by `scripts/repo_stats.py`.',
        'The statistics may be historical after a head-only refresh; consult the',
        '`generated_date`, `alembic_head_measured_utc`, and `partial_refresh_note`',
        'fields. No real-provider or sell-gate pass is implied by a count.', '',
        f"- Measured Alembic head: `{doc.get('alembic_head', 'unknown')}`",
        f"- Original statistics date: `{doc.get('generated_date', 'unknown')}`",
        f"- Recorded JUnit passed executions: `{doc.get('junit_passed_tests', 'unknown')}`",
        f"- Collected pytest nodes: `{doc.get('collected_pytest_nodes', 'unknown')}`",
        '', '## Gate status', '', '| Gate | Status |', '|---|---|',
    ]
    for number in range(10):
        gate = f'G{number}'
        lines.append(f"| {gate} | {gates.get(gate, 'NOT_RUN')} |")
    lines.extend(['', 'See `docs/PART19_SCHEMA_DRIFT.md` for the current migration',
                  'comparison and `docs/EVIDENCE_STATUS.md` for provider evidence.', ''])
    (root / 'FINAL_STATUS.md').write_text('\n'.join(lines), encoding='utf-8')


def _status_table(counts: dict[str, int]) -> str:
    total = sum(counts.values())
    if not total:
        return '_No feature matrix has been generated yet. Run_ `python scripts/generate_feature_matrix.py`.'
    lines = ['| Status | Features | Meaning |', '|---|---|---|']
    meanings = {
        'LIVE_PROVEN': 'proven against a real provider account; evidence in `evidence/live/`',
        'LIVE': 'LIVE_FAKE = tested with fake providers; execution artifact: `evidence/junit/feature_evidence.xml`',
        'API_ONLY': 'implemented and routed, not exercised end to end',
        'NOT_CONFIGURED': 'correctly refuses to operate until the buyer supplies credentials',
        'PLANNED': 'not implemented',
        'PARTIAL': 'only part implemented; conference hold music and three-way bridging unsupported',
    }
    for status, count in sorted(counts.items(), key=lambda item: -item[1]):
        lines.append(f'| {"LIVE_FAKE" if status == "LIVE" else status} | {count} | {meanings.get(status, "")} |')
    lines.append(f'| **Total** | **{total}** | |')
    return '\n'.join(lines)


README_TEMPLATE = """# VoxDesk

Multi-tenant AI voice-agent platform: inbound and outbound telephony, a
conversation-flow builder, RAG knowledge bases, CRM/helpdesk write-back, and a
React operator console, behind a single FastAPI application.

The status of every capability is generated, not asserted: see
[docs/SALES/FEATURE_MATRIX_VERIFIED.md](docs/SALES/FEATURE_MATRIX_VERIFIED.md)
and [docs/STATS.json](docs/STATS.json).

## Architecture

```mermaid
flowchart TB
    subgraph Edge
        Caddy["Caddy (TLS, HSTS, security headers)"]
    end
    subgraph Carriers
        Twilio[Twilio]
        Telnyx[Telnyx]
        Vonage[Vonage]
        SIP[SIP gateway / Go]
    end
    subgraph App["FastAPI application"]
        API["REST API ({registered_routes} routes)"]
        WS["Web call / media WebSocket"]
        Wh[Webhook signature verification]
    end
    subgraph Agents
        Pipe["Pipecat pipeline (Python)"]
        RT["Realtime gateway (Go)"]
        Tools["HTTP / MCP tools"]
    end
    subgraph Data
        PG[("PostgreSQL 16")]
        Redis[("Redis")]
        Vec[("pgvector / knowledge store")]
        KMS[["KMS envelope encryption"]]
    end
    subgraph Front
        Dash["React console (Vite)"]
        Next["Next.js console"]
        Widget["Web-call widget / SDK"]
    end

    Twilio -->|signed webhook| Wh
    Telnyx -->|signed webhook| Wh
    Vonage -->|signed webhook| Wh
    SIP -->|RTP| RT
    Caddy --> API
    Caddy --> Dash
    Caddy --> Next
    Widget --> WS
    WS --> Pipe
    API --> PG
    API --> Redis
    API --> Vec
    API --> KMS
    Pipe --> Tools
    Pipe --> RT
    RT --> Twilio
    RT --> Telnyx
    Dash --> API
    Next --> API
```

## Measured repository statistics

Generated by `python scripts/repo_stats.py --write-readme` (also persisted to
`docs/STATS.json`). Physical source lines exclude generated/vendor/build trees;
collected tests are not passed tests. Counting methods and artifact dates/hashes live in
`docs/STATS.json`; current execution status is generated in [docs/REPO_STATUS.md](docs/REPO_STATUS.md).

```json
{stats_json}
```

## Feature status at a glance

Read from the generated matrix, never typed by hand. Regenerate with
`python scripts/generate_feature_matrix.py`.

{status_table}

## Quickstart

```sh
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-test.txt
cp .env.example .env          # then fill in real secrets; the app refuses weak ones
make up                       # full local stack; the API applies migrations
docker compose exec -T api python -m scripts.create_owner --help
```

Open `http://localhost:8080`; the same Nginx origin serves the dashboard,
API, and API documentation. The application refuses to boot with a default or short JWT secret, and in
production it also requires an https `PUBLIC_BASE_URL`, a webhook signature
secret, and E2E mode off. Those checks are enforced by
`tests/security/test_boot_secret_policy.py`.

## Tests and evidence

| Command | What it produces |
|---|---|
| `bash scripts/run_full_tests.sh` | checks Postgres and Redis, migrates to head, runs every chunk with JUnit and a summary table (`docs/TESTING.md`) |
| `python scripts/pytest_chunks.py` | runs the whole population in chunks, JUnit per chunk |
| `python scripts/reconcile_validation_results.py --strict` | fails when collected != recorded; writes `reports/TEST_EVIDENCE_SUMMARY.json` |
| `make staging-proof` | `evidence/staging/` — writes `<date>/staging_proof.json` from a real `docker compose up --build` |
| `python scripts/live_evidence_run.py --list` | opt-in, cost-guarded live-provider checks -> one JSON per provider under `evidence/live/` |
| `make polyglot-evidence` | `reports/POLYGLOT_EVIDENCE_SUMMARY.json` for Go, Rust and C++ services |
| `make security-evidence` | `reports/SECURITY_EVIDENCE_SUMMARY.json` |
| `bash scripts/verify_deploy_assets.sh` | validates Helm, Terraform and Caddy for real |
| `make verify-truth` | every number quoted in the docs equals the code |
| `make verify-hygiene` | no generated artifact is tracked by git |

## Developer documentation

Install the documentation-only dependency and build the buyer-facing reference:

```sh
pip install -r requirements-docs.txt
make docs-build
```

This generates the published OpenAPI reference, 93-request Postman collection,
RSS changelog feed, and strict MkDocs site under `build/docs-site/`. The docs
coverage guard fails if a published endpoint loses its summary or description.
The deterministic allowlisted document bundle is built with
`python scripts/build_release.py`; verify its archive with
`sha256sum -c dist/SHA256SUMS`.

## Frontends

* `dashboard-next/` (Next.js 16 App Router) is the **canonical production
  operator console**. `Dockerfile` builds it into the `web` stage
  (`output: 'standalone'`), `docker-compose.prod.yml` runs it as its own
  container, and Caddy routes every non-API path to it. Validated in CI
  (`vitest run`, `tsc --noEmit`, `next build`, and the Playwright
  `dashboard-next/e2e/shipped_image.spec.ts` journey).
* The Vite dashboard tree it replaced was **deleted in PART 17A** once
  `docs/UI_PARITY.md` reported `PORT 0`. Its route inventory survives as
  `docs/ui_parity_routes.json`; every route it had is either served by
  `dashboard-next` or recorded as `DEAD` with a reason.

## Deployment

* Single host: `docker compose -f docker-compose.prod.yml up --build`
  (Caddy terminates TLS; Postgres and Redis publish no host port).
* Kubernetes: `infra/helm/voxdesk` with `values-prod.yaml` or
  `values-staging.yaml`; validated by `helm lint`, `helm template` and
  `kubeconform`.
* Cloud: `infra/terraform` modules, validated with `fmt -check`, `validate`
  and `tflint`.

Step-by-step instructions for a buyer's team are in
[docs/BUYER_DEPLOY_GUIDE.md](docs/BUYER_DEPLOY_GUIDE.md). Security controls and
the evidence behind them are in [docs/SECURITY_POSTURE.md](docs/SECURITY_POSTURE.md).

## Repository hygiene

The repository tracks source, not output. `bash scripts/repo_cleanup.sh` (dry run
by default, `--apply` to act) untracks logs, archives and oversized generated
files. Removed historical material remains recoverable in Git history; it is
not a shipped archive directory. CI fails if forbidden artifacts come back.

## License and handoff

Commercial source-available licence; see `THIRD_PARTY_LICENSES.md` for bundled
dependencies. On handover the buyer receives this repository, the runbooks under
`docs/`, and the evidence generation scripts -- every claim in the sales material
can be regenerated from a clean clone.
"""


def render_readme(stats: dict[str, object], counts: dict[str, int] | None = None) -> str:
    counts = matrix_status_counts() if counts is None else counts
    return README_TEMPLATE.format(
        stats_json=json.dumps(stats, indent=2),
        status_table=_status_table(counts),
        registered_routes=stats['registered_routes'],
    )


def _sync_pricing_snapshot(root: Path, doc: dict[str, object]) -> None:
    pricing_path = root / 'docs' / 'SALES' / 'PRICING_AND_TIERS.md'
    if not pricing_path.exists():
        return
    start_marker = '<!-- >>> voxdesk:repo-stats >>> -->'
    end_marker = '<!-- <<< voxdesk:repo-stats <<< -->'
    text = pricing_path.read_text(encoding='utf-8')
    if start_marker not in text or end_marker not in text:
        return
    fm = doc.get('feature_matrix', {})
    if not isinstance(fm, dict):
        fm = {}
    block = '\n'.join(
        [
            start_marker,
            '## Recorded Repository Snapshot (`docs/STATS.json`)',
            '',
            'Source, route, collection and JUnit counts may be historical; see the original `generated_date` and partial-refresh note in `docs/STATS.json`.',
            '',
            f"- **Source files**: `{int(doc['source_files'])}` (`{int(doc['source_physical_lines']):,}` physical lines)",
            f"- **Registered FastAPI routes**: `{int(doc['registered_routes'])}` registered routes",
            f"- **Collected pytest nodes**: `{int(doc['collected_pytest_nodes'])}` collected tests (`{int(doc['junit_passed_tests']):,}` passed JUnit executions across `evidence/junit/feature_evidence.xml` and `evidence/batch07/`)",
            "  JUnit totals are from existing artifacts and may be historical; statistics regeneration does not rerun those tests.",
            f"- **Alembic migration head**: `{doc['alembic_head']}`",
            f"- **Recorded matrix statuses**: `{int(fm.get('LIVE', 0))}` `LIVE`, `{int(fm.get('LIVE (offline)', 0))}` `LIVE (offline)`, `{int(fm.get('LIVE_PROVEN', 0))}` `LIVE_PROVEN`, `{int(fm.get('API_ONLY', 0))}` `API_ONLY`, `{int(fm.get('NOT_CONFIGURED', 0))}` `NOT_CONFIGURED`, `{int(fm.get('PLANNED', 0))}` `PLANNED` / `{int(fm.get('total', 0))}` total. Matrix counts describe the recorded snapshot, not live-provider proof.",
            end_marker,
        ]
    )
    before, rest = text.split(start_marker, 1)
    _, after = rest.split(end_marker, 1)
    updated = before + block + after
    gates = doc.get('gates', {})
    if isinstance(gates, dict):
        for number in range(10):
            gate = f'G{number}'
            status = gates.get(gate, 'NOT_RUN')
            if status not in {'VERIFIED', 'FAILED', 'NOT_RUN'}:
                status = 'NOT_RUN'
            pattern = rf'(?m)^(\| \*\*{gate}:.*\| )`(?:VERIFIED|FAILED|NOT_RUN)`( \|)$'
            updated = re.sub(pattern, lambda match: match.group(1) + f'`{status}`' + match.group(2), updated)
    pricing_path.write_text(updated, encoding='utf-8')


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write-readme', action='store_true', help='write README.md and docs/STATS.json')
    parser.add_argument('--write-stats', action='store_true', help='write docs/STATS.json')
    parser.add_argument('--refresh-alembic-head', action='store_true', help='measure and update only the Alembic head, preserving historical counts')
    parser.add_argument('--refresh-final-status', action='store_true', help='render FINAL_STATUS.md from existing docs/STATS.json')
    parser.add_argument(
        '--check',
        action='store_true',
        help='exit 1 if README.md is out of date instead of rewriting it',
    )
    args = parser.parse_args(argv)
    if args.refresh_final_status:
        if args.refresh_alembic_head or args.write_stats or args.write_readme or args.check:
            parser.error('--refresh-final-status cannot be combined with other options')
        refresh_final_status(ROOT)
        print('refreshed FINAL_STATUS.md from docs/STATS.json', file=sys.stderr)
        return
    if args.refresh_alembic_head:
        if args.write_stats or args.write_readme or args.check:
            parser.error('--refresh-alembic-head cannot be combined with other write/check options')
        doc = refresh_alembic_head_only(ROOT)
        _sync_pricing_snapshot(ROOT, doc)
        print(f"refreshed Alembic head: {doc['alembic_head']}; other statistics remain historical", file=sys.stderr)
        return
    stats = measure()
    if args.write_stats or args.write_readme:
        doc = write_stats_json(ROOT, measured=stats)
        _sync_pricing_snapshot(ROOT, doc)
        print('wrote docs/STATS.json', file=sys.stderr)
    if not args.write_readme and not args.write_stats:
        print(json.dumps(stats, indent=2))
    rendered = render_readme(stats)
    if args.write_readme:
        (ROOT / 'README.md').write_text(rendered, encoding='utf-8')
        print('wrote README.md', file=sys.stderr)
    elif args.check:
        current = (ROOT / 'README.md').read_text(encoding='utf-8') if (ROOT / 'README.md').exists() else ''
        if current.strip() != rendered.strip():
            print(
                'README.md is out of date; run: python scripts/repo_stats.py --write-readme',
                file=sys.stderr,
            )
            raise SystemExit(1)
        print('README.md is up to date', file=sys.stderr)


if __name__ == '__main__':
    import sys as _console

    _console.stdout.reconfigure(encoding="utf-8")
    _console.stderr.reconfigure(encoding="utf-8")
    main()
