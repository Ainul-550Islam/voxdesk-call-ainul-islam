# VoxDesk CLI — partial local draft

Selected commands only; not full CLI parity. Node 20+ is required. Tests use injected fake HTTP, not a live server or provider. You must supply an HTTPS API **origin** (no path, query, fragment or user information); redirects are refused. Do not use the CLI for real calls or purchases until the backend safety issues, provider outcomes, authorization and deployment are independently verified.

```sh
export VOXDESK_BASE_URL=https://your-own-api-host
export VOXDESK_API_KEY=your-bearer-credential
voxdesk agents list --json
voxdesk numbers search US
voxdesk calls list
voxdesk knowledge search "refund policy"
voxdesk analytics query --file query.json
voxdesk workflows catalog
```

The reconstructed server reads `Authorization: Bearer ...`; server permissions still apply. Environment credentials override the implicit default profile. An explicitly selected profile takes precedence and is bound to its saved origin; overriding it with a different origin fails.

## Local profile

```sh
voxdesk auth login --profile work    # reads the two environment variables above
unset VOXDESK_API_KEY
voxdesk agents list --profile work
voxdesk auth whoami --profile work --json
voxdesk auth logout --profile work
```

Login and whoami are **local only** and never verify the account. POSIX credentials are plaintext at rest in `$XDG_CONFIG_HOME/voxdesk/credentials.json` or `~/.config/voxdesk/credentials.json`: owner-only directory and file mode 0600, not a keychain or encryption. Concurrent updates can lose changes; filesystem races and all platforms have not been proven safe. Windows profile storage is unavailable. Logout removes a local entry, not the server credential or old disk copies. Environment variables, output, files and CI logs can expose secrets. Protect them.

## Commands in this draft

- `agents list|get|export|create|update|publish|rollback|delete|import`
- `numbers list|get|search|buy|import|bind|release`
- `calls list|get|create phone|create web|export`
- `knowledge list|get|search|upload|crawl|sync|delete`
- `analytics overview|query`, `conductor list|get|ask|propose|apply`, `workflows catalog`
- `ai-dialer batch list|get|create|analytics|contacts list|contacts add` (legacy batch endpoints)
- `ai-dialer policy get|precheck|pacing|abandonment|contacts|attempts` (CC2 policy GET endpoints)

Most mutation bodies use `--file request.json`; the object must match the server schema and be at most 1 MiB. Agent publish and Conductor apply accept an optional JSON body. Number release, knowledge sync and knowledge delete have no request body. Knowledge upload uses `--file` as a raw document, at most 10 MiB in this CLI; the server may have a lower limit or reject its type. Symlink inputs are refused where the OS supports `O_NOFOLLOW`. A 202 upload response only acknowledges acceptance, not completed indexing. `knowledge sync` means document reindex, not a full knowledge-base synchronization. `knowledge delete` uses the server's default soft-delete behavior.

Every mutation requires `--yes` or `--dry-run`. A dry run reads the input but makes **no network request** and prints method/path only; it does not check server schemas, permissions, approvals, cost, compliance, destination validity or a provider. `numbers buy` can purchase a number and incur costs; `numbers release` can release a provider number. The import command registers a number through the v1 endpoint, not a demonstrated port-in workflow. `numbers bind` uses the v1 agent-binding endpoint. Actual provider outcomes have not been tested.

`calls create phone --file call.json --yes` requires an E.164 `to` and a printable 8–128 character `idempotency_key` in the JSON. This key is not proof that a remote provider send is safe or that an ambiguous outcome can be retried; reconcile before any retry. `calls create web --file web.json --yes` requires an `agent_id`. The inspected web-call endpoint ignores its idempotency header and does not pass its body key through, so this CLI rejects a supplied key rather than falsely implying deduplication. A web-call response may contain a session credential: treat output as sensitive. Neither action has been validated with a real call. Both can cause side effects and costs.

