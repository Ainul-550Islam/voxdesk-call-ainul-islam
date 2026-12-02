"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");

function harness() {
  const calls = [], lines = [], errors = [];
  return { calls, lines, errors, io: {
    env: { VOXDESK_API_KEY: "vdk_test", VOXDESK_BASE_URL: "https://api.test" },
    fetch: async (url, init) => { calls.push({ url, init }); return { ok: true, json: async () => ({ ok: true }) }; },
    out: (line) => lines.push(line), err: (line) => errors.push(line),
  } };
}

test("implemented commands emit expected method, path and request body", async () => {
  const cases = [
    [["agents", "list"], "GET", "/api/agents", undefined],
    [["agents", "get", "a/b"], "GET", "/api/agents/a%2Fb", undefined],
    [["agents", "export", "a"], "GET", "/api/agents/a/export", undefined],
    [["numbers", "list"], "GET", "/api/phone-numbers", undefined],
    [["numbers", "get", "1"], "GET", "/api/v1/telephony/phone-numbers/1", undefined],
    [["numbers", "search", "us"], "POST", "/api/phone-numbers/search", { country: "US" }],
    [["calls", "list"], "GET", "/api/calls", undefined],
    [["calls", "get", "c"], "GET", "/api/calls/c", undefined],
    [["knowledge", "list"], "GET", "/api/knowledge/documents", undefined],
    [["knowledge", "get", "doc"], "GET", "/api/knowledge/documents/doc", undefined],
    [["knowledge", "search", "refund", "policy"], "POST", "/api/knowledge/search", { query: "refund policy" }],
    [["analytics", "overview"], "GET", "/api/analytics/overview", undefined],
    [["analytics", "query"], "POST", "/api/v1/analytics/query", {}],
    [["conductor", "list"], "GET", "/api/v1/conductor/proposals", undefined],
    [["conductor", "get", "p"], "GET", "/api/v1/conductor/proposals/p", undefined],
    [["workflows", "catalog"], "GET", "/api/workflow-library/catalog", undefined],
  ];
  for (const [args, method, path, body] of cases) {
    const h = harness();
    assert.equal(await run([...args, "--json"], h.io), 0, args.join(" "));
    assert.equal(h.calls[0].url, `https://api.test${path}`);
    assert.equal(h.calls[0].init.method, method);
    assert.deepEqual(h.calls[0].init.body === undefined ? undefined : JSON.parse(h.calls[0].init.body), body);
    assert.deepEqual(JSON.parse(h.lines[0]), { ok: true });
  }
});

test("unsupported and ambiguous commands and unsafe identifiers fail without fetch", async () => {
  const h = harness();
  for (const args of [["numbers", "buy"], ["calls", "create"], ["conductor", "apply", "x"], ["agents", "get", ".."], ["agents", "list", "extra"], ["numbers", "search", "USA"]]) {
    assert.equal(await run(args, h.io), 2);
  }
  assert.equal(h.calls.length, 0);
});
