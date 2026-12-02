"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");
const { validateBatchBody } = require("../src/commands/batch-dialer-guards");

const id = "12345678-1234-1234-1234-123456789abc";
test("contact count bound matches the backend request limit", async (t) => {
  const h = fixture(t);
  const recipients = Array.from({ length: 5000 }, () => ({ phone: "+12025550123" }));
  let file = h.json({ recipients });
  assert.equal(await run(["ai-dialer", "batch", "contacts", "add", id, "--file", file, "--yes"], h.io), 0);
  file = h.json({ recipients: [...recipients, { phone: "+12025550123" }] });
  assert.equal(await run(["ai-dialer", "batch", "contacts", "add", id, "--file", file, "--yes"], h.io), 2);
  assert.equal(h.calls.length, 1);
});

test("guards do not mutate input and reject invalid validation modes", () => {
  const input = Object.freeze({ name: "x", agent_id: "a", idempotency_key: "abcdefgh" });
  const output = validateBatchBody("batchCreate", input);
  assert.equal(Object.hasOwn(input, "check_dnc"), false);
  assert.equal(output.check_dnc, true);
  assert.throws(() => validateBatchBody("unknown", input));
});
