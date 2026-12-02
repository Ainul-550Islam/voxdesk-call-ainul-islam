"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

const id = "12345678-1234-1234-1234-123456789abc";
test("failed writes are not retried and response details are not echoed", async (t) => {
  const h = fixture(t), file = h.json({ recipients: [{ phone: "+12025550123" }] });
  let attempts = 0;
  h.io.fetch = async () => { attempts += 1; throw new Error("fake secret and phone"); };
  assert.equal(await run(["ai-dialer", "batch", "contacts", "add", id, "--file", file, "--yes"], h.io), 1);
  assert.equal(attempts, 1);
  assert.match(h.errors.at(-1), /outcome may be unknown/);
  assert.doesNotMatch(h.errors.join(" "), /fake secret|12025550123/);
});

test("HTTP errors do not echo arbitrary server payloads or retry", async (t) => {
  const h = fixture(t), file = h.json({ name: "batch", agent_id: "agent", idempotency_key: "abcdefgh" });
  let attempts = 0;
  h.io.fetch = async () => { attempts += 1; return { ok: false, status: 503, json: async () => ({ secret: "sensitive" }) }; };
  assert.equal(await run(["ai-dialer", "batch", "create", "--file", file, "--yes"], h.io), 1);
  assert.equal(attempts, 1);
  assert.doesNotMatch(h.errors.join(" "), /sensitive/);
});
