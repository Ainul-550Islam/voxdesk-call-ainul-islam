"""Central configuration. Everything comes from environment variables."""
import ipaddress
import json
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict

#: The deployment environments the code understands. Anything else is
#: rejected at startup — fail closed rather than guessing.
KNOWN_APP_ENVS = frozenset({"development", "test", "staging", "production", "prod"})

#: Substrings that mark a value as an obvious placeholder. Used to refuse
#: obviously-unset secrets in production (a value that contains any of these
#: cannot be a real credential).
_PLACEHOLDER_MARKERS = (
    "change-me",
    "change_me",
    "insecure",
    "xxxx",
    "placeholder",
    "your-",
    "<",
    ">",
)


def _looks_placeholder(value: str | None) -> bool:
    """True when ``value`` is clearly a placeholder, not a real secret."""
    lowered = (value or "").lower()
    return bool(lowered) and any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # App
    app_env: str = "development"
    public_base_url: str = "http://localhost:8000"
    secret_key: str = "change-me"

    # ---- Authentication ----
    # MUST be overridden in production; validate_security() refuses to boot
    # with the placeholder. Generate with: openssl rand -hex 32
    jwt_secret: str = "insecure-development-only-change-me"
    jwt_issuer: str = "voxdesk"
    jwt_audience: str = "voxdesk-api"
    access_token_minutes: int = 15          # short-lived by design
    refresh_token_days: int = 14
    max_failed_logins: int = 8              # then a temporary lockout
    lockout_minutes: int = 15
    # Per client IP, per minute, across all sign-in attempts (existing or not).
    # Shared across replicas when REDIS_URL is set; in-process otherwise.
    login_ip_limit_per_minute: int = 30

    # Comma-separated browser origins allowed to call the API.
    cors_origins: str = "http://localhost:5173"

    # Uvicorn accepts forwarded headers only from these direct proxy peers.
    # Keep this aligned with the proxy address configured in Compose; wildcard
    # trust would let direct callers spoof client IP, scheme, and host.
    forwarded_allow_ips: str = "127.0.0.1,::1"

    # Comma-separated hostnames the HTTP layer will accept in the Host header
    # (TrustedHostMiddleware). Empty = the middleware is not installed, which
    # is the right default for single-proxy deployments where Caddy already
    # terminates TLS for exactly the configured domains. Set it in production
    # (e.g. "app.example.com") to reject Host-header spoofing and
    # host-header-based SSRF/cache-poisoning at the application layer too.
    trusted_hosts: str = ""

    # Database
    database_url: str = "postgresql+asyncpg://voxdesk:voxdesk@localhost:5432/voxdesk"

    # Twilio
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_phone_number: str = ""

    # Twilio webhook signature verification is ON by default (fail-closed).
    # This opt-in flag disables it for local development so webhooks can be
    # exercised with curl and no valid X-Twilio-Signature. It MUST stay false
    # in production -- validate_security() refuses to boot otherwise.
    twilio_skip_webhook_verify: bool = False

    # Optional telephony providers. Empty means the adapter is not configured.
    # Secrets stay in the environment. They are not stored on a tenant row.
    telnyx_api_key: str = ""
    telnyx_public_key: str = ""
    telnyx_connection_id: str = ""
    telnyx_api_base: str = "https://api.telnyx.com/v2"
    # ---- Telnyx bidirectional AI media streaming (Batch 01, Block C) ----
    # The media-stream capability is the *combination* of three settings: the
    # API key that controls the call, the public key that verifies the carrier's
    # webhook signature, and the connection id the media stream belongs to.
    # Missing any one of them keeps `supports_ai_media_stream` false and the
    # runtime answers 501 UNSUPPORTED_CAPABILITY -- never a half-configured
    # stream that would answer a real caller with silence.
    telnyx_media_stream_enabled: bool = True
    telnyx_media_sample_rate: int = 8000
    telnyx_media_frame_ms: int = 20
    telnyx_media_handshake_timeout_seconds: float = 15.0
    telnyx_call_control_timeout_seconds: float = 8.0
    telnyx_call_control_max_retries: int = 2
    telnyx_call_control_retry_backoff_seconds: float = 0.25
    # Replay protection for the per-stream token written into the media URL.
    telnyx_stream_token_ttl_seconds: int = 120

    # ---- Live-proof harness (Batch 01, Block B) ----
    # Everything a live run needs, and nothing with a usable default: an unset
    # key makes the probe raise ProviderNotConfigured instead of inventing a
    # metric. The caps are hard: the guard aborts the run when either is hit.
    live_proof_enabled: bool = False
    live_proof_evidence_dir: str = "evidence/live"
    # The number the probe dials -- the agent's number, not the operator's phone.
    live_proof_test_number: str = ""
    # The caller id the probe dials from; must be a number owned by the account.
    live_proof_caller_id: str = ""
    live_proof_max_minutes: float = 3.0
    live_proof_max_usd: float = 0.50
    # Operator-configured rate used to convert elapsed PSTN minutes into the
    # spend figure in the evidence file. It is a *rate*, never a provider bill.
    live_proof_usd_per_minute: float = 0.05
    # Silence between scripted caller lines; also the answer window the agent
    # gets before the next line is spoken.
    live_proof_turn_gap_seconds: float = 6.0
    live_proof_timeout_seconds: float = 180.0
    live_proof_poll_interval_seconds: float = 2.0
    # Pipe-separated caller lines spoken by the PSTN leg, in order.
    live_proof_script: str = "Hello, I would like to book an appointment|Tomorrow at ten in the morning|Yes, my name is Alex Morgan|Thanks, goodbye"

    vonage_api_key: str = ""
    vonage_api_secret: str = ""
    vonage_signature_secret: str = ""
    vonage_application_id: str = ""
    vonage_private_key: str = ""
    telephony_http_timeout_seconds: float = 8.0
    recording_url_ttl_seconds: int = 120
    telephony_media_dir: str = ""

    # ---- F2: fixed-phrase audio cache ----
    # Repeating a sentence must not re-buy it. Only texts registered in
    # `app/agent/tts_cache.py::FIXED_PHRASES` can ever be cached, so this switch
    # cannot turn caller data into a file on disk.
    phrase_cache_enabled: bool = True
    phrase_cache_dir: str = "var/phrase-cache"
    phrase_cache_ttl_seconds: int = 60 * 60 * 24 * 30
    phrase_cache_max_bytes_per_phrase: int = 2_000_000

    # ---- F9: inbound caller blocking ----
    # A tenant can refuse a caller id before a Call row exists. The enforcement
    # runs on every inbound call, so it is switchable: an operator whose business
    # number is shared with a trading partner's lines may need blocking off
    # entirely, and a silent 200-with-hangup is much worse than no policy at all.
    # Blocking is *not* a regulatory DNC list (that is `compliance:write` and a
    # different table); see `app/telephony/caller_block.py`.
    caller_block_enforcement_enabled: bool = True
    #: Said to a blocked caller before the call is hung up. Kept deliberately
    #: generic: naming the business, the agent or the reason would tell the caller
    #: they are being refused.
    caller_block_reject_message: str = "This number cannot be reached. Goodbye."

    # ---- Real-call E2E (Step 5, scale-compliance) ----
    # The only way a *real* telephone call may exercise the AI voice pipeline
    # outside normal production traffic is a genuine, human-controlled test:
    # an operator dials a dedicated test number from an allowlisted phone, and
    # the dialed number maps to a tenant marked `is_test_tenant`. `e2e_enabled`
    # arms the guard; nothing here ever places a call. Production is rejected
    # outright (validate_security refuses to boot), and when armed, any call
    # that is not an explicit, allowlisted test call is refused at the door.
    e2e_enabled: bool = False
    # The dedicated Twilio number that the test tenant answers. Required when
    # e2e_enabled is set.
    e2e_test_number: str = ""
    # Comma-separated allowlist of operator caller numbers (E.164) permitted to
    # trigger a live E2E call. Empty means "nobody".
    e2e_allowed_callers: str = ""

    # Media-stream handshake: how long we wait for Twilio's "connected" +
    # "start" frames after accepting the socket before closing it. A client
    # that connects and never speaks would otherwise hold a database session
    # and a socket open forever (a stuck call). 0 disables the bound.
    stream_handshake_timeout_seconds: float = 15.0

    # Runtime adapter targets are server-owned. A tenant's cluster_reference
    # must exactly match the configured Kubernetes API endpoint before any
    # adapter call is allowed; an empty value disables managed access.
    kubernetes_cluster_reference: str = ""
    container_runtime_enabled: bool = False
    airgap_manifest_directory: str = ""
    airgap_public_key_base64: str = ""
    artifact_registry_url: str = ""
    artifact_registry_bearer_token: str = ""

    # Deepgram (STT)
    deepgram_api_key: str = ""
    deepgram_model: str = "nova-3"

    # ---- LLM providers (তিনটাই সাপোর্টেড, যেকোনো একটা থাকলেই চলবে) ----
    openai_api_key: str = ""          # ChatGPT
    anthropic_api_key: str = ""       # Claude
    google_api_key: str = ""          # Gemini
    groq_api_key: str = ""            # Groq
    azure_openai_api_key: str = ""
    azure_openai_endpoint: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_region: str = "us-east-1"
    custom_openai_api_key: str = ""
    custom_openai_base_url: str = ""
    default_llm_preset: str = "natural"   # fast | natural | cheap | free | smart
    #: A3 cost guard. When False (the default) a *fallback* may not move a live
    #: call onto a paid provider; only free-tier providers are eligible. An
    #: explicit provider choice is always honoured — this only governs what the
    #: system does on its own when the chosen provider is unavailable.
    allow_paid_llm_fallback: bool = False

    # ElevenLabs & multi-provider STT/TTS (2C)
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = "21m00Tcm4TlvDq8ikWAM"
    elevenlabs_model: str = "eleven_flash_v2_5"
    assemblyai_api_key: str = ""
    cartesia_api_key: str = ""
    playht_api_key: str = ""
    playht_user_id: str = ""
    azure_speech_key: str = ""
    azure_speech_region: str = ""
    # PART 12 (P12-08/P12-09) providers
    soniox_api_key: str = ""
    minimax_api_key: str = ""
    minimax_group_id: str = ""
    fish_audio_api_key: str = ""
    # Provider-neutral voice runtime policy. Provider credentials remain in
    # environment/configuration and are never stored on tenant rows.
    tts_provider: str = "elevenlabs"
    tts_fallback_provider: str = ""
    tts_failover_enabled: bool = False
    voice_provider_max_retries: int = 1
    voice_provider_retry_backoff_seconds: float = 0.15
    voice_provider_timeout_seconds: float = 10.0
    stt_provider: str = "deepgram"
    stt_fallback_provider: str = ""
    stt_failover_enabled: bool = False
    voice_clone_provider: str = "elevenlabs"
    voice_clone_max_audio_bytes: int = 25 * 1024 * 1024
    voice_clone_max_duration_seconds: int = 300
    voice_clone_job_timeout_seconds: int = 900
    voice_clone_max_retries: int = 2

    # Channels
    whatsapp_enabled: bool = False
    twilio_whatsapp_number: str = ""      # e.g. whatsapp:+14155238886 (sandbox)

    # WhatsApp Cloud Calling API (F5). Messaging and calling are different
    # products on the same app: `twilio_whatsapp_number` above is the Twilio
    # sandbox, while the four values here are Meta's own app credentials.
    #: Meta app secret — the HMAC key behind `X-Hub-Signature-256`.
    whatsapp_app_secret: str = ""
    #: The verify token typed into the app dashboard; only used by the GET probe.
    whatsapp_verify_token: str = ""
    #: System-user token with `whatsapp_business_messaging`.
    whatsapp_access_token: str = ""
    #: The business phone number id that places calls (`POST /<id>/calls`).
    whatsapp_phone_number_id: str = ""
    #: Graph API version and host. A deployment pins the version its app is
    #: registered against; nothing in this repository asserts a version number,
    #: because Meta retires them and a pinned constant would become a lie.
    whatsapp_graph_version: str = "v23.0"
    whatsapp_graph_base_url: str = "https://graph.facebook.com"
    # Telegram channel (F7). A bot token is the whole credential; the webhook
    # secret is what proves an update came from the webhook this deployment set,
    # because Telegram does not sign request bodies.
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""

    # Messenger Platform (F8). The page token sends, the app secret verifies
    # `X-Hub-Signature-256`, and the verify token is the GET handshake.
    messenger_page_token: str = ""
    messenger_app_secret: str = ""
    messenger_verify_token: str = ""
    #: Comma-separated hosts an inbound audio attachment may be fetched from.
    #: Empty means "refuse": Meta hosts those URLs on infrastructure this
    #: repository has not verified, and a webhook body is attacker-influenced.
    messenger_media_hosts: str = ""

    # WhatsApp voice notes (F6). A voice note arrives as audio media with an
    # empty body, so it has to be downloaded and transcribed before any keyword
    # rule can see what the customer actually said.
    #: Empty means "use `deepgram_api_key`"; a separate value lets a deployment
    #: run messaging transcription on a different account from real-time calls.
    voice_note_stt_api_key: str = ""
    #: Same model family as the streaming path; separate because pre-recorded
    #: availability can lag streaming for a new model.
    voice_note_stt_model: str = "nova-3"
    #: The locale a voice note is transcribed as. The tenant's language wins
    #: upstream; this is the fallback, not a guess made per message.
    voice_note_language: str = "en"
    voice_note_max_bytes: int = 16 * 1024 * 1024

    #: Cloud calling carries media over WebRTC, which needs an SDP answer from a
    #: media stack this repository does not ship. Until that bridge exists an
    #: inbound call is rejected rather than accepted into silence.
    whatsapp_media_bridge_enabled: bool = False
    telnyx_messaging_profile_id: str = ""
    telnyx_from_number: str = ""
    vonage_from_number: str = ""

    # Public Voice Demo (durable DB-backed marketing demo)
    voice_demo_agent_id: str = ""
    voice_demo_session_ttl_seconds: int = 300
    voice_demo_rate_limit_per_minute: int = 10
    voice_demo_max_turns: int = 12

    # ---------- Request-a-call demo (PART 18, P18-03) ----------
    # The public demo dials a real number on the vendor's account, so every
    # limit below is a *spend* limit, not a politeness setting. All of them are
    # env-overridable so a launch day can be tightened without a deploy.
    demo_enabled: bool = True
    #: The demo agent an inbound demo call is routed to. Empty means the demo
    #: answers 503 instead of dialling with nothing on the other end.
    demo_agent_id: str = ""
    #: Caller id for demo calls. Must be a number the telephony account owns.
    demo_from_number: str = ""
    #: Where the telephony provider posts the answer instruction for the demo.
    demo_answer_url: str = ""
    #: Global daily caps, across all visitors.
    demo_daily_calls: int = 25
    demo_daily_seconds: int = 600
    demo_max_call_seconds: int = 60
    demo_default_call_seconds: int = 25
    #: Per-visitor limits: one IP, and one destination number.
    demo_per_ip_hourly: int = 3
    demo_per_number_daily: int = 2
    #: A per-deployment salt for hashing numbers and IPs in the demo tables.
    #: The demo refuses to run without it (a shared constant would make every
    #: deployment's hashes comparable to every other's).
    demo_rate_limit_salt: str = ""
    demo_captcha_provider: str = "recaptcha_v3"
    demo_captcha_enabled: bool = True
    demo_captcha_threshold: float = 0.5
    demo_captcha_site_key: str = ""

    # Default language for new tenants
    default_language: str = "en-US"

    # ---------- Knowledge base / RAG ----------
    # Storage. "local" writes under knowledge_local_path; "s3" uses the bucket.
    knowledge_storage_backend: str = "local"
    knowledge_local_path: str = "./var/knowledge"
    knowledge_s3_bucket: str = ""
    knowledge_s3_region: str = ""
    knowledge_s3_endpoint_url: str = ""      # for MinIO / R2 / Spaces
    #: Local packet-capture directory. PCAP shares the configured S3 bucket
    #: when KNOWLEDGE_STORAGE_BACKEND=s3, but uses a distinct object prefix.
    pcap_local_path: str = "./var/pcap"
    #: Dedicated HMAC key for short-lived PCAP download links.
    pcap_signing_secret: str = ""

    # Upload limits. Enforced before any expensive processing.
    knowledge_max_file_mb: int = 20
    knowledge_max_documents_per_tenant: int = 2000

    # Chunking. Sizes are in characters; ~4 chars per token for English, so
    # 3200 chars is roughly 800 tokens -- comfortably inside every provider's
    # context while leaving room for the conversation itself.
    knowledge_chunk_chars: int = 3200
    knowledge_chunk_overlap_chars: int = 400
    knowledge_min_chunk_chars: int = 120

    # Embeddings. "hashing" is deterministic, offline and free -- correct for
    # local development and tests. Production must configure a real provider;
    # validate_security() refuses to boot otherwise.
    knowledge_embedding_provider: str = "hashing"
    knowledge_embedding_model: str = "hashing-v1"
    # 4096 is the right default *for the hashing embedder specifically*.
    # Measured on the evaluation corpus: at 512 dimensions, hash collisions
    # gave unrelated questions ("what is your return policy on tractors")
    # higher similarity than genuinely relevant chunks. At 4096 the noise
    # floor is exactly 0.0 and relevant chunks score 0.08-0.47, which is the
    # separation retrieval needs.
    #
    # SWITCHING PROVIDER? Set this to the model's real width -- 1536 for
    # text-embedding-3-small, 3072 for -large. Leaving it at 4096 will fail
    # at startup rather than silently mis-index.
    knowledge_embedding_dimensions: int = 4096
    knowledge_embedding_batch_size: int = 32
    knowledge_embedding_timeout_seconds: float = 20.0

    # Ingestion. "inline" runs indexing in a FastAPI background task, which
    # is right for development and small deployments; "worker" leaves the
    # document UPLOADED for scripts/scheduler.py to pick up.
    knowledge_ingest_mode: str = "inline"
    #: A document PROCESSING longer than this is assumed to belong to a dead
    #: worker and is reset to FAILED so it can be retried.
    knowledge_processing_timeout_seconds: int = 900

    # Retrieval.
    knowledge_top_k: int = 4
    # Similarity floor, and it MUST be retuned when the provider changes.
    #
    # The default hashing embedder is lexical: a chunk sharing two of a
    # question's four words scores around 0.05-0.20, while a chunk sharing
    # none scores exactly 0.0. The signal is clean but the scale is
    # compressed, so the floor's only job here is to exclude zero-overlap
    # noise. A real semantic provider has the opposite shape -- unrelated
    # text still scores 0.1-0.3 -- and needs roughly 0.30. Shipping the
    # lexical default against OpenAI embeddings would return everything.
    # See docs/KNOWLEDGE-RAG.md.
    knowledge_min_score: float = 0.03
    knowledge_rerank_enabled: bool = True
    knowledge_rerank_candidates: int = 12
    #: Hard ceiling for retrieval during a live call. A caller will not wait.
    knowledge_retrieval_timeout_seconds: float = 1.5
    knowledge_context_max_chars: int = 4000

    # Google
    google_credentials_json: str = "./secrets/google_service_account.json"

    # ---------- Observability (STEP 9) ----------
    # Sentry error reporting. Optional: when empty nothing is initialised and
    # unhandled exceptions are reported nowhere (fine for development). Set it
    # to your project DSN in production. Never logged, never returned by an API.
    sentry_dsn: str = ""

    # Log level (DEBUG|INFO|WARNING|ERROR) and renderer. Production defaults to
    # machine-readable JSON (see app/core/logging.py); development keeps the
    # coloured console output. LOG_FORMAT accepts "console" or "json".
    log_level: str = "INFO"
    log_format: str = "console"

    # ---------- Data policy / compliance (STEP 9) ----------
    # Retention for call recordings and transcripts, which hold personal data.
    # Operator-configurable per jurisdiction: GDPR/EU and healthcare buyers
    # usually want 30-90 days; 365 is a safe default for the US. Records older
    # than the cutoff are flagged for deletion (app/core/data_policy.py,
    # docs/COMPLIANCE.md).
    call_retention_days: int = 365

    # EU AI Act transparency (Art. 50) and several US state laws: a caller must
    # know they are speaking to an automated agent. Default true; the tenant's
    # greeting is checked with app.core.data_policy.ai_disclosure_present().
    ai_disclosure_required: bool = True

    # ---------- Rate limiting (STEP 9) ----------
    # OFF by default so tests and local dev are unaffected; production sets
    # RATE_LIMIT_ENABLED=true. The limiter fails closed (rejects) on error.
    rate_limit_enabled: bool = False
    rate_limit_burst: int = 300        # general non-auth requests per minute per IP
    rate_limit_login_per_minute: int = 10   # auth requests per minute per IP
    rate_limit_password_reset_per_minute: int = 5
    rate_limit_admin_per_minute: int = 60
    rate_limit_telephony_per_minute: int = 60
    rate_limit_websocket_per_minute: int = 20
    rate_limit_webhook_per_minute: int = 120
    rate_limit_upload_per_minute: int = 10
    rate_limit_execution_per_minute: int = 30
    max_request_body_bytes: int = 25 * 1024 * 1024

    # ---------- Redis / cache (STEP 9) ----------
    # Empty = in-process cache and rate limiting (single worker). Set
    # REDIS_URL=redis://redis:6379/0 in multi-worker production.
    redis_url: str = ""
    cache_ttl_seconds: int = 60

    # ---------- Database pool (STEP 9) ----------
    db_pool_size: int = 10
    db_max_overflow: int = 20

    # ---------- Metrics (STEP 9) ----------
    # Prometheus /metrics endpoint. Disabled by default; production sets
    # METRICS_ENABLED=true and a METRICS_TOKEN for the scraper.
    metrics_enabled: bool = False
    metrics_token: str = ""

    # ---------- Cost awareness (STEP 7 scale-compliance) ----------
    # Operator-provided *provider* unit prices, in millicents per smallest
    # unit, as a JSON object. Keys are a fixed vocabulary; anything unknown is
    # ignored. A missing or zero price means UNKNOWN — the cost metric is
    # reported with cost_known=0 rather than an invented number. See
    # docs/COST-AWARENESS.md.
    #
    #   {"voice_minute": 1300, "sms_segment": 790,
    #    "llm_1k_tokens:openai": 15, "llm_1k_tokens:anthropic": 80,
    #    "tts_1k_chars": 30}
    #
    # These are what VoxDesk *pays providers*, not what tenants are charged
    # (the plan catalogue owns revenue). Never a billing authority.
    cost_unit_prices_json: str = ""

    # ---------- Failure injection (STEP 7 scale-compliance) ----------
    # Deterministic chaos for load tests and SLO drills. OFF by default and
    # hard-refused in production (validate_security). Rules are exact-path
    # matches with a fixed effect — never probabilistic. See
    # docs/FAILURE-INJECTION.md.
    chaos_enabled: bool = False
    chaos_rules_json: str = ""

    # ---------- Scheduler metrics (STEP 7 scale-compliance) ----------
    # The background worker is a separate process, so its job metrics need a
    # scrape target of their own. prometheus_client.start_http_server binds
    # this port on the scheduler container (compose-network only). 0 disables.
    scheduler_metrics_port: int = 8001

    # ---------- security.txt (RFC 9116, STEP 9) ----------
    # Contact for security researchers and buyers' security teams. Empty = the
    # /.well-known/security.txt endpoint returns 404 (a contact-less file is
    # worse than none). Set it to a monitored email or https:// URL in
    # production.
    security_contact: str = ""

    # ---------- Licensing (STEP 9) ----------
    # HMAC key for self-hosted/white-label license tokens. Falls back to
    # JWT_SECRET when empty (acceptable for a single deployment; set a distinct
    # key when reselling licenses across deployments).
    license_secret: str = ""

    # ---------- Enterprise identity (STEP 18) ----------
    #
    # Everything the identity layer needs, grouped so an operator can see the
    # whole credential policy in one place. Defaults are the safe ones: MFA
    # available but not enforced, SSO/SCIM available but not configured, and
    # every secret-bearing feature failing closed when no encryption key is
    # configured (see `validate_security`).

    #: Key ring for identity secrets (TOTP seeds, OIDC client secrets, SAML
    #: certificates, SCIM/service-account material). Falls back to
    #: CRM_ENCRYPTION_KEYS so a deployment that already has a key ring gets
    #: identity encryption for free; format is identical (`id:base64,...`).
    identity_encryption_keys: str = ""

    # ---- MFA ----
    #: Master switch for the MFA surface. When false every MFA route answers
    #: 404 and no factor can be enrolled -- it exists so a deployment can turn
    #: the whole feature off without a code change.
    mfa_enabled: bool = True
    #: Label that appears in the authenticator app next to the account.
    mfa_issuer: str = "VoxDesk"
    mfa_totp_digits: int = 6
    mfa_totp_period_seconds: int = 30
    #: Number of steps either side of "now" accepted, for clock skew. 1 means
    #: one 30-second step behind or ahead, which is the TOTP convention.
    mfa_totp_window: int = 1
    mfa_recovery_code_count: int = 10
    #: Verification attempts per user per window before the challenge locks.
    mfa_max_verifications: int = 10
    mfa_verification_window_seconds: int = 300
    #: Wrong codes on a single challenge before it is burned and locked out.
    mfa_challenge_max_failures: int = 5
    mfa_challenge_lockout_minutes: int = 15
    #: How long an issued second-factor challenge stays usable. A login that is
    #: half-finished should not be resumable an hour later, so this is short by
    #: design; the user simply signs in again.
    mfa_challenge_ttl_seconds: int = 300
    #: How long a completed MFA verification stays "fresh" for the purposes of
    #: a privileged action (disabling MFA, changing SSO, revoking credentials).
    mfa_fresh_minutes: int = 15

    # ---- SSO ----
    sso_enabled: bool = True
    #: Lifetime of an in-flight authorization request (state/nonce/RelayState).
    sso_state_ttl_seconds: int = 600
    #: Accepted clock skew when validating ID token / assertion timestamps.
    sso_clock_skew_seconds: int = 120
    #: Extra hostnames additionally allowed as OIDC redirect targets, beyond
    #: the connection's own registered redirect URI. Comma-separated.
    sso_allowed_redirect_hosts: str = ""
    #: Claim names read for group and role mapping when a connection does not
    #: override them. Both are configuration, never hard-coded per customer.
    sso_group_claim: str = "groups"
    sso_role_claim: str = "roles"

    # ---- SCIM ----
    scim_enabled: bool = True
    #: Default page size and hard ceiling for SCIM list responses.
    scim_default_page_size: int = 100
    scim_max_page_size: int = 500

    # ---- Credential prefixes (identification only, never secrecy) ----
    api_key_prefix: str = "vdk"
    service_account_prefix: str = "vdsa"
    scim_token_prefix: str = "vdscim"

    # ---- Sessions ----
    #: A session is revoked after this long without activity, in addition to
    #: the absolute refresh-token lifetime.
    session_idle_minutes: int = 720
    #: Maximum concurrently active sessions for one user; enrolling past this
    #: revokes the oldest.
    session_max_active: int = 20

    # ---- Email (verification / password reset / security notices) ----
    #: `log` renders and records the intent without a provider (development),
    #: `smtp` delivers through the configured SMTP host.
    email_transport: str = "log"
    email_from: str = "no-reply@voxdesk.local"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    password_reset_ttl_minutes: int = 30
    #: Development affordance: include the freshly minted reset / verification
    #: token in the API response, so a local stack can finish the flow without a
    #: mail server. Off by default, because the response is then no longer
    #: byte-identical for a known and an unknown address -- and uniformity is
    #: the one property that keeps password reset from being an account oracle.
    #: It can only take effect outside production and only with the log
    #: transport; ``validate_security`` refuses it in production outright.
    identity_debug_tokens: bool = False
    email_verification_ttl_hours: int = 48

    # ---- Enterprise domains ----
    #: DNS-over-HTTPS endpoint used for TXT lookups. Chosen over a resolver
    #: library so the domain feature adds no dependency and the lookup path is
    #: replaceable in tests.
    domain_dns_resolver_url: str = "https://cloudflare-dns.com/dns-query"
    domain_verification_prefix: str = "voxdesk-verify"
    domain_verification_ttl_hours: int = 72

    @property
    def identity_key_ring_source(self) -> str:
        """The configured identity key ring, or the CRM ring as a fallback.

        One key ring is the normal deployment: an operator who has already
        configured CRM credential encryption should not have to paste the same
        keys under a second name to turn on MFA.
        """
        return (self.identity_encryption_keys or self.crm_encryption_keys or "").strip()

    @property
    def sso_allowed_redirect_host_list(self) -> list[str]:
        return [h.strip().lower() for h in self.sso_allowed_redirect_hosts.split(",") if h.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"production", "prod"}

    @property
    def is_staging(self) -> bool:
        """True for the dedicated pre-production environment.

        Staging is deliberately NOT production: it may run the real-call E2E
        guard, may enable failure injection, and does not hard-fail readiness
        on missing provider keys. It is also NOT development: schema is owned
        by Alembic (no ``create_all``), and its secrets must be its own.
        """
        return self.app_env.lower() == "staging"

    @property
    def uses_https(self) -> bool:
        """Whether the deployment is served over TLS.

        Drives the Secure cookie flag and the HSTS header from the actual URL
        scheme rather than a guess about the environment: a staging box that
        is TLS-terminated gets Secure cookies and HSTS exactly like
        production.
        """
        return self.public_base_url.startswith("https://")

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def trusted_host_list(self) -> list[str]:
        """Hostnames allowed in the Host header. Empty list = middleware off."""
        return [h.strip().lower() for h in self.trusted_hosts.split(",") if h.strip()]

    @property
    def forwarded_allow_ip_list(self) -> list[str]:
        """Direct peers Uvicorn may trust for forwarded headers."""
        return [item.strip() for item in self.forwarded_allow_ips.split(",") if item.strip()]

    @property
    def e2e_caller_list(self) -> list[str]:
        return [n.strip() for n in self.e2e_allowed_callers.split(",") if n.strip()]

    @property
    def cost_unit_prices(self) -> dict[str, int]:
        """The parsed operator price table, or ``{}`` when unset/malformed.

        Malformed JSON is not an exception here — startup validation reports it
        and the cost layer treats every unknown/missing price as UNKNOWN.
        """
        raw = (self.cost_unit_prices_json or "").strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(parsed, dict):
            return {}
        return {str(k): int(v) for k, v in parsed.items() if isinstance(v, (int, float))}

    @property
    def chaos_rules(self) -> list[dict]:
        """The parsed chaos rule list, or ``[]`` when unset/malformed."""
        raw = (self.chaos_rules_json or "").strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        return [r for r in parsed if isinstance(r, dict)]

    # ---------- CRM integrations (STEP 5) ----------
    # Application-level encryption of provider credentials at rest.
    # Format: "key_id:base64key,older_id:base64key" -- first entry is active.
    # Generate: python -c "import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
    # Empty is allowed in development (integrations simply cannot store
    # credentials); validate_security() refuses to boot production without it.
    crm_encryption_keys: str = ""

    # Per-request ceiling for any provider call. Deliberately short: this runs
    # on a worker, but a provider hanging for 60s still blocks the pass.
    crm_request_timeout_seconds: float = 10.0

    # Retry policy (requirement 13: must be configurable).
    crm_retry_max_attempts: int = 5
    crm_retry_base_seconds: float = 2.0
    crm_retry_max_seconds: float = 900.0

    # VoxDesk-side per-(tenant, provider) protection, so one broken tenant
    # cannot consume the shared worker.
    crm_rate_limit_per_second: float = 5.0
    crm_rate_limit_burst: float = 20.0

    # Worker loop.
    crm_sync_interval_seconds: int = 20
    crm_sync_batch_size: int = 20
    crm_stuck_sync_minutes: int = 15

    # Step 6 (scale-compliance): how long a reminder-send lease is valid. A
    # worker claims a reminder, sends the SMS, and clears the lease; if it
    # dies mid-send the reaper reclaims the row after this many seconds. Long
    # enough to cover a slow Twilio call, short enough that a dead worker
    # cannot block a customer's reminder indefinitely.
    reminder_lease_seconds: int = 300

    # Inbound provider webhooks: how much clock skew to tolerate before an
    # event is treated as a replay.
    crm_webhook_tolerance_seconds: int = 300

    # ---------- Calendar / scheduling (STEP 6) ----------
    # Per-request ceiling for any calendar provider call. Shorter than the CRM
    # one because this runs while a caller is on the phone: an availability
    # lookup that takes eight seconds has already lost the conversation.
    calendar_request_timeout_seconds: float = 6.0

    # The hard bound the voice agent applies on top. Requirement 30: an
    # availability lookup must not hang indefinitely.
    calendar_voice_timeout_seconds: float = 3.0

    # Inbound provider notifications: clock skew tolerated before an event is
    # treated as a replay.
    calendar_webhook_tolerance_seconds: int = 300

    # Refresh an OAuth access token this long before it actually expires, so a
    # booking never races the expiry.
    calendar_token_refresh_margin_seconds: int = 300

    # ---------- Billing (STEP 7) ----------
    # "stripe" or "manual". Manual is a real mode, not a stub: plans,
    # entitlements, metering and periods all work; only the payment rail is
    # absent. It is the correct setting for development and for
    # invoice-me contracts.
    billing_provider: str = "manual"

    # Stripe secrets. Never returned by an API, never logged, never in a JWT.
    # validate_security() refuses to boot production with provider=stripe and
    # either of these empty.
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    # HMAC key for Conductor callback events. The route fails closed when absent.
    conductor_webhook_secret: str = ""
    # Shared HMAC key for generic telephony webhooks (no built-in default; the
    # verifier fails closed when this is empty). Never logged or returned by an API.
    telephony_webhook_secret: str = ""
    stripe_publishable_key: str = ""      # safe for a browser; not a secret

    # ---- Bangladesh payment rails (F13) ----
    # bKash Tokenized Checkout: a merchant app key/secret plus the username and
    # password of the merchant account. Never logged, never returned by an API.
    bkash_app_key: str = ""
    bkash_app_secret: str = ""
    bkash_username: str = ""
    bkash_password: str = ""
    # Nagad PGW: merchant id plus the RSA key pair. The *private* key signs requests;
    # the Nagad public key encrypts the per-request AES key. Multi-line PEM is
    # supplied with literal \n and unescaped below, because an env file cannot hold a
    # newline in a single value.
    nagad_merchant_id: str = ""
    nagad_merchant_private_key: str = ""
    nagad_public_key: str = ""
    nagad_client_ip: str = ""

    # ---- Emergency escalation (F14) ----
    # Off by default, and deliberately so: a detector that can warm-transfer a
    # live call to a human at 3am is a promise a tenant makes to its callers, not
    # something a deploy turns on for them. When off, the pipeline is byte-for-byte
    # the pipeline it was before this feature.
    emergency_escalation_enabled: bool = False
    # The country whose published emergency number the agent is allowed to say
    # aloud. Only countries listed in `app/agent/emergency.py` have a number; any
    # other value makes the agent say "your local emergency number" instead of a
    # guessed digit string. The agent never dials this number itself.
    emergency_country: str = "BD"

    # Where Stripe returns the browser. Required only when checkout is used.
    billing_checkout_success_url: str = ""
    billing_checkout_cancel_url: str = ""
    billing_portal_return_url: str = ""

    # Per-request ceiling for a provider call. Generous relative to the voice
    # path because nothing here runs while a caller is on the line.
    billing_request_timeout_seconds: float = 15.0

    # Requirement 25's "clearly defined unlimited entitlement". An explicit
    # switch rather than an environment guess -- an implicit staging default
    # is how unlimited reaches production.
    billing_unlimited_entitlements: bool = False

    # Requirement 26. Inbound calls are never blocked (see the audit's F10:
    # hanging up on a dentist's patients because the dentist owes money is a
    # product decision nobody made deliberately). This gates *outbound* and
    # account-level actions only.
    billing_enforce_entitlements: bool = True

    # ---------- Realtime gateway (services/realtime/gateway-go) ----------
    # Base URL of the public WebSocket edge's internal listener, e.g.
    # http://realtime-gateway:8790. EMPTY = realtime disabled (the default)
    # and every publish is a silent no-op — a deployment without the gateway
    # must not accumulate failures.
    realtime_gateway_url: str = ""

    # Shared secret for POST /ingest/v1/publish on the gateway (must equal
    # VOXDESK_GATEWAY_INGEST_SECRET over there). The gateway checks it in
    # constant time; the API must present it exactly.
    realtime_gateway_ingest_secret: str = ""

    # Hard ceiling per publish. Realtime is a notice channel: an event that
    # did not get out in 1.5 s is not worth holding a Twilio webhook for.
    realtime_publish_timeout_seconds: float = 1.5

    @property
    def realtime_enabled(self) -> bool:
        return bool(self.realtime_gateway_url and self.realtime_gateway_ingest_secret)

    def validate_security(self) -> list[str]:
        """
        Fatal misconfigurations. Called at startup; in production the app
        refuses to boot rather than serving traffic with a known-bad secret.
        """
        problems: list[str] = []
        for field_name in (
            "rate_limit_burst",
            "rate_limit_login_per_minute",
            "rate_limit_password_reset_per_minute",
            "rate_limit_admin_per_minute",
            "rate_limit_telephony_per_minute",
            "rate_limit_websocket_per_minute",
            "rate_limit_webhook_per_minute",
            "rate_limit_upload_per_minute",
            "rate_limit_execution_per_minute",
            "max_request_body_bytes",
        ):
            if getattr(self, field_name) < 1:
                problems.append(f"{field_name.upper()} must be at least 1")

        # ---- Deployment environment (STEP 8) ----
        if self.app_env.lower() not in KNOWN_APP_ENVS:
            problems.append(
                f"APP_ENV must be one of {sorted(KNOWN_APP_ENVS)}, got "
                f"{self.app_env!r}"
            )

        if self.is_production:
            if self.rate_limit_enabled is not True:
                problems.append(
                    "RATE_LIMIT_ENABLED must be true in production; the "
                    "limiter fails closed and must not be silently off"
                )
            if self.rate_limit_enabled and not self.redis_url.strip():
                problems.append(
                    "REDIS_URL is required for distributed production rate limits; "
                    "process-local limits are not safe with multiple workers"
                )
            if not self.forwarded_allow_ip_list or "*" in self.forwarded_allow_ip_list:
                problems.append(
                    "FORWARDED_ALLOW_IPS must name trusted proxy peers; wildcard "
                    "forwarded-header trust is not allowed in production"
                )
            else:
                for peer in self.forwarded_allow_ip_list:
                    try:
                        network = ipaddress.ip_network(peer, strict=False)
                    except ValueError:
                        problems.append(
                            f"FORWARDED_ALLOW_IPS entry {peer!r} is not an IP address or CIDR"
                        )
                        continue
                    if network.prefixlen == 0:
                        problems.append(
                            f"FORWARDED_ALLOW_IPS entry {peer!r} trusts every address"
                        )
            if (self.log_level or "").upper() == "DEBUG":
                problems.append(
                    "LOG_LEVEL=DEBUG is not allowed in production; verbose "
                    "logs can leak caller data"
                )
            if "localhost" in self.public_base_url or "127.0.0.1" in self.public_base_url:
                problems.append(
                    "PUBLIC_BASE_URL must be a public https URL in production, "
                    "not localhost"
                )
            for origin in self.cors_origin_list:
                if not origin.startswith("https://"):
                    problems.append(
                        f"CORS_ORIGINS entry {origin!r} must use https in "
                        "production; development origins cannot reach prod"
                    )
            if not self.trusted_host_list:
                problems.append(
                    "TRUSTED_HOSTS must list the public API hostnames in production"
                )
            elif any(host in {"*", "0.0.0.0"} or host.startswith("*.") for host in self.trusted_host_list):
                problems.append(
                    "TRUSTED_HOSTS must use exact hostnames in production, not a wildcard"
                )
            # Placeholder secrets: an obviously-unset credential must not
            # boot a production deployment that would then fail on live calls.
            for field, value in (
                ("SECRET_KEY", self.secret_key),
                ("JWT_SECRET", self.jwt_secret),
                ("TWILIO_AUTH_TOKEN", self.twilio_auth_token),
                ("DEEPGRAM_API_KEY", self.deepgram_api_key),
                ("ELEVENLABS_API_KEY", self.elevenlabs_api_key),
                ("OPENAI_API_KEY", self.openai_api_key),
                ("ANTHROPIC_API_KEY", self.anthropic_api_key),
                ("GOOGLE_API_KEY", self.google_api_key),
                ("STRIPE_SECRET_KEY", self.stripe_secret_key),
                ("STRIPE_WEBHOOK_SECRET", self.stripe_webhook_secret),
                ("CONDUCTOR_WEBHOOK_SECRET", self.conductor_webhook_secret),
            ):
                if value and _looks_placeholder(value):
                    problems.append(
                        f"{field} looks like a placeholder and must be "
                        "replaced in production"
                    )

        if self.is_staging:
            if self.rate_limit_enabled and not self.redis_url.strip():
                problems.append(
                    "REDIS_URL is required for multi-worker staging rate limits"
                )
            if not self.forwarded_allow_ip_list or "*" in self.forwarded_allow_ip_list:
                problems.append(
                    "FORWARDED_ALLOW_IPS must name trusted proxy peers in staging"
                )
            else:
                for peer in self.forwarded_allow_ip_list:
                    try:
                        network = ipaddress.ip_network(peer, strict=False)
                    except ValueError:
                        problems.append(
                            f"FORWARDED_ALLOW_IPS entry {peer!r} is not an IP address or CIDR"
                        )
                        continue
                    if network.prefixlen == 0:
                        problems.append(
                            f"FORWARDED_ALLOW_IPS entry {peer!r} trusts every address"
                        )

        if self.jwt_secret == Settings.model_fields["jwt_secret"].default:
            problems.append("JWT_SECRET is still the built-in default")
        if len(self.jwt_secret) < 32:
            problems.append("JWT_SECRET must be at least 32 characters")
        if self.secret_key in {"", "change-me"}:
            problems.append("SECRET_KEY is still the built-in default")
        if "*" in self.cors_origin_list:
            problems.append("CORS_ORIGINS must not be '*' when credentials are allowed")
        if self.is_production and not self.public_base_url.startswith("https://"):
            problems.append("PUBLIC_BASE_URL must use https in production")
        if self.is_production and not self.twilio_auth_token:
            problems.append("TWILIO_AUTH_TOKEN is required to verify webhooks")
        if self.is_production and not self.conductor_webhook_secret:
            problems.append(
                "CONDUCTOR_WEBHOOK_SECRET is required in production; "
                "Conductor callbacks must fail closed and be signed"
            )
        if self.is_production and not self.telephony_webhook_secret:
            problems.append(
                "TELEPHONY_WEBHOOK_SECRET is required in production; generic telephony "
                "webhooks must fail closed and be signed"
            )
        if self.is_production and self.twilio_skip_webhook_verify:
            problems.append(
                "TWILIO_SKIP_WEBHOOK_VERIFY must not be enabled in production; "
                "it disables Twilio webhook signature verification"
            )

        if self.e2e_enabled:
            if self.is_production:
                problems.append(
                    "E2E_ENABLED must not be set in production; real-call E2E "
                    "is operator-run in a test environment only"
                )
            if not self.e2e_test_number:
                problems.append(
                    "E2E_TEST_NUMBER is required when E2E_ENABLED is set"
                )
            if not self.e2e_caller_list:
                problems.append(
                    "E2E_ALLOWED_CALLERS is required when E2E_ENABLED is set"
                )

        if self.knowledge_storage_backend == "s3" and not self.knowledge_s3_bucket:
            problems.append("KNOWLEDGE_S3_BUCKET is required when the backend is s3")
        if self.is_production and self.knowledge_embedding_provider == "hashing":
            problems.append(
                "KNOWLEDGE_EMBEDDING_PROVIDER=hashing is a development stub; "
                "configure a real embedding provider in production"
            )

        # ---- CRM credentials (STEP 5) ----
        # Storing a provider token with no encryption key configured would put
        # plaintext CRM credentials in the database, so production refuses.
        if self.is_production and not self.crm_encryption_keys:
            problems.append(
                "CRM_ENCRYPTION_KEYS is required in production; CRM provider "
                "credentials must not be stored without application-level "
                "encryption"
            )
        # Identity secrets (TOTP seeds, OIDC client secrets, SAML certificates,
        # SCIM and service-account credentials) are stored in the same
        # AES-256-GCM envelope as CRM credentials. Turning the features on
        # without a key ring would leave them unencryptable, so in production
        # that is a boot failure rather than a runtime surprise.
        if self.is_production and (self.sso_enabled or self.mfa_enabled) and not self.identity_key_ring_source:
            problems.append(
                "IDENTITY_ENCRYPTION_KEYS (or CRM_ENCRYPTION_KEYS) is required in "
                "production while MFA/SSO are enabled: identity secrets must be "
                "encryptable at rest"
            )
        if self.identity_encryption_keys and self.identity_encryption_keys == self.crm_encryption_keys:
            pass  # identical rings are fine; this branch documents the intent
        if self.email_transport not in {"log", "smtp"}:
            problems.append(
                f"EMAIL_TRANSPORT must be 'log' or 'smtp', got {self.email_transport!r}"
            )
        if self.email_transport == "smtp" and not self.smtp_host:
            problems.append("EMAIL_TRANSPORT=smtp requires SMTP_HOST")
        if self.is_production and self.email_transport == "log":
            problems.append(
                "EMAIL_TRANSPORT=log does not deliver mail; configure SMTP in production"
            )
        if self.is_production and self.identity_debug_tokens:
            problems.append(
                "IDENTITY_DEBUG_TOKENS returns reset tokens in API responses; "
                "it is a development affordance and must be off in production"
            )
        if self.mfa_totp_digits not in {6, 8}:
            problems.append("MFA_TOTP_DIGITS must be 6 or 8")
        if self.mfa_challenge_ttl_seconds <= 0:
            problems.append("MFA_CHALLENGE_TTL_SECONDS must be positive.")
        if self.mfa_challenge_lockout_minutes <= 0:
            problems.append("MFA_CHALLENGE_LOCKOUT_MINUTES must be positive.")
        if self.mfa_recovery_code_count < 1:
            problems.append("MFA_RECOVERY_CODE_COUNT must be at least 1.")
        if self.mfa_totp_period_seconds <= 0:
            problems.append("MFA_TOTP_PERIOD_SECONDS must be positive")

        if self.crm_encryption_keys:
            # Fail at boot on a malformed key rather than at the moment a
            # tenant first tries to connect an integration.
            try:
                from app.integrations.crm.crypto import parse_key_ring

                parse_key_ring(self.crm_encryption_keys)
            except Exception as exc:
                __import__("logging").getLogger(__name__).debug("suppressed_exception", exc_info=True)
                problems.append(f"CRM_ENCRYPTION_KEYS is invalid: {exc}")
        if self.crm_retry_max_attempts < 1:
            problems.append("CRM_RETRY_MAX_ATTEMPTS must be at least 1")

        # ---- Billing (STEP 7) ----
        # Requirement 6: do not let development defaults run in production.
        if self.billing_provider not in ("stripe", "manual", "bkash", "nagad"):
            problems.append(
                "BILLING_PROVIDER must be one of 'stripe', 'manual', 'bkash', "
                f"'nagad', got {self.billing_provider!r}"
            )
        if self.billing_provider == "bkash":
            missing = [
                name
                for name, value in (
                    ("BKASH_APP_KEY", self.bkash_app_key),
                    ("BKASH_APP_SECRET", self.bkash_app_secret),
                    ("BKASH_USERNAME", self.bkash_username),
                    ("BKASH_PASSWORD", self.bkash_password),
                    ("BILLING_CHECKOUT_SUCCESS_URL", self.billing_checkout_success_url),
                )
                if not str(value or "").strip()
            ]
            if missing:
                problems.append(
                    "BILLING_PROVIDER=bkash requires " + ", ".join(missing)
                )
        if self.billing_provider == "nagad":
            missing = [
                name
                for name, value in (
                    ("NAGAD_MERCHANT_ID", self.nagad_merchant_id),
                    ("NAGAD_MERCHANT_PRIVATE_KEY", self.nagad_merchant_private_key),
                    ("NAGAD_PUBLIC_KEY", self.nagad_public_key),
                    ("BILLING_CHECKOUT_SUCCESS_URL", self.billing_checkout_success_url),
                )
                if not str(value or "").strip()
            ]
            if missing:
                problems.append(
                    "BILLING_PROVIDER=nagad requires " + ", ".join(missing)
                )
        if self.billing_provider == "stripe":
            if not self.stripe_secret_key:
                problems.append(
                    "STRIPE_SECRET_KEY is required when BILLING_PROVIDER=stripe"
                )
            if not self.stripe_webhook_secret:
                problems.append(
                    "STRIPE_WEBHOOK_SECRET is required when BILLING_PROVIDER=stripe; "
                    "without it the webhook endpoint cannot verify signatures and "
                    "anyone could forge a subscription"
                )
            if self.is_production and self.stripe_secret_key.startswith("sk_test_"):
                problems.append(
                    "STRIPE_SECRET_KEY is a test-mode key; production would take "
                    "no real payments"
                )
        if self.is_production and self.billing_unlimited_entitlements:
            problems.append(
                "BILLING_UNLIMITED_ENTITLEMENTS must not be enabled in production; "
                "every plan limit would be ignored"
            )

        # ---- Cost awareness (STEP 7 scale-compliance) ----
        if self.cost_unit_prices_json.strip():
            try:
                parsed = json.loads(self.cost_unit_prices_json)
            except json.JSONDecodeError as exc:
                problems.append(f"COST_UNIT_PRICES is not valid JSON: {exc}")
            else:
                if not isinstance(parsed, dict):
                    problems.append("COST_UNIT_PRICES must be a JSON object")
                else:
                    for key, value in parsed.items():
                        if not isinstance(value, (int, float)) or value < 0:
                            problems.append(
                                f"COST_UNIT_PRICES[{key!r}] must be a non-negative number"
                            )

        # ---- Failure injection (STEP 7 scale-compliance) ----
        if self.chaos_enabled:
            if self.is_production:
                problems.append(
                    "CHAOS_ENABLED must not be set in production; failure "
                    "injection is for load tests and SLO drills only"
                )
            if not self.chaos_rules:
                problems.append(
                    "CHAOS_RULES is required when CHAOS_ENABLED is set"
                )
        elif self.chaos_rules_json.strip():
            # Rules configured but the switch off: harmless, but worth saying
            # so an operator who expects chaos to be live notices it is not.
            try:
                json.loads(self.chaos_rules_json)
            except json.JSONDecodeError as exc:
                problems.append(f"CHAOS_RULES is not valid JSON: {exc}")

        # ---- Realtime gateway (services/realtime/gateway-go) ----
        # A half-configured realtime channel is ALWAYS a mistake: the URL
        # without the secret means publishes 401 forever; the secret without
        # the URL means the operator THINKS dashboards are live while nothing
        # publishes. Both are caught at boot, not in a dashboard bug report.
        if self.realtime_gateway_url and not self.realtime_gateway_ingest_secret:
            problems.append(
                "REALTIME_GATEWAY_INGEST_SECRET is required when REALTIME_GATEWAY_URL "
                "is set (must equal VOXDESK_GATEWAY_INGEST_SECRET on the gateway)"
            )
        if self.realtime_gateway_ingest_secret and not self.realtime_gateway_url:
            problems.append(
                "REALTIME_GATEWAY_URL is required when REALTIME_GATEWAY_INGEST_SECRET "
                "is set; a secret without an endpoint means realtime is silently off"
            )
        if self.realtime_gateway_ingest_secret:
            if _looks_placeholder(self.realtime_gateway_ingest_secret):
                problems.append("REALTIME_GATEWAY_INGEST_SECRET looks like a placeholder")
            elif len(self.realtime_gateway_ingest_secret) < 16:
                problems.append("REALTIME_GATEWAY_INGEST_SECRET must be at least 16 characters")
        if self.realtime_gateway_url:
            url = self.realtime_gateway_url
            if not (url.startswith("http://") or url.startswith("https://")):
                problems.append(
                    "REALTIME_GATEWAY_URL must start with http:// or https://; the "
                    "ingest endpoint is plain HTTP on the internal network"
                )
        if self.realtime_publish_timeout_seconds <= 0:
            problems.append("REALTIME_PUBLISH_TIMEOUT_SECONDS must be positive")

        problems.extend(self.telnyx_media_problems())
        problems.extend(self.live_proof_problems())

        return problems

    def telnyx_media_problems(self) -> list[str]:
        """Configuration problems for the Telnyx media-stream capability.

        A *partially* configured Telnyx is the failure this method exists to
        name: an API key with no public key cannot verify a webhook signature,
        and a connection id with no key cannot answer a call. None of these is a
        boot failure outside production -- the capability simply stays false and
        the runtime answers 501 -- but in production the operator is told.
        """
        problems: list[str] = []
        api_key = (self.telnyx_api_key or "").strip()
        public_key = (self.telnyx_public_key or "").strip()
        connection_id = (self.telnyx_connection_id or "").strip()

        for name, value in (
            ("TELNYX_API_KEY", api_key),
            ("TELNYX_PUBLIC_KEY", public_key),
            ("TELNYX_CONNECTION_ID", connection_id),
        ):
            if value and _looks_placeholder(value):
                problems.append(f"{name} looks like a placeholder, not a credential")

        if self.telnyx_media_enabled:
            missing = [
                name
                for name, value in (
                    ("TELNYX_API_KEY", api_key),
                    ("TELNYX_PUBLIC_KEY", public_key),
                    ("TELNYX_CONNECTION_ID", connection_id),
                )
                if not value
            ]
            if missing and (api_key or public_key or connection_id) and self.is_production:
                problems.append(
                    "Telnyx media streaming is partially configured; missing "
                    + ", ".join(missing)
                    + ". The capability stays disabled (501 UNSUPPORTED_CAPABILITY) "
                    "until all three are present"
                )
        if self.telnyx_media_sample_rate not in {8000, 16000}:
            problems.append("TELNYX_MEDIA_SAMPLE_RATE must be 8000 or 16000")
        if self.telnyx_media_frame_ms not in {10, 20, 40}:
            problems.append("TELNYX_MEDIA_FRAME_MS must be 10, 20 or 40")
        if self.telnyx_media_handshake_timeout_seconds < 0:
            problems.append("TELNYX_MEDIA_HANDSHAKE_TIMEOUT_SECONDS must not be negative")
        if self.telnyx_call_control_timeout_seconds <= 0:
            problems.append("TELNYX_CALL_CONTROL_TIMEOUT_SECONDS must be positive")
        if self.telnyx_call_control_max_retries < 0:
            problems.append("TELNYX_CALL_CONTROL_MAX_RETRIES must not be negative")
        if self.telnyx_call_control_retry_backoff_seconds < 0:
            problems.append("TELNYX_CALL_CONTROL_RETRY_BACKOFF_SECONDS must not be negative")
        if self.telnyx_stream_token_ttl_seconds <= 0:
            problems.append("TELNYX_STREAM_TOKEN_TTL_SECONDS must be positive")
        return problems

    def live_proof_problems(self) -> list[str]:
        """Configuration problems for the live-proof harness.

        Only reported when the harness is switched on: an installation that
        never runs a live probe should not be asked for provider keys.
        """
        problems: list[str] = []
        if self.live_proof_max_minutes <= 0:
            problems.append("LIVE_PROOF_MAX_MINUTES must be positive")
        if self.live_proof_max_usd <= 0:
            problems.append("LIVE_PROOF_MAX_USD must be positive")
        if self.live_proof_usd_per_minute < 0:
            problems.append("LIVE_PROOF_USD_PER_MINUTE must not be negative")
        if self.live_proof_turn_gap_seconds <= 0:
            problems.append("LIVE_PROOF_TURN_GAP_SECONDS must be positive")
        if self.live_proof_timeout_seconds <= 0:
            problems.append("LIVE_PROOF_TIMEOUT_SECONDS must be positive")
        if self.live_proof_poll_interval_seconds <= 0:
            problems.append("LIVE_PROOF_POLL_INTERVAL_SECONDS must be positive")
        if not self.live_proof_enabled:
            return problems

        if self.is_production:
            problems.append(
                "LIVE_PROOF_ENABLED must not be set in production; a live probe "
                "dials a real number and spends real provider money, so it is an "
                "operator-run action in a test environment only"
            )
        if not (self.live_proof_test_number or "").strip():
            problems.append("LIVE_PROOF_TEST_NUMBER is required when LIVE_PROOF_ENABLED is set")
        for name, value in (
            ("TWILIO_ACCOUNT_SID", self.twilio_account_sid),
            ("TWILIO_AUTH_TOKEN", self.twilio_auth_token),
            ("TWILIO_PHONE_NUMBER", self.twilio_phone_number),
            ("DEEPGRAM_API_KEY", self.deepgram_api_key),
            ("ELEVENLABS_API_KEY", self.elevenlabs_api_key),
            ("OPENAI_API_KEY", self.openai_api_key),
        ):
            if not (value or "").strip():
                problems.append(f"{name} is required when LIVE_PROOF_ENABLED is set")
            elif _looks_placeholder(value):
                problems.append(f"{name} looks like a placeholder, not a credential")
        return problems

    @property
    def telnyx_media_enabled(self) -> bool:
        """True only when the whole Telnyx media-stream credential set is present.

        This is the single source of truth for the capability flag: the provider
        adapter, the factory and the runtime all read it, so there is exactly
        one definition of "Telnyx AI media streaming is available".
        """
        return bool(
            self.telnyx_media_stream_enabled
            and (self.telnyx_api_key or "").strip()
            and (self.telnyx_public_key or "").strip()
            and (self.telnyx_connection_id or "").strip()
        )

    @property
    def live_proof_script_lines(self) -> list[str]:
        """Caller lines the PSTN leg speaks, in order. Empty lines are dropped."""
        return [line.strip() for line in (self.live_proof_script or "").split("|") if line.strip()]

    @property
    def ws_base_url(self) -> str:
        """Twilio needs wss:// for Media Streams."""
        return self.public_base_url.replace("https://", "wss://").replace("http://", "ws://")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
