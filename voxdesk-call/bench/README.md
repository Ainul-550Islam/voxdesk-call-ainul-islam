# VoxDesk benchmark — offline CI smoke, not an external comparison

`bench/run_bench.py` loads the existing 100 scripted scenarios in three YAML
files. Without an external endpoint, the evaluated agent is a deterministic
reference workflow engine, **not** a deployed VoxDesk voice agent. The caller
and the single heuristic judge use `SimulatedCaller` without a governed
session/context/executor, so they take deterministic fallback paths even if
model credentials are present. Scores measure this synthetic harness only;
they do not substantiate provider performance, acoustic quality, real latency,
production readiness or a comparison with other companies.

## Offline run

```bash
python bench/run_bench.py --seed 20261107 --output bench/results/offline-smoke.json
```

A new result marks `provider_fakes: true`, `self_reported: true`,
`independent_evaluation: false`, and identifies the deterministic caller and
judge. Result files created by older versions may have incorrect provenance;
do not use their `provider_fakes` or model labels as evidence without an
independent audit. Results are self-reported even when an external endpoint is
used because this harness controls the scenario and scoring.

The `--live` and `--live-llm` flags now fail closed, even when credentials are
present: this runner has no integrated real executor, independently verified
provenance, or hard monetary budget. No genuine live benchmark or provider
proof is produced. Existing `--llm-provider` and `--llm-model` arguments are
retained for compatibility but do not select a model in offline mode.

`--external-agent-url` calls a user-selected HTTP endpoint and sends scenario
context and conversation text to it. The caller and judge remain deterministic;
the endpoint's implementation, identity, cost, privacy and live-provider use
are **not verified**. This mode has no spend cap and may incur external costs.
Use only an authorized endpoint and synthetic data. Endpoint responses and
network calls can fail; an explicit URL is not proof of independence. Output
records an opaque agent label, not the endpoint URL.

## Judge and caller primitives

`bench/scoring/judges.py` provides four versioned binary rubric formats,
strictly validated turn citations, two injected asynchronous judge callbacks,
and binary Cohen's kappa over paired verdicts. `bench/simulators/caller.py`
provides a bounded injected caller adapter, local seeded interruption flags and
an optional language-switch request. They are **not integrated** into
`run_bench.py`, have no provider clients, and have only offline fake tests.
Separate model identifiers and callbacks do not prove judge independence;
callback adherence to model ID, seed and temperature is not verified. Judge
labels, rationales and transcript-index citations do not prove correctness.
Kappa is null when there are too few pairs or constant marginals.

These adapters send supplied text to their caller-provided callbacks and return
model text without PII filtering. Do not connect a model or real transcript
without data-handling review, redaction, consent, provider authorization, cost
limits and appropriate independent oversight. There is no latency measurement
in these primitives; use a separately validated `LatencyObserver` integration
for live metrics.

## Remaining PART 31 work

A representative scenario set for all vertical templates, independently pinned
and governed caller and judge models, live agent adapter, per-request spend
reservation and reconciliation, reliable resumability, provenance validation,
latency observation, independent review and an honestly labelled report/UI
remain unimplemented. This repository's old offline score is **not** comparable
to Retell or any external benchmark. Do not quote it as a live result.

## Resumable offline-only matrix

For local CI experimentation, `bench.matrix` runs the existing
synthetic reference engine over scenario IDs and seeds. Its SQLite journal
atomically claims cells and retains consumed **simulated units** across
restarts. These are counters, not dollars, provider charges or a monetary cap.
This runner has no live, external-agent, model, voice-mode or provider options.
For example, with a dedicated local database and directory:

```bash
python -m bench.matrix --database ./offline-bench.sqlite \
  --simulated-budget-units 100 --max-new-cases 10 > offline-status.json
python -m bench.report offline-status.json --output offline-status.md
```

Repeat the identical command to continue pending cells. A successful command
can still return `complete: false`, for example if the per-invocation limit or
synthetic budget has been reached. Claimed units are not refunded. If an
invocation crashes, in-flight cases remain `running` and are never retried
automatically; failures/cancellations are recorded as `unknown`. The state file
is not a distributed job queue, trusted audit log, provider-cost ledger or
remote-work reconciliation mechanism. No automatic reset or retry is offered.
Use only synthetic scenarios and a local trusted filesystem; the database is
not encrypted, inherits filesystem permissions, and may contain a claim token
while a case is running. Symlink/ancestor races are not fully mitigated.
Protect the database and result files.

The plan digest binds scenario content, seeds, run parameters, budget and a
fingerprint of selected source files. It does not attest the full source tree,
installed dependencies, runtime or result integrity. Source edits invalidate
the plan and require a new database. The generated status report is
self-reported, does not authenticate its input and contains no live leaderboard.
