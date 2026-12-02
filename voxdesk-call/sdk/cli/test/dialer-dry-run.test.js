"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

const id = "12345678-1234-1234-1234-123456789abc";
test("dry runs never send request bodies or invoke fetch", async (t) => {
  const h = fixture(t);
  const file = h.json({ name: "confidential synthetic name", agent_id: "agent", idempotency_key: "abcdefgh" });
  assert.equal(await run(["ai-dialer", "batch", "create", "--file", file, "--dry-run", "--json"], h.io), 0);
  const plan = JSON.parse(h.output.at(-1));
  assert.deepEqual(plan, { dry_run: true, method: "POST", path: "/api/batch-calls", sent: false });
  assert.doesNotMatch(h.output.at(-1), /confidential synthetic name/);
  const contacts = h.json({ recipients: [{ phone: "+12025550123" }] });
  assert.equal(await run(["ai-dialer", "batch", "contacts", "add", id, "--file", contacts, "--dry-run"], h.io), 0);
  assert.equal(h.calls.length, 0);
});

test("conflicting flags and read dry run are rejected", async (t) => {
  const h = fixture(t), file = h.json({ name: "x", agent_id: "a", idempotency_key: "abcdefgh" });
  assert.equal(await run(["ai-dialer", "batch", "create", "--file", file, "--yes", "--dry-run"], h.io), 2);
  assert.equal(await run(["ai-dialer", "batch", "list", "--dry-run"], h.io), 2);
  assert.equal(h.calls.length, 0);
});
