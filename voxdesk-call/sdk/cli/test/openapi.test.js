"use strict";
// Contract presence test, not a live server or schema-conformance test.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { route } = require("../src/index");
const contract = path.resolve(__dirname, "../../../contracts/openapi.json");

test("implemented request methods correspond to reconstructed OpenAPI operations", { skip: !fs.existsSync(contract) }, () => {
  const paths = JSON.parse(fs.readFileSync(contract, "utf8")).paths;
  const cases = [
    [["agents", "list"], "/api/agents"], [["agents", "create"], "/api/agents"],
    [["agents", "get", "x"], "/api/agents/{agent_id}"], [["agents", "update", "x"], "/api/agents/{agent_id}"],
    [["agents", "publish", "x"], "/api/agents/{agent_id}/publish"], [["agents", "rollback", "x"], "/api/agents/{agent_id}/rollback"],
    [["agents", "export", "x"], "/api/agents/{agent_id}/export"], [["agents", "delete", "x"], "/api/v1/agents/{agent_id}"],
    [["agents", "import"], "/api/agents/import"], [["numbers", "list"], "/api/phone-numbers"],
    [["numbers", "get", "x"], "/api/v1/telephony/phone-numbers/{phone_number_id}"], [["numbers", "search", "US"], "/api/phone-numbers/search"],
    [["calls", "list"], "/api/calls"], [["calls", "get", "x"], "/api/calls/{call_id}"],
    [["knowledge", "list"], "/api/knowledge/documents"], [["knowledge", "get", "x"], "/api/knowledge/documents/{document_id}"],
    [["knowledge", "search", "x"], "/api/knowledge/search"], [["analytics", "overview"], "/api/analytics/overview"],
    [["analytics", "query"], "/api/v1/analytics/query"], [["conductor", "list"], "/api/v1/conductor/proposals"],
    [["conductor", "get", "x"], "/api/v1/conductor/proposals/{proposal_id}"], [["workflows", "catalog"], "/api/workflow-library/catalog"],
    [["numbers", "buy"], "/api/phone-numbers/provision"], [["numbers", "import"], "/api/v1/telephony/phone-numbers"],
    [["numbers", "bind", "x"], "/api/v1/telephony/phone-numbers/{phone_number_id}/bind-agent"], [["numbers", "release", "x"], "/api/phone-numbers/{number_id}/release"],
    [["calls", "create", "phone"], "/api/calls"], [["calls", "create", "web"], "/api/calls/web-calls"], [["calls", "export"], "/api/calls/export"],
    [["knowledge", "upload"], "/api/knowledge/documents"], [["knowledge", "crawl"], "/api/knowledge/urls"],
    [["knowledge", "sync", "x"], "/api/knowledge/documents/{document_id}/reindex"], [["knowledge", "delete", "x"], "/api/knowledge/documents/{document_id}"],
    [["conductor", "ask"], "/api/v1/conductor/investigate-calls"], [["conductor", "propose"], "/api/v1/conductor/proposals"],
    [["conductor", "apply", "x"], "/api/v1/conductor/proposals/{proposal_id}/apply"],
    [["ai-dialer", "batch", "list"], "/api/batch-calls"], [["ai-dialer", "batch", "create"], "/api/batch-calls"],
    [["ai-dialer", "batch", "get", "12345678-1234-1234-1234-123456789abc"], "/api/batch-calls/{batch_id}"],
    [["ai-dialer", "batch", "analytics", "12345678-1234-1234-1234-123456789abc"], "/api/batch-calls/{batch_id}/analytics"],
    [["ai-dialer", "batch", "contacts", "list", "12345678-1234-1234-1234-123456789abc"], "/api/batch-calls/{batch_id}/recipients"],
    [["ai-dialer", "batch", "contacts", "add", "12345678-1234-1234-1234-123456789abc"], "/api/batch-calls/{batch_id}/recipients"],
    ...["get", "precheck", "pacing", "abandonment", "contacts", "attempts"].map((operation) => [
      ["ai-dialer", "policy", operation, "12345678-1234-1234-1234-123456789abc"],
      `/api/cc2/dialer/policies/{policy_id}${operation === "get" ? "" : `/${operation}`}`,
    ]),
  ];
  for (const [args, openapiPath] of cases) {
    const command = route(args);
    assert.ok(paths[openapiPath]?.[command.method.toLowerCase()], `${args.join(" ")} absent`);
  }
});