`calls export` requests the existing JSON export endpoint, forces `format=json`, `redact_pii=true` and `sign_recordings=false`, and accepts an optional request JSON. It does not implement CSV, JSONL or a recording downloader. Redaction is the server's implementation, not a guarantee of anonymity; protect output. `conductor ask --file selected-calls.json` calls the existing selected-call investigation endpoint, not a general natural-language agent. `conductor propose --file proposal.json --yes` can create a server proposal and consume resources; `conductor apply ID --yes` invokes the existing apply endpoint. Both reject automatic publish/deploy flags. They do not approve proposals: the existing server approval workflow is responsible for permission and authorization. None has been live-tested.

## Limited dialer draft — do not use for production calling

The `ai-dialer` namespace below wraps **legacy `/api/batch-calls` and CC2 policy endpoints**, not the complete AI Dialer campaign API specified in PART 32. It does not expose launch, start, resume, pause, cancel, duplicate, CSV import, contact filtering or general AI Dialer campaigns. In particular, start/resume are intentionally unavailable here because the reconstructed batch route has a demonstrated concurrent-admission race and ambiguous provider outcomes. This CLI does not fix the backend, prevent other clients from starting calls, or terminate calls.

```sh
voxdesk ai-dialer batch list --json
voxdesk ai-dialer batch get BATCH_UUID --json
voxdesk ai-dialer batch analytics BATCH_UUID --json
voxdesk ai-dialer batch contacts list BATCH_UUID --json
voxdesk ai-dialer batch create --file batch.json --dry-run
voxdesk ai-dialer batch contacts add BATCH_UUID --file recipients.json --dry-run
voxdesk ai-dialer policy precheck POLICY_UUID --json
```

Create and add require `--yes` to send. Create must specify `name`, `agent_id`, and a user-supplied printable 8–128 character `idempotency_key`; it refuses a non-null `scheduled_at`. Contacts require an array of E.164 `phone` entries; the CLI forces `check_dnc=true` and `skip_duplicates=true` for additions and refuses attempts to disable them. Create can have an empty recipients list. These are only local checks: the server applies its own validation and may reject requests. Creation persists a batch and associated rows; adding contacts changes stored data. An idempotency key is not proof of safe retry: the reconstructed create lookup may return an existing resource for a reused key without proving all fields match, while add has no demonstrated idempotency. Reconcile ambiguous responses before retrying.

DNC checks are stale pre-screens, not atomic calling authorization. Concurrent opt-out, duplicate, capacity, dispatch and provider risks remain. No actual authorization, RLS, environment isolation, provider or production workflow was tested. The inspected batch/policy lookup paths are principally tenant-scoped and may not enforce a credential's bound environment; the batch backing-campaign resolver can fall back to a default environment. **Do not deploy these commands for multi-environment use until server-side isolation and resolution are fixed and verified.** GET handlers can also update synchronized batch state or audit records, so an HTTP GET is not necessarily side-effect-free. List/contacts commands use server defaults and return only the first page/limit; pagination options are not implemented. Recipient and policy responses may contain phone numbers, names or other sensitive data; the CLI does not redact PII from them.

Full AI Dialer parity, knowledge-base creation, CSV/JSONL and analytics export, call recording retrieval, GitOps push/pull and shell completions remain **unimplemented**. The CLI is private and not configured for publishing. Do not assume command availability proves live backend functionality.

## Output and errors

`--json` emits JSON on successful JSON responses. The CLI only redacts the exact current bearer credential in displayed text; it is not a general secret or PII filter. API responses can contain other secrets. Unexpected non-JSON success is an error rather than silently reporting success. After network errors or unreadable responses the outcome of any mutation may be unknown; no request is automatically retried. Even an HTTP error may require reconciliation. Exit `0` means local/request success, `1` API/network/internal failure, and `2` invalid input/configuration. HTTP success does not prove a provider-side action.

```sh
cd sdk/cli
npm test
npm run lint
```

Tests use stubbed HTTP and a static reconstructed OpenAPI presence check, not real server authorization, tenant isolation, payload acceptance, provider or billing outcomes. The broader spec and release verification remain incomplete.
