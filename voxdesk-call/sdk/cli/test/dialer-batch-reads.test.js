"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

const id = "12345678-1234-1234-1234-123456789abc";
test("legacy batch GET commands use the reconstructed endpoints", async (t) => {
  const h = fixture(t);
  const cases = [
    [["ai-dialer", "batch", "list"], "/api/batch-calls"],
    [["ai-dialer", "batch", "get", id], `/api/batch-calls/${id}`],
    [["ai-dialer", "batch", "analytics", id], `/api/batch-calls/${id}/analytics`],
    [["ai-dialer", "batch", "contacts", "list", id], `/api/batch-calls/${id}/recipients`],
  ];
  for (const [args, route] of cases) {
    assert.equal(await run([...args, "--json"], h.io), 0);
    const call = h.calls.at(-1);
    assert.equal(call.url, `https://api.test${route}`);
    assert.equal(call.init.method, "GET");
    assert.equal(call.init.body, undefined);
  }
  assert.equal(h.calls.length, cases.length);
});
