"""Fresh full-population PART-1 evidence, sequential subprocesses, no old outcomes.

Evidence harness only. Needs disposable local PostgreSQL/Redis. Retries only nodes
with no finalized JUnit outcome, never a recorded failure. Does not edit runtime,
tests or generators. Every initially collected node remains explicitly accounted.
"""
from __future__ import annotations
import argparse
from collections import Counter, deque
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts import pytest_chunks as runner
from scripts.repo_stats import measurement_provenance

EXPECTED_SOURCE = '6643bba29f1c574bb4d4ccd1f777276af9b313999a4a3443dec0b9d430db959f'


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--chunk-size', type=int, default=300)
    p.add_argument('--chunk-timeout', type=int, default=300)
    p.add_argument('--test-timeout', type=int, default=120)
    p.add_argument('--budget-seconds', type=int, default=5400)
    args = p.parse_args()
    out = ROOT / 'artifacts/part1-next-only-full'
    out.mkdir(parents=True, exist_ok=True)
    (out / 'attempts').mkdir(exist_ok=True)
    assert not (out / 'results.json').exists(), 'Preserve the old output before another fresh run.'
    log_path = ROOT / 'evidence/PART-1/cmd/next-only-full-population.txt'
    log = log_path.open('w')

    def say(message):
        print(message, flush=True)
        log.write(message + '\n')
        log.flush()

    def save(path, value):
        path.write_text(json.dumps(value, indent=2) + '\n')

    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def redact(value):
        return re.sub(r'(?i)((?:api[_-]?key|access[_-]?token|password|secret)\s*[=:]\s*)[^\s,;\'\"]+', r'\1[REDACTED]', value)

    env = dict(os.environ)
    for key in list(env):
        if key.endswith(('_KEY', '_TOKEN', '_SECRET', '_PASSWORD')) or any(t in key for t in ('LIVE_', 'REAL_INTEGRATION', 'REAL_PROVIDER')) or key.startswith(('TWILIO_', 'TELNYX_', 'VONAGE_', 'OPENAI_', 'ANTHROPIC_', 'DEEPGRAM_', 'ELEVENLABS_', 'CARTESIA_', 'GOOGLE_API_', 'AZURE_OPENAI_', 'CC2_LIVE_')):
            env.pop(key, None)
    env.update(DATABASE_URL='postgresql+asyncpg://user@/voxdesk_part1_tests?host=/home/user/.local/voxdesk-part1-postgres/socket&port=55432', REDIS_URL='redis://127.0.0.1:56379/0', VOXDESK_REAL_INTEGRATION='0', VOXDESK_LIVE_TESTS='0', LIVE_PROOF_ENABLED='0', VOXDESK_CHAOS_STACK='0', TZ='UTC', PYTHONUNBUFFERED='1')
    fingerprint = measurement_provenance(ROOT)['source_inputs_sha256']
    assert fingerprint == EXPECTED_SOURCE, 'Do not mix execution-source revisions.'
    say('$ python evidence/PART-1/run_next_only_full_population.py ' + ' '.join(sys.argv[1:]))
    say('Fresh full-population run. No earlier outcomes are loaded or reused.')
    populations = []
    for index in (1, 2):
        command = [sys.executable, '-m', 'pytest', '--collect-only', '-q', 'tests']
        proc = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=900)
        (out / f'collection_{index}.txt').write_text(redact(proc.stdout + proc.stderr))
        assert proc.returncode == 0, f'Full collection {index} failed: see collection transcript.'
        nodes = [m.group('node') for line in proc.stdout.splitlines() if (m := runner._NODE_LINE.match(line.strip()))]
        assert nodes and len(nodes) == len(set(nodes)), 'Refuse empty or duplicate collection.'
        populations.append(nodes)
    assert populations[0] == populations[1], 'Unstable full collection.'
    selected = sorted(populations[0])
    assert len(selected) == 8163, 'Population changed; investigate rather than hiding nodes.'
    assert measurement_provenance(ROOT)['source_inputs_sha256'] == fingerprint
    wanted = set(selected)
    by_key = {runner._junit_key_for_node(n): n for n in selected}
    assert len(by_key) == len(selected), 'Ambiguous JUnit identities.'
    isolated_files = set(runner._SUBPROCESS_HEAVY_FILES) | {'tests/test_no_500_on_bad_path_params.py', 'tests/test_no_undefined_enum_members.py'}
    regular = [n for n in selected if n.partition('::')[0] not in isolated_files]
    plan = [(batch, 0, 'initial batch') for batch in runner.chunk_nodes(regular, args.chunk_size)]
    for name in sorted(isolated_files):
        nodes = [n for n in selected if n.partition('::')[0] == name]
        if nodes:
            size = 1 if name == 'tests/test_boot_and_mount.py' else len(nodes)
            plan.extend((batch, 0, 'isolated file') for batch in runner.chunk_nodes(nodes, size))
    queue = deque(plan)
    initial_plan_count = len(plan)
    inputs = {'generated_at': datetime.now(timezone.utc).isoformat(), 'scope': 'entire twice-collected tests population, no marker exclusions; no historical outcomes reused', 'source_inputs_sha256': fingerprint, 'reporting_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(), 'population': len(selected), 'harness_sha256': sha(Path(__file__)), 'limits': vars(args), 'services': 'fresh migrated local PostgreSQL and loopback Redis; external credentials stripped and live opt-ins disabled; test fixtures may use SQLite/fakes', 'retry_policy': 'Only nodes without a finalized outcome are retried, first in batches of at most 25, then singly. Recorded failures are never retried/replaced. All attempt logs preserved.', 'isolated_files': sorted(isolated_files), 'initial_batch_count': initial_plan_count}
    save(ROOT / 'evidence/PART-1/next-only-full-inputs.json', inputs)
    save(out / 'selection.json', {'selected_nodes': selected, 'initial_plan': [{'nodes': n, 'reason': why} for n, _, why in plan]})
    save(out / 'environment.json', {'python': sys.version, 'platform': platform.platform(), 'packages': sorted([{'name': d.metadata.get('Name', 'unknown'), 'version': d.version} for d in importlib.metadata.distributions()], key=lambda d: (d['name'].lower(), d['version']))})
    outcomes, attempts, anomalies = {}, [], []
    start = time.monotonic()
    source_unchanged = True
    stopped_reason = None

    def checkpoint():
        statuses = {n: outcomes.get(n, {}).get('status', 'not_run') for n in selected}
        counter = Counter(statuses.values())
        counts = {key: counter[key] for key in ('passed', 'failed', 'error', 'skipped', 'xfailed', 'xpassed', 'not_run')}
        failures = [c for c in outcomes.values() if c['status'] in ('failed', 'error', 'xpassed')]
        result = {'generated_at': datetime.now(timezone.utc).isoformat(), 'marker': '', 'scope': inputs['scope'], 'source_inputs_sha256': fingerprint, 'population': len(selected), 'collected': len(selected), 'recorded': len(outcomes), 'counts': counts, 'duration_seconds': round(time.monotonic() - start, 2), 'paused_early': bool(queue), 'stopped_reason': stopped_reason, 'source_inputs_unchanged': source_unchanged, 'attempt_count': len(attempts), 'initial_batch_count': initial_plan_count, 'pending_batch_count': len(queue), 'attempts': attempts, 'accounting_anomalies': anomalies, 'unaccounted_nodes': [n for n in selected if statuses[n] == 'not_run'], 'failures': failures, 'nodes': [{'nodeid': n, 'status': statuses[n], 'duration_seconds': outcomes.get(n, {}).get('time_seconds', 0), 'attempt': outcomes.get(n, {}).get('attempt')} for n in selected]}
        save(out / 'results.json', result)
        (out / 'junit.xml').write_text(runner._render_merged_junit(selected, statuses, outcomes, time.monotonic() - start))
        save(out / 'summary.json', {k: v for k, v in result.items() if k not in {'nodes', 'unaccounted_nodes'}})
        return result

    checkpoint()
    say(f'Full collection={len(selected)}; initial batches={initial_plan_count}; sequential execution only.')
    while queue:
        if time.monotonic() - start >= args.budget_seconds:
            stopped_reason = 'execution budget reached; unrecorded nodes remain NOT_RUN'
            say(stopped_reason)
            break
        source_unchanged = measurement_provenance(ROOT)['source_inputs_sha256'] == fingerprint
        if not source_unchanged:
            stopped_reason = 'source fingerprint changed; stopped before mixing snapshots'
            say(stopped_reason)
            break
        submitted, depth, reason = queue.popleft()
        nodes = [n for n in submitted if n not in outcomes]
        if not nodes:
            continue
        index = len(attempts) + 1
        xml = out / 'attempts' / f'attempt_{index:04d}.xml'
        command = runner._build_pytest_cmd(nodes, marker='', xml_path=xml, per_test_timeout=args.test_timeout, use_timeout_plugin=True)
        command.extend(['-o', 'faulthandler_timeout=150'])
        limit = args.chunk_timeout
        if any(n.startswith('tests/truth/test_part9_packaging_sales_proof.py::') for n in nodes):
            limit = max(limit, 600)
        if any(n.startswith('tests/truth/test_docs_numbers_match_code.py::') for n in nodes):
            limit = max(limit, 1020)
        if any('::test_the_application_imports_in_a_clean_interpreter' in n for n in nodes):
            limit = max(limit, 1260)
        say(f'START attempt={index} reason={reason} nodes={len(nodes)} retry_depth={depth} remaining={len(selected)-len(outcomes)}')
        tick = time.monotonic()
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        timed_out = False
        try:
            output, _ = process.communicate(timeout=limit)
            code = process.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(process.pid, signal.SIGTERM)
            try:
                output, _ = process.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                output, _ = process.communicate()
            code = 124
        (out / 'attempts' / f'attempt_{index:04d}.txt').write_text(redact(output))
        parsed = runner.parse_junit_xml(xml)
        recognized = set()
        for case in parsed['testcases']:
            node = by_key.get((case['classname'], case['name']), case['nodeid'])
            if node not in nodes:
                anomalies.append({'attempt': index, 'kind': 'unexpected JUnit identity', 'nodeid': node})
                continue
            if node in recognized:
                anomalies.append({'attempt': index, 'kind': 'multiple JUnit phases for one node', 'nodeid': node})
                rank = {'passed': 1, 'skipped': 2, 'xfailed': 2, 'xpassed': 3, 'failed': 4, 'error': 5}
                if rank.get(case['status'], 0) <= rank.get(outcomes[node]['status'], 0):
                    continue
            recognized.add(node)
            outcomes[node] = {**case, 'nodeid': node, 'attempt': index}
        missing = [n for n in nodes if n not in outcomes]
        if missing and depth < 2:
            size = min(25, max(1, len(missing) // 2)) if depth == 0 else 1
            for batch in runner.chunk_nodes(missing, size):
                queue.append((batch, depth + 1, 'retry only missing outcomes'))
        attempts.append({'attempt': index, 'reason': reason, 'retry_depth': depth, 'node_count': len(nodes), 'nodeids': nodes, 'exit_code': code, 'timed_out': timed_out, 'timeout_seconds': limit, 'recognized_nodes': len(recognized), 'missing_nodes': missing, 'passed': parsed['passed'], 'failed': parsed['failed'], 'errors': parsed['errors'], 'skipped': parsed['skipped'], 'duration_seconds': round(time.monotonic() - tick, 2), 'junit': str(xml.relative_to(ROOT))})
        result = checkpoint()
        say(f"DONE attempt={index} rc={code} pass={parsed['passed']} fail={parsed['failed']} error={parsed['errors']} skip={parsed['skipped']} time={attempts[-1]['duration_seconds']}s total_recorded={len(outcomes)} remaining_NOT_RUN={result['counts']['not_run']}")
    source_unchanged = measurement_provenance(ROOT)['source_inputs_sha256'] == fingerprint
    result = checkpoint()
    save(out / 'final-source-check.json', {'source_inputs_unchanged': source_unchanged, 'source_inputs_sha256': fingerprint, 'stopped_reason': stopped_reason})
    code = int(bool(not source_unchanged or anomalies or result['counts']['failed'] or result['counts']['error'] or result['counts']['not_run'] or result['counts']['xpassed']))
    say('SOURCE_INPUTS_UNCHANGED=' + str(source_unchanged))
    say(json.dumps({'population': len(selected), 'counts': result['counts'], 'attempt_count': len(attempts), 'accounting_anomaly_count': len(anomalies), 'duration_seconds': result['duration_seconds']}, indent=2))
    say('EXIT_CODE=' + str(code))
    log.close()
    with (ROOT / 'evidence/PART-1/commands.jsonl').open('a') as ledger:
        ledger.write(json.dumps({'command': 'python evidence/PART-1/run_next_only_full_population.py ' + ' '.join(sys.argv[1:]), 'exit_code': code, 'evidence': str(log_path.relative_to(ROOT))}) + '\n')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
