"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

const id = "12345678-1234-1234-1234-123456789abc";
test("CC2 policy commands only map to GET endpoints", async (t) => {
  const h = fixture(t);
  for (const action of ["get", "precheck", "pacing", "abandonment", "contacts", "attempts"]) {
    assert.equal(await run(["ai-dialer", "policy", action, id, "--json"], h.io), 0);
    const call = h.calls.at(-1);
    assert.equal(call.init.method, "GET");
    assert.equal(call.url, `https://api.test/api/cc2/dialer/policies/${id}${action === "get" ? "" : `/${action}`}`);
  }
  assert.equal(h.calls.length, 6);
});
