"""Execute only the previous run's NOT_RUN nodes, without reusing old outcomes.

Evidence harness, not product/runtime code. Requires disposable PostgreSQL/Redis.
Every selected node stays in the results even after a timeout or a bounded stop.
"""
from __future__ import annotations
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts import pytest_chunks as runner
from scripts.repo_stats import measurement_provenance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--budget-seconds', type=int, default=1200)
    parser.add_argument('--chunk-size', type=int, default=200)
    parser.add_argument('--chunk-timeout', type=int, default=120)
    parser.add_argument('--test-timeout', type=int, default=20)
    args = parser.parse_args()
    assert args.chunk_size == 1, 'This evidence run isolates one selected node per subprocess.'
    out = ROOT / 'artifacts/part1-ten'
    out.mkdir(parents=True, exist_ok=True)
    (out / 'chunks').mkdir(exist_ok=True)
    command_log = ROOT / 'evidence/PART-1/cmd/ten-node-population.txt'
    log = command_log.open('w')

    def say(message):
        print(message, flush=True)
        log.write(message + '\n')
        log.flush()

    def save(path, data):
        path.write_text(json.dumps(data, indent=2) + '\n')

    env = dict(os.environ)
    for key in list(env):
        if key.endswith(('_KEY', '_TOKEN', '_SECRET', '_PASSWORD')) or any(
            token in key for token in ('LIVE_', 'REAL_INTEGRATION', 'REAL_PROVIDER')
        ):
            env.pop(key, None)
        elif key.startswith(('TWILIO_', 'TELNYX_', 'VONAGE_', 'OPENAI_', 'ANTHROPIC_',
                             'DEEPGRAM_', 'ELEVENLABS_', 'CARTESIA_', 'GOOGLE_API_',
                             'AZURE_OPENAI_', 'CC2_LIVE_')):
            env.pop(key, None)
    env.update(
        DATABASE_URL='postgresql+asyncpg://user@/voxdesk_part1_tests?host=/home/user/.local/voxdesk-part1-postgres/socket&port=55432',
        REDIS_URL='redis://127.0.0.1:56379/0', VOXDESK_REAL_INTEGRATION='0',
        VOXDESK_LIVE_TESTS='0', LIVE_PROOF_ENABLED='0', VOXDESK_CHAOS_STACK='0',
        TZ='UTC', PYTHONUNBUFFERED='1',
    )
    baseline = ROOT / 'artifacts/part1-last119/results.json'
    expected = json.loads((ROOT / 'evidence/PART-1/last119-population-summary.json').read_text())
    digest = hashlib.sha256(baseline.read_bytes()).hexdigest()
    assert digest == expected['raw_artifacts']['artifacts/part1-last119/results.json']['sha256']
    previous = json.loads(baseline.read_text())
    wanted = {node['nodeid'] for node in previous['nodes'] if node['status'] == 'not_run'}
    say('$ python evidence/PART-1/run_ten_nodes.py ' + ' '.join(sys.argv[1:]))
    say('Collecting the current entire population twice; old test results will NOT be resumed.')
    current = runner.collect_nodes(tests_dir=ROOT / 'tests', marker='', env=env)
    missing = sorted(wanted - set(current))
    assert not missing, f'Previously unexecuted nodes disappeared: {missing[:10]}'
    selected = sorted(wanted)
    assert len(selected) == 10, 'Expected exactly ten prior NOT_RUN nodes.'
    fingerprint = measurement_provenance(ROOT)['source_inputs_sha256']
    assert fingerprint == 'a49afeeea8ba9e0ef512569432e4728735c06f21485a8bfa73fe962f99c56c61'
    inputs = {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'scope': 'only nodes explicitly NOT_RUN in the previous bounded run; no old outcomes reused',
        'current_full_collection_count': len(current), 'selected_count': len(selected),
        'not_selected_count': len(current) - len(selected),
        'source_inputs_sha256': fingerprint, 'prior_results_sha256': digest,
        'harness_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'reporting_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'services': 'new local disposable PostgreSQL migrated to head and local Redis; external credentials stripped; live opt-ins disabled',
        'limits': vars(args),
    }
    save(ROOT / 'evidence/PART-1/ten-node-inputs.json', inputs)
    save(out / 'selection.json', {'selected_nodes': selected, 'entire_current_population': current})
    regular = [n for n in selected if n.partition('::')[0] not in runner._SUBPROCESS_HEAVY_FILES]
    chunks = runner.chunk_nodes(regular, args.chunk_size)
    for name in sorted(runner._SUBPROCESS_HEAVY_FILES):
        heavy = [n for n in selected if n.partition('::')[0] == name]
        if heavy:
            chunks.extend(runner.chunk_nodes(heavy, args.chunk_size))
    say(f'Current population={len(current)}; selected previously NOT_RUN={len(selected)}; chunks={len(chunks)}')
    by_key = {runner._junit_key_for_node(node): node for node in selected}
    outcomes = {}
    failures = []
    chunk_rows = []
    start = time.monotonic()
    ranks = {'passed': 1, 'skipped': 2, 'xfailed': 2, 'xpassed': 3, 'failed': 4, 'error': 5}

    def checkpoint():
        statuses = {node: outcomes.get(node, {}).get('status', 'not_run') for node in selected}
        counts = {status: sum(value == status for value in statuses.values()) for status in (
            'passed', 'failed', 'error', 'skipped', 'xfailed', 'xpassed', 'not_run')}
        result = {
            'generated_at': datetime.now(timezone.utc).isoformat(), 'marker': '',
            'scope': inputs['scope'], 'source_inputs_sha256': fingerprint,
            'full_collection_count': len(current), 'population': len(selected), 'collected': len(selected),
            'recorded': len(selected) - counts['not_run'], 'counts': counts,
            'duration_seconds': round(time.monotonic() - start, 2),
            'paused_early': len(chunk_rows) < len(chunks), 'chunks': chunk_rows,
            'unaccounted_nodes': [n for n in selected if statuses[n] == 'not_run'],
            'failures': failures,
            'nodes': [{'nodeid': node, 'status': statuses[node],
                       'duration_seconds': outcomes.get(node, {}).get('time_seconds', 0)} for node in selected],
        }
        save(out / 'results.json', result)
        (out / 'junit.xml').write_text(runner._render_merged_junit(
            selected, statuses, outcomes, time.monotonic() - start))
        save(out / 'summary.json', {k: v for k, v in result.items() if k not in {'nodes', 'unaccounted_nodes'}})
        return result

    checkpoint()
    for index, nodes in enumerate(chunks, 1):
        if args.budget_seconds > 0 and time.monotonic() - start >= args.budget_seconds:
            say('Execution budget reached; all remaining nodes are explicitly NOT_RUN.')
            break
        xml = out / 'chunks' / f'chunk_{index:04d}.xml'
        cmd = runner._build_pytest_cmd(nodes, marker='', xml_path=xml,
                                      per_test_timeout=args.test_timeout, use_timeout_plugin=True)
        cmd.extend(['-o', 'faulthandler_timeout=90'])
        say(f'START [{index}/{len(chunks)}] ' + nodes[0])
        tick = time.monotonic()
        process = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, start_new_session=True)
        timed_out = False
        try:
            output, _ = process.communicate(timeout=args.chunk_timeout)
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
        # Provider credentials were stripped before executing; redact assignment-shaped values as well.
        output = re.sub(r'(?i)((?:api[_-]?key|access[_-]?token|password|secret)\s*[=:]\s*)[^\s,;\'\"]+',
                        r'\1[REDACTED]', output)
        (out / 'chunks' / f'chunk_{index:04d}.txt').write_text(output)
        parsed = runner.parse_junit_xml(xml)
        recognized = 0
        for case in parsed['testcases']:
            node = by_key.get((case['classname'], case['name']), case['nodeid'])
            if node not in wanted:
                continue
            recognized += 1
            case = {**case, 'nodeid': node}
            existing = outcomes.get(node)
            if existing is None or ranks.get(case['status'], 0) >= ranks.get(existing['status'], 0):
                outcomes[node] = case
        failures.extend(parsed['failures'])
        row = {
            'chunk_index': index, 'node_count': len(nodes), 'exit_code': code,
            'timed_out': timed_out, 'recognized_testcases': recognized,
            'passed': parsed['passed'], 'failed': parsed['failed'], 'errors': parsed['errors'],
            'skipped': parsed['skipped'], 'duration_seconds': round(time.monotonic() - tick, 2),
            'xml_path': str(xml.relative_to(ROOT)),
        }
        chunk_rows.append(row)
        result = checkpoint()
        say(f"[{index}/{len(chunks)}] rc={code} pass={parsed['passed']} fail={parsed['failed']} "
            f"error={parsed['errors']} skip={parsed['skipped']} time={row['duration_seconds']}s "
            f"remaining_NOT_RUN={result['counts']['not_run']}")
    result = checkpoint()
    same = measurement_provenance(ROOT)['source_inputs_sha256'] == fingerprint
    save(out / 'final-source-check.json', {'source_inputs_unchanged': same, 'source_inputs_sha256': fingerprint})
    say('SOURCE_INPUTS_UNCHANGED=' + str(same))
    say(json.dumps({'selected_population': result['population'], 'counts': result['counts'],
                    'paused_early': result['paused_early'], 'scope': inputs['scope']}, indent=2))
    exit_code = int(bool(not same or result['counts']['failed'] or result['counts']['error']
                         or result['counts']['not_run'] or result['counts']['xpassed']))
    say('EXIT_CODE=' + str(exit_code))
    log.close()
    with (ROOT / 'evidence/PART-1/commands.jsonl').open('a') as index:
        index.write(json.dumps({'command': 'python evidence/PART-1/run_ten_nodes.py ' + ' '.join(sys.argv[1:]),
                                'exit_code': exit_code, 'evidence': str(command_log.relative_to(ROOT))}) + '\n')
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
