"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

test("invalid UUIDs cannot create paths or trigger network access", async (t) => {
  const h = fixture(t);
  for (const value of ["..", "bad/id", "123", "12345678-1234-1234-1234-123456789abc?x=1", "00000000-0000-0000-0000-00000000000g"]) {
    assert.equal(await run(["ai-dialer", "batch", "get", value], h.io), 2);
    assert.equal(await run(["ai-dialer", "policy", "precheck", value], h.io), 2);
  }
  assert.equal(h.calls.length, 0);
});

test("valid uppercase UUIDs are canonicalized for URLs", async (t) => {
  const h = fixture(t), id = "ABCDEF01-1234-5678-9ABC-ABCDEF012345";
  assert.equal(await run(["ai-dialer", "batch", "get", id], h.io), 0);
  assert.equal(h.calls[0].url, `https://api.test/api/batch-calls/${id.toLowerCase()}`);
});
