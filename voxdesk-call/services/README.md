# services/ — canonical service sources, not a production-readiness claim

Optional services are **not on the call path** and **not part of sale claims**.
PART-1 RI-05 removed a duplicate experimental tree; every service now has one
canonical source copy here. Directory placement does not promote optional code
into production. Runtime boundaries remain governed by
`docs/adr/ADR-003-polyglot-scope.md` (ADR-003).

## Layout

```
services/
├── realtime/
│   ├── gateway-go/       Go — PUBLIC WebSocket edge for dashboards and
│   │                     browsers: JWT-gated hello, tenant-pinned rooms,
│   │                     ingest fan-out from the API, point-to-point WebRTC
│   │                     signalling. Helm: realtimeGateway.enabled
│   └── media-engine-rs/  Rust — media plane / SFU: WebRTC, DTLS-SRTP, Opus
│                         jitter buffer, recording sink, transcription tap.
│                         Helm: mediaEngine.enabled
└── sip-gateway/          Go + Kamailio — SIP ingress: INVITE/ACK/BYE, digest
                          auth, SDP offer/answer (PCMU/PCMA), RTP sockets,
                          RFC 4733 DTMF, G.711 bridged to the API over
                          /telephony/sip/ws. Helm: sipGateway.enabled
                          (off by default; PART 13 made it config-gated)
```

## Production-wired services — unchanged

They are the only non-Python components that appear in
`docker-compose.prod.yml`, in the Helm chart, or in a deployment path at all.
`docker-compose.prod.yml` builds `services/realtime/gateway-go` and
`services/realtime/media-engine-rs` and sets
`VOXDESK_CANONICAL_REALTIME: "gateway-go+media-engine-rs"`; the SIP gateway is
the ingress added by PART 13 and is reachable only when `SIP_GATEWAY_URL` and a
non-placeholder `VOXDESK_SIP_GATEWAY_TOKEN` are configured.

The rest of the platform — the conversation runtime, the flow engine, the
telephony state machine, scheduling, billing — is Python in `app/`, and that is
the brain of every call. The Go and Rust services are the edges around it.

## Optional sources — retained once, not deployed

- `services/control-plane/` — Rust shadow/control-plane design.
- `services/signal-go/` — Go differential signalling design.
- `services/media-plane/` — C++ DSP primitives, not the production Rust media engine.
- `services/ops/` — Go operator-tooling design.

These four directories are **not on the call path** and **not part of sale claims**.
CI/check commands build their canonical sources, but that does not establish
production deployment, live-provider execution or promotion. The duplicate
experimental tree was deliberately removed; it must not return.

## The polyglot gate

The services here are held to the same invariants the Python backend enforces,
expressed in their own tooling, and the wire contracts live in
`contracts/proto` (verified by `scripts/verify_contracts.py`,
`tests/test_contracts.py`):

1. **Tenant isolation** — every message is tenant-scoped.
2. **Idempotency / exactly-once side effects** — mirrors the database
   `UniqueConstraint(tenant_id, idempotency_key)` guarantees.
3. **Observability** — Prometheus metrics, structured logs, trace ids.
4. **No production mutation from tests** — no real calls, charges or bookings
   from any test or tool.
5. **Reproducible builds** — pinned toolchain per language, wired into CI
   (`.github/workflows/polyglot.yml`).

## Verification

| Service | Gate |
|---|---|
| `realtime/gateway-go` | `gofmt` + `go vet` + `go test -race ./...` + `go build` (107 tests) |
| `realtime/media-engine-rs` | `cargo test --workspace --locked` (115 tests, 15 crates) |
| `sip-gateway` | `gofmt` + `go vet` + `go test -race ./...` |

`bash scripts/check_other.sh` runs them together; `make go-test-all` and
`make cargo-test-all` run the language-wide loops.
