"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

test("ambiguous side-effecting requests are sent at most once per invocation", async (t) => {
  const h = fixture(t);
  for (const [args, body] of [
    [["calls", "create", "phone"], { to: "+12025550123", idempotency_key: "phone-test-123" }],
    [["calls", "create", "web"], { agent_id: "a" }],
    [["numbers", "buy"], { e164: "+12025550123" }],
    [["conductor", "propose"], { request_text: "inspect" }],
  ]) {
    let attempts = 0;
    h.io.fetch = async () => { attempts++; throw new Error("connection lost"); };
    assert.equal(await run([...args, "--file", h.json(body), "--yes"], h.io), 1);
    assert.equal(attempts, 1);
    assert.match(h.errors.at(-1), /reconcile before retry/);
  }
});
