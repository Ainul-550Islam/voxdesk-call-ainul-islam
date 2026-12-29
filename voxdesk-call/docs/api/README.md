# VoxDesk — Static API Reference (`v0.4.0`)

Generated deterministically by `scripts/build_api_docs.sh` from `app.main:app.openapi()`.

## Summary Metrics

- **OpenAPI Version**: `3.1.0`
- **Total Unique Paths**: `1398`
- **Total HTTP Operations**: `1672`
- **Total Tag Groups**: `177`
- **Machine-Readable Schema**: [`openapi.json`](openapi.json) (linked to [`../../contracts/openapi.json`](../../contracts/openapi.json))
- **Static HTML Reference (Redoc / Scalar + Offline Explorer)**: [`index.html`](index.html)

### Operations by HTTP Method

| HTTP Method | Operation Count |
|---|---:|
| `DELETE` | 81 |
| `GET` | 719 |
| `PATCH` | 67 |
| `POST` | 773 |
| `PUT` | 32 |

## Tag Inventory

| Tag | Operations | Sample Endpoints |
|---|---:|---|
| `Carrier Media` | 4 | `GET /api/v1/carriers/capabilities`, `POST /api/v1/carriers/{carrier}/test-connection`, `GET /api/v1/s2s/sessions` (+1 more) |
| `Telephony Runtime` | 18 | `GET /api/v1/telephony/calls`, `POST /api/v1/telephony/calls/outbound`, `GET /api/v1/telephony/calls/{call_id}` (+15 more) |
| `Telephony Webhooks` | 4 | `POST /api/v1/telephony/webhooks/{provider}/dtmf`, `POST /api/v1/telephony/webhooks/{provider}/inbound`, `POST /api/v1/telephony/webhooks/{provider}/recording` (+1 more) |
| `ab-testing` | 68 | `GET /api/ab-testing/experiments`, `GET /api/ab-testing/experiments`, `POST /api/ab-testing/experiments` (+65 more) |
| `agent-builder` | 11 | `GET /api/v1/agents`, `POST /api/v1/agents`, `GET /api/v1/agents/{agent_id}` (+8 more) |
| `agent-catalog` | 3 | `GET /api/agents/models`, `GET /api/agents/tools/catalog`, `GET /api/agents/voices` |
| `agent-flow` | 6 | `GET /api/agents/flow/schema`, `GET /api/agents/{agent_id}/flow`, `PUT /api/agents/{agent_id}/flow` (+3 more) |
| `agent-folders` | 5 | `GET /api/agent-folders`, `POST /api/agent-folders`, `PATCH /api/agent-folders/{folder_id}` (+2 more) |
| `agent-lifecycle` | 7 | `POST /api/v1/agents/import`, `GET /api/v1/agents/lifecycle/health`, `DELETE /api/v1/agents/{agent_id}` (+4 more) |
| `agent-portability` | 2 | `POST /api/agents/import`, `GET /api/agents/{agent_id}/export` |
| `agent-state` | 5 | `POST /api/agent-state/accept`, `POST /api/agent-state/complete`, `POST /api/agent-state/heartbeat` (+2 more) |
| `agent-templates` | 3 | `GET /api/agent-templates`, `GET /api/agent-templates/{template_id}`, `POST /api/agent-templates/{template_id}/instantiate` |
| `agent-test` | 4 | `GET /api/v1/agent-tests/{session_id}`, `POST /api/v1/agent-tests/{session_id}/events`, `GET /api/v1/agent-tests/{session_id}/health` (+1 more) |
| `agent-tools-v2` | 7 | `GET /api/v1/agent-tools/enablements`, `PUT /api/v1/agent-tools/enablements`, `POST /api/v1/agent-tools/tools/{tool_name}/dry-run` (+4 more) |
| `agent-versions` | 4 | `GET /api/agents/{agent_id}/environments`, `POST /api/agents/{agent_id}/promote`, `GET /api/agents/{agent_id}/versions/diff` (+1 more) |
| `agents` | 10 | `GET /api/agents`, `POST /api/agents`, `GET /api/agents/{agent_id}` (+7 more) |
| `ai-evals` | 5 | `GET /api/tenants/{tenant_id}/ai/evals/datasets`, `POST /api/tenants/{tenant_id}/ai/evals/datasets`, `POST /api/tenants/{tenant_id}/ai/evals/runs` (+2 more) |
| `ai-governance` | 12 | `GET /api/ai/costs`, `GET /api/ai/health`, `GET /api/ai/models` (+9 more) |
| `ai-prompts` | 7 | `GET /api/tenants/{tenant_id}/ai/prompts`, `POST /api/tenants/{tenant_id}/ai/prompts`, `POST /api/tenants/{tenant_id}/ai/prompts/{prompt_key}/publish` (+4 more) |
| `alerts` | 7 | `POST /api/alerts/evaluate`, `GET /api/alerts/events`, `GET /api/alerts/rules` (+4 more) |
| `analytics` | 4 | `GET /api/analytics/calls`, `GET /api/analytics/conversion`, `GET /api/analytics/overview` (+1 more) |
| `analytics-dashboards` | 14 | `GET /api/v1/analytics/channels`, `GET /api/v1/analytics/concurrency-24h`, `GET /api/v1/analytics/cost-by-provider` (+11 more) |
| `anomaly-agent` | 2 | `POST /api/anomaly/analyze`, `GET /api/anomaly/{execution_id}` |
| `api` | 22 | `GET /api/calls/{call_id}`, `GET /api/calls/{call_id}/transcript`, `GET /api/calls/{call_id}/transfer` (+19 more) |
| `api-tools` | 3 | `GET /api/api-tools`, `POST /api/api-tools`, `POST /api/api-tools/{tool_id}/execute` |
| `appointments` | 9 | `GET /api/appointments`, `POST /api/appointments`, `GET /api/appointments/` (+6 more) |
| `audit` | 1 | `GET /api/v1/audit/events` |
| `audit-compatibility` | 2 | `GET /api/audit-trail/events`, `GET /api/security/audit/events` |
| `auth` | 9 | `POST /auth/login`, `POST /auth/logout`, `POST /auth/logout-all` (+6 more) |
| `automations` | 13 | `GET /api/automations`, `POST /api/automations`, `GET /api/automations/actions` (+10 more) |
| `batch-calls` | 18 | `GET /api/batch-calls`, `POST /api/batch-calls`, `GET /api/batch-calls/stats/overview` (+15 more) |
| `batch-tests` | 9 | `GET /api/batch-tests/cases`, `POST /api/batch-tests/cases`, `DELETE /api/batch-tests/cases/{case_id}` (+6 more) |
| `billing` | 17 | `GET /api/billing`, `GET /api/billing/`, `POST /api/billing/cancel` (+14 more) |
| `billing-license` | 2 | `POST /api/billing/license/issue`, `POST /api/billing/license/verify` |
| `calendar` | 8 | `GET /api/calendar/integrations`, `PUT /api/calendar/integrations/{provider}`, `DELETE /api/calendar/integrations/{provider}` (+5 more) |
| `call-debug` | 4 | `POST /api/calls/debug-artifacts/purge`, `GET /api/calls/debug-artifacts/{storage_key}`, `GET /api/calls/{call_id}/pcap` (+1 more) |
| `call-links` | 9 | `GET /api/call-links`, `POST /api/call-links`, `GET /api/call-links/{link_id}` (+6 more) |
| `call-simulation` | 5 | `GET /api/simulations`, `POST /api/simulations`, `GET /api/simulations/{sim_id}` (+2 more) |
| `calls-control` | 20 | `GET /api/calls`, `POST /api/calls`, `POST /api/calls/bulk` (+17 more) |
| `calls-search-export` | 30 | `POST /api/calls/consent/check`, `GET /api/calls/dnc`, `POST /api/calls/dnc` (+27 more) |
| `campaigns` | 14 | `GET /api/campaigns`, `POST /api/campaigns`, `GET /api/campaigns/{campaign_id}` (+11 more) |
| `channels` | 2 | `POST /channels/message`, `POST /channels/status` |
| `collab-v2` | 13 | `POST /api/v1/collab/alerts/send`, `GET /api/v1/collab/channels`, `POST /api/v1/collab/meetings` (+10 more) |
| `compliance` | 17 | `POST /api/compliance/checks`, `GET /api/compliance/findings`, `GET /api/compliance/findings/{finding_id}` (+14 more) |
| `compliance-templates` | 3 | `GET /api/compliance/industry-templates`, `POST /api/compliance/industry-templates/frameworks/{framework_id}/activate`, `POST /api/compliance/industry-templates/{template_key}/frameworks` |
| `compliance-v2` | 76 | `GET /api/tenants/{tenant_id}/compliance/access-reviews/campaigns`, `POST /api/tenants/{tenant_id}/compliance/access-reviews/campaigns`, `GET /api/tenants/{tenant_id}/compliance/access-reviews/campaigns/{campaign_id}` (+73 more) |
| `compliance-v2-access-review` | 6 | `GET /api/tenants/{tenant_id}/compliance/access-reviews/campaigns`, `POST /api/tenants/{tenant_id}/compliance/access-reviews/campaigns`, `GET /api/tenants/{tenant_id}/compliance/access-reviews/campaigns/{campaign_id}` (+3 more) |
| `compliance-v2-audit` | 8 | `GET /api/tenants/{tenant_id}/compliance/audit/exports`, `POST /api/tenants/{tenant_id}/compliance/audit/exports`, `GET /api/tenants/{tenant_id}/compliance/audit/exports/{export_id}` (+5 more) |
| `compliance-v2-dsar` | 11 | `GET /api/tenants/{tenant_id}/compliance/dsar/registry`, `GET /api/tenants/{tenant_id}/compliance/dsar/requests`, `POST /api/tenants/{tenant_id}/compliance/dsar/requests` (+8 more) |
| `compliance-v2-evidence` | 6 | `GET /api/tenants/{tenant_id}/compliance/evidence/controls`, `GET /api/tenants/{tenant_id}/compliance/evidence/latest`, `POST /api/tenants/{tenant_id}/compliance/evidence/runs` (+3 more) |
| `compliance-v2-hipaa` | 10 | `GET /api/tenants/{tenant_id}/compliance/hipaa/break-glass`, `POST /api/tenants/{tenant_id}/compliance/hipaa/break-glass`, `POST /api/tenants/{tenant_id}/compliance/hipaa/break-glass/expire` (+7 more) |
| `compliance-v2-incidents` | 8 | `GET /api/tenants/{tenant_id}/compliance/incidents`, `POST /api/tenants/{tenant_id}/compliance/incidents`, `GET /api/tenants/{tenant_id}/compliance/incidents/clocks/due` (+5 more) |
| `compliance-v2-kms` | 6 | `GET /api/tenants/{tenant_id}/compliance/kms/health`, `GET /api/tenants/{tenant_id}/compliance/kms/jobs`, `GET /api/tenants/{tenant_id}/compliance/kms/jobs/{job_id}` (+3 more) |
| `compliance-v2-residency` | 7 | `GET /api/tenants/{tenant_id}/compliance/residency/check`, `POST /api/tenants/{tenant_id}/compliance/residency/check-key`, `GET /api/tenants/{tenant_id}/compliance/residency/pin` (+4 more) |
| `compliance-v2-security` | 3 | `GET /api/tenants/{tenant_id}/compliance/security/harness/allowlist`, `GET /api/tenants/{tenant_id}/compliance/security/harness/corpus`, `POST /api/tenants/{tenant_id}/compliance/security/harness/run` |
| `compliance-v2-siem` | 10 | `GET /api/tenants/{tenant_id}/compliance/siem/dead-letters`, `POST /api/tenants/{tenant_id}/compliance/siem/dead-letters/{dead_letter_id}/redrive`, `POST /api/tenants/{tenant_id}/compliance/siem/dispatch` (+7 more) |
| `conductor` | 24 | `POST /api/v1/conductor/build-chart`, `GET /api/v1/conductor/context`, `POST /api/v1/conductor/investigate-calls` (+21 more) |
| `conductor-reviews` | 4 | `POST /api/v1/conductor/reviews/proposals/{proposal_id}/accept-safe`, `POST /api/v1/conductor/reviews/proposals/{proposal_id}/changes/{change_id}/accept`, `GET /api/v1/conductor/reviews/proposals/{proposal_id}/grouped-changes` (+1 more) |
| `conductor-webhooks` | 1 | `POST /api/v1/conductor/webhooks/events` |
| `connectors` | 9 | `GET /api/connectors`, `POST /api/connectors`, `GET /api/connectors/providers` (+6 more) |
| `contact-center-v2-acd` | 15 | `PUT /api/cc2/acd/agents/{user_id}/skills`, `GET /api/cc2/acd/callbacks`, `POST /api/cc2/acd/callbacks` (+12 more) |
| `contact-center-v2-agent-states` | 7 | `GET /api/cc2/agent-states/intervals`, `GET /api/cc2/agent-states/me`, `POST /api/cc2/agent-states/me` (+4 more) |
| `contact-center-v2-assist` | 12 | `GET /api/cc2/assist/calls/{call_id}/adherence`, `GET /api/cc2/assist/calls/{call_id}/alerts`, `POST /api/cc2/assist/calls/{call_id}/start` (+9 more) |
| `contact-center-v2-assist-realtime` | 1 | `GET /api/cc2/assist/calls/{call_id}/stream-ticket` |
| `contact-center-v2-dialer` | 17 | `POST /api/cc2/dialer/policies`, `GET /api/cc2/dialer/policies/{policy_id}`, `PATCH /api/cc2/dialer/policies/{policy_id}` (+14 more) |
| `contact-center-v2-softphone` | 19 | `GET /api/cc2/softphone/calls`, `POST /api/cc2/softphone/calls`, `GET /api/cc2/softphone/calls/{call_id}` (+16 more) |
| `contact-center-v2-supervisor` | 2 | `GET /api/cc2/supervisor/occupancy`, `GET /api/cc2/supervisor/wallboard` |
| `contact-center-v2-supervisor-realtime` | 1 | `GET /api/cc2/supervisor/stream-ticket` |
| `contact-memory` | 7 | `POST /api/memory/backfill`, `GET /api/memory/settings`, `PATCH /api/memory/settings` (+4 more) |
| `conversation-intelligence` | 11 | `GET /api/conversations/{call_id}/coaching`, `GET /api/conversations/{call_id}/compliance`, `GET /api/conversations/{call_id}/evidence` (+8 more) |
| `crm-writeback` | 14 | `POST /api/crm/backfill`, `POST /api/crm/calls/{call_id}/disposition`, `POST /api/crm/calls/{call_id}/fields` (+11 more) |
| `custom-roles` | 9 | `GET /api/auth/custom-roles`, `POST /api/auth/custom-roles`, `PATCH /api/auth/custom-roles/{role_id}` (+6 more) |
| `deployment` | 13 | `GET /api/deployment/revisions/{revision_id}`, `POST /api/deployment/revisions/{revision_id}/approve`, `POST /api/deployment/revisions/{revision_id}/deploy` (+10 more) |
| `deployment-runtime` | 6 | `POST /api/deployment/revisions/{revision_id}/apply`, `POST /api/deployment/revisions/{revision_id}/preflight`, `GET /api/deployment/revisions/{revision_id}/status` (+3 more) |
| `enterprise-security` | 1 | `GET /api/v1/enterprise-security/posture` |
| `enterprise-security-compatibility` | 1 | `GET /api/enterprise-security/posture` |
| `environment-access` | 8 | `GET /api/tenants/{tenant_id}/access/current`, `POST /api/tenants/{tenant_id}/access/current`, `GET /api/tenants/{tenant_id}/access/environments` (+5 more) |
| `environment-exports` | 2 | `GET /api/tenants/{tenant_id}/environments/{environment_id}/exports`, `GET /api/tenants/{tenant_id}/environments/{environment_id}/exports/{resource_type}` |
| `environment-resources` | 5 | `GET /api/tenants/{tenant_id}/environments/{environment_id}/resources`, `POST /api/tenants/{tenant_id}/environments/{environment_id}/resources/leads`, `GET /api/tenants/{tenant_id}/environments/{environment_id}/resources/{resource_type}` (+2 more) |
| `environments` | 11 | `GET /api/tenants/{tenant_id}/environments`, `POST /api/tenants/{tenant_id}/environments`, `GET /api/tenants/{tenant_id}/environments/{environment_id}` (+8 more) |
| `evaluations` | 7 | `GET /api/v1/evaluations/rules`, `POST /api/v1/evaluations/rules`, `GET /api/v1/evaluations/rules/{rule_id}` (+4 more) |
| `evidence` | 7 | `GET /api/governance/evidence`, `POST /api/governance/evidence/package`, `POST /api/governance/evidence/verify` (+4 more) |
| `flow-components` | 8 | `GET /api/flow-components`, `POST /api/flow-components`, `GET /api/flow-components/stats` (+5 more) |
| `forecasting` | 4 | `GET /api/forecast`, `POST /api/forecast`, `POST /api/forecast/backtest` (+1 more) |
| `gdpr` | 3 | `POST /api/gdpr/erasure`, `GET /api/gdpr/export`, `GET /api/gdpr/status` |
| `governance` | 16 | `POST /api/governance/evaluate`, `GET /api/governance/policies`, `POST /api/governance/policies` (+13 more) |
| `health` | 3 | `GET /health`, `GET /health/dependencies`, `GET /health/ready` |
| `helpdesk-v2` | 7 | `POST /api/v1/helpdesk/calls/log`, `GET /api/v1/helpdesk/requesters/lookup`, `POST /api/v1/helpdesk/tickets` (+4 more) |
| `identity` | 78 | `GET /api/api-keys`, `POST /api/api-keys`, `GET /api/api-keys/scopes` (+75 more) |
| `inbox` | 17 | `GET /api/inbox/counts`, `GET /api/inbox/threads`, `POST /api/inbox/threads` (+14 more) |
| `insight` | 2 | `POST /api/insight/analyze`, `GET /api/insight/{execution_id}` |
| `integrations` | 10 | `GET /api/integrations/crm`, `GET /api/integrations/crm/`, `POST /api/integrations/crm/inbound/{provider}/{token}` (+7 more) |
| `integrations-v2` | 31 | `GET /api/v1/integrations/catalog`, `GET /api/v1/integrations/connections`, `POST /api/v1/integrations/connections/mapping/preview` (+28 more) |
| `integrations-v2-webhooks` | 4 | `POST /webhooks/int2/slack/{connection_id}/commands`, `POST /webhooks/int2/slack/{connection_id}/interactions`, `GET /webhooks/int2/{provider}/{connection_id}` (+1 more) |
| `jobs` | 9 | `GET /api/jobs`, `GET /api/jobs/dlq`, `GET /api/jobs/metrics` (+6 more) |
| `knowledge` | 9 | `GET /api/knowledge/documents`, `POST /api/knowledge/documents`, `GET /api/knowledge/documents/{document_id}` (+6 more) |
| `knowledge-base-collections` | 12 | `GET /api/kb/collections`, `POST /api/kb/collections`, `GET /api/kb/collections/{collection_id}` (+9 more) |
| `lead-activities` | 4 | `PATCH /api/tenants/{tenant_id}/lead-tasks/{task_id}`, `GET /api/tenants/{tenant_id}/leads/{lead_id}/activities`, `POST /api/tenants/{tenant_id}/leads/{lead_id}/activities` (+1 more) |
| `lead-import` | 2 | `GET /api/tenants/{tenant_id}/lead-exports`, `POST /api/tenants/{tenant_id}/lead-imports` |
| `lead-segments` | 4 | `GET /api/tenants/{tenant_id}/lead-segments`, `POST /api/tenants/{tenant_id}/lead-segments`, `GET /api/tenants/{tenant_id}/lead-segments/{segment_id}` (+1 more) |
| `leads` | 11 | `POST /api/tenants/{tenant_id}/lead-merges`, `GET /api/tenants/{tenant_id}/lead-records`, `POST /api/tenants/{tenant_id}/lead-records` (+8 more) |
| `legal-agent` | 11 | `GET /api/legal/clause-library`, `GET /api/legal/clause-library/{clause_key}`, `GET /api/legal/playbooks` (+8 more) |
| `live-monitoring` | 28 | `GET /api/calls/auto-actions`, `POST /api/calls/auto-actions`, `PATCH /api/calls/auto-actions/{rule_id}` (+25 more) |
| `live-proof` | 6 | `GET /api/live-proof/readiness`, `GET /api/live-proof/runs`, `POST /api/live-proof/runs` (+3 more) |
| `mcp` | 7 | `GET /api/mcp/servers`, `POST /api/mcp/servers`, `POST /api/mcp/servers/{server_id}/discover` (+4 more) |
| `messaging-registration` | 5 | `GET /api/messaging/registrations`, `POST /api/messaging/registrations`, `POST /api/messaging/registrations/{registration_id}/submit` (+2 more) |
| `messaging-sms` | 3 | `POST /messaging/sms/status`, `POST /messaging/sms/twilio`, `POST /messaging/sms/webhook` |
| `mobile` | 14 | `GET /api/mobile/deliveries`, `GET /api/mobile/devices`, `POST /api/mobile/devices` (+11 more) |
| `model-registry` | 15 | `GET /api/governance/models`, `POST /api/governance/models`, `GET /api/governance/models/approved` (+12 more) |
| `multichannel` | 14 | `GET /api/channels`, `POST /api/channels`, `GET /api/channels/adapters` (+11 more) |
| `notifications` | 13 | `GET /api/notifications`, `POST /api/notifications`, `POST /api/notifications/preferences/check` (+10 more) |
| `number-trust` | 4 | `GET /api/phone-numbers/{number_id}/trust-profile`, `POST /api/phone-numbers/{number_id}/trust-profile/refresh`, `GET /api/v1/telephony/phone-numbers/{number_id}/trust-profile` (+1 more) |
| `organization-membership` | 11 | `POST /api/organizations/{organization_id}/invitations`, `POST /api/organizations/{organization_id}/invitations/accept`, `POST /api/organizations/{organization_id}/invitations/{invitation_id}/resend` (+8 more) |
| `organizations` | 9 | `GET /api/organizations`, `POST /api/organizations`, `GET /api/organizations/{organization_id}` (+6 more) |
| `outbox` | 5 | `GET /api/outbox`, `POST /api/outbox/test`, `GET /api/outbox/{event_id}` (+2 more) |
| `parity` | 3 | `GET /api/v1/parity/capabilities`, `GET /api/v1/parity/e2e/inspect`, `GET /api/v1/parity/integrations` |
| `payment-webhook` | 2 | `GET /api/webhooks/bkash`, `POST /api/webhooks/bkash` |
| `phone-numbers` | 12 | `GET /api/phone-numbers`, `POST /api/phone-numbers/provision`, `POST /api/phone-numbers/search` (+9 more) |
| `phone-numbers-lifecycle` | 5 | `PATCH /api/phone-numbers/{number_id}`, `DELETE /api/phone-numbers/{number_id}`, `POST /api/phone-numbers/{number_id}/configure` (+2 more) |
| `post-call-analysis` | 21 | `GET /api/analysis/backfill`, `POST /api/analysis/backfill`, `POST /api/analysis/backfill/preview` (+18 more) |
| `public-chat` | 2 | `GET /api/v1/public/chat/budget`, `POST /api/v1/public/chat/session` |
| `public-demo` | 4 | `GET /api/v1/public/demo`, `POST /api/v1/public/demo/call`, `POST /api/v1/public/demo/verification` (+1 more) |
| `public-home` | 8 | `GET /api/v1/public/analytics/summary`, `GET /api/v1/public/health`, `GET /api/v1/public/home` (+5 more) |
| `public-receipt` | 3 | `GET /r/{token}`, `POST /r/{token}/confirm`, `POST /r/{token}/corrections` |
| `public-site` | 5 | `POST /api/v1/public/contact-sales`, `GET /api/v1/public/site/manifest`, `GET /api/v1/public/site/pricing` (+2 more) |
| `public-use-cases` | 4 | `GET /api/v1/public/use-cases`, `GET /api/v1/public/use-cases/categories`, `GET /api/v1/public/use-cases/health` (+1 more) |
| `public-webhooks` | 1 | `POST /public/webhooks/{endpoint_id}` |
| `public-widget` | 8 | `GET /api/v1/public/widget/chat.js`, `GET /api/v1/public/widget/config`, `GET /api/v1/public/widget/embed.js` (+5 more) |
| `public-widget-keys` | 6 | `GET /api/v1/public-keys`, `POST /api/v1/public-keys`, `GET /api/v1/public-keys/{key_id}` (+3 more) |
| `qa` | 31 | `GET /api/qa/agents/{agent_id}/compare-versions`, `GET /api/qa/agents/{agent_id}/summary`, `GET /api/qa/analyst/patterns` (+28 more) |
| `queues` | 18 | `GET /api/queues`, `POST /api/queues`, `GET /api/queues/{queue_id}` (+15 more) |
| `recordings` | 7 | `GET /api/recordings`, `POST /api/recordings`, `POST /api/recordings/purge` (+4 more) |
| `retell-parity` | 39 | `GET /api/agent-transfers`, `POST /api/agent-transfers`, `POST /api/agent-transfers/{transfer_id}/transition` (+36 more) |
| `retention` | 9 | `GET /api/retention/policies`, `POST /api/retention/policies`, `GET /api/retention/policies/{policy_id}` (+6 more) |
| `reviews` | 9 | `GET /api/reviews`, `POST /api/reviews`, `GET /api/reviews/{case_id}` (+6 more) |
| `risk` | 6 | `GET /api/governance/risk`, `POST /api/governance/risk/assess`, `POST /api/governance/risk/{assessment_id}/approve` (+3 more) |
| `roi` | 11 | `GET /api/roi/baselines`, `POST /api/roi/baselines`, `POST /api/roi/calculate` (+8 more) |
| `routing` | 8 | `POST /api/routing/assign-next`, `GET /api/routing/decisions/{decision_id}`, `POST /api/routing/preview` (+5 more) |
| `salesforce` | 27 | `GET /api/integrations/salesforce/accounts`, `GET /api/integrations/salesforce/api-limits`, `POST /api/integrations/salesforce/bulk/writeback` (+24 more) |
| `scim` | 15 | `GET /scim/v2/{connection_id}/Groups`, `POST /scim/v2/{connection_id}/Groups`, `GET /scim/v2/{connection_id}/Groups/{group_id}` (+12 more) |
| `security` | 7 | `GET /api/security/approvals`, `POST /api/security/approvals`, `POST /api/security/approvals/{approval_id}/decision` (+4 more) |
| `share-links` | 6 | `GET /api/share-links`, `POST /api/share-links`, `DELETE /api/share-links/{link_id}` (+3 more) |
| `skills` | 8 | `GET /api/skills`, `POST /api/skills`, `PATCH /api/skills/{skill_id}` (+5 more) |
| `specialized-agents` | 4 | `GET /api/specialized-agents`, `GET /api/specialized-agents/{agent_type}`, `POST /api/specialized-agents/{agent_type}/execute` (+1 more) |
| `supervisor` | 8 | `POST /api/supervisor/agents/{user_id}/state`, `POST /api/supervisor/assignments/{assignment_id}/reassign`, `POST /api/supervisor/assignments/{assignment_id}/release` (+5 more) |
| `team` | 6 | `GET /api/team/audit`, `GET /api/team/users`, `POST /api/team/users` (+3 more) |
| `telephony` | 11 | `POST /telephony/ivr`, `POST /telephony/outbound-answer`, `POST /telephony/status` (+8 more) |
| `telephony-concurrency` | 4 | `GET /api/concurrency`, `PUT /api/concurrency/limits`, `POST /api/concurrency/sample` (+1 more) |
| `telephony-countries` | 3 | `GET /api/telephony/countries`, `PUT /api/telephony/countries`, `POST /api/telephony/countries/dry-run` |
| `telephony-trunks` | 8 | `GET /api/telephony/trunks`, `POST /api/telephony/trunks`, `GET /api/telephony/trunks/health` (+5 more) |
| `telnyx-voice` | 1 | `POST /telephony/telnyx/voice` |
| `tenant-admin` | 8 | `GET /api/organizations/{organization_id}/tenants`, `POST /api/organizations/{organization_id}/tenants`, `GET /api/tenants/{tenant_id}/hierarchy` (+5 more) |
| `tenant-membership` | 10 | `POST /api/tenants/{tenant_id}/invitations`, `POST /api/tenants/{tenant_id}/invitations/accept`, `POST /api/tenants/{tenant_id}/invitations/{invitation_id}/revoke` (+7 more) |
| `tenant-security` | 4 | `POST /api/tenants/{tenant_id}/feature-flags/evaluate`, `POST /api/tenants/{tenant_id}/residency`, `GET /api/tenants/{tenant_id}/security/posture` (+1 more) |
| `tenant-usage` | 2 | `GET /api/tenants/{tenant_id}/usage`, `POST /api/tenants/{tenant_id}/usage/check` |
| `testing-calls` | 3 | `GET /api/v1/testing/calls/readiness`, `GET /api/v1/testing/calls/runs`, `GET /api/v1/testing/calls/runs/{run_id}` |
| `testing-phone-calls` | 2 | `POST /api/v1/testing/phone-calls/run`, `GET /api/v1/testing/phone-calls/{run_id}` |
| `testing-simulation` | 23 | `POST /api/v1/testing/audio-simulations/run`, `POST /api/v1/testing/audio-simulations/transcription-check`, `GET /api/v1/testing/audio-simulations/{run_id}` (+20 more) |
| `testing-web-calls` | 3 | `POST /api/v1/testing/web-calls/sessions`, `GET /api/v1/testing/web-calls/sessions/{run_id}`, `POST /api/v1/testing/web-calls/sessions/{run_id}/events` |
| `tool-registry` | 8 | `GET /api/agents/{agent_id}/tools`, `POST /api/agents/{agent_id}/tools`, `GET /api/agents/{agent_id}/tools/{tool_id}` (+5 more) |
| `transfer-control` | 24 | `GET /api/calls/transfers/analytics/summary`, `POST /api/calls/transfers/bulk`, `DELETE /api/calls/transfers/cache` (+21 more) |
| `translation-agent` | 4 | `GET /api/translation/jobs`, `POST /api/translation/jobs`, `GET /api/translation/jobs/{execution_id}` (+1 more) |
| `trust` | 14 | `POST /api/trust/calls/{call_id}/promises/extract`, `POST /api/trust/calls/{call_id}/receipt`, `GET /api/trust/claim-checks` (+11 more) |
| `voice-catalog` | 3 | `GET /api/voices/catalog`, `POST /api/voices/clone`, `GET /api/voices/providers` |
| `voice-profiles` | 6 | `GET /api/agent/voice-profiles`, `POST /api/agent/voice-profiles`, `GET /api/agent/voice-profiles/{profile_id}` (+3 more) |
| `vonage-voice` | 3 | `GET /telephony/vonage/answer`, `POST /telephony/vonage/answer`, `POST /telephony/vonage/events` |
| `web-call-transport` | 1 | `POST /telephony/web/offer` |
| `web-calls-live` | 6 | `POST /api/public/web-calls`, `POST /api/web-calls`, `GET /api/web-calls/{call_id}` (+3 more) |
| `webhooks-lifecycle` | 33 | `GET /api/webhooks`, `POST /api/webhooks`, `POST /api/webhooks/bulk/delete` (+30 more) |
| `whatsapp-calling` | 6 | `GET /api/whatsapp-calling`, `POST /api/whatsapp-calling/call-button`, `POST /api/whatsapp-calling/call-permission` (+3 more) |
| `white-label` | 29 | `GET /api/whitelabel/assets`, `POST /api/whitelabel/assets`, `GET /api/whitelabel/assets/{asset_id}` (+26 more) |
| `white-label-tls` | 2 | `GET /api/platform/tls/ask`, `GET /api/platform/tls/status` |
| `white-label-widget` | 2 | `GET /api/whitelabel/public/widget/{public_key}/config`, `GET /api/whitelabel/public/widget/{public_key}/loader.js` |
| `workflow-events` | 8 | `GET /api/workflows/calls/{call_id}/context`, `GET /api/workflows/calls/{call_id}/executions`, `POST /api/workflows/calls/{call_id}/outcome-writeback` (+5 more) |
| `workflow-library` | 7 | `GET /api/workflow-library/catalog`, `POST /api/workflow-library/install`, `GET /api/workflow-library/installs` (+4 more) |
| `workflows` | 16 | `GET /api/workflows`, `POST /api/workflows`, `GET /api/workflows/{workflow_id}` (+13 more) |
| `workforce-management` | 42 | `GET /api/wfm/accuracy`, `GET /api/wfm/adherence`, `GET /api/wfm/adherence/exceptions` (+39 more) |
