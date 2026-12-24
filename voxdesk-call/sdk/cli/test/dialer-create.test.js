"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

function valid() { return { name: "Draft batch", agent_id: "synthetic-agent", idempotency_key: "batch-test-001", recipients: [{ phone: "+12025550123" }] }; }
test("create needs confirmation and adds DNC screening to the submitted payload", async (t) => {
  const h = fixture(t), file = h.json(valid());
  assert.equal(await run(["ai-dialer", "batch", "create", "--file", file], h.io), 2);
  assert.equal(h.calls.length, 0);
  assert.equal(await run(["ai-dialer", "batch", "create", "--file", file, "--yes"], h.io), 0);
  assert.equal(h.calls.length, 1);
  assert.equal(h.calls[0].url, "https://api.test/api/batch-calls");
  assert.equal(h.calls[0].init.method, "POST");
  assert.deepEqual(JSON.parse(h.calls[0].init.body), { ...valid(), check_dnc: true });
});

test("create rejects schedules, missing key and disabled screening", async (t) => {
  const h = fixture(t);
  for (const body of [{ ...valid(), scheduled_at: "2030-01-01T00:00:00Z" }, { ...valid(), idempotency_key: "" },
    { ...valid(), check_dnc: false }, { ...valid(), check_dnc: "true" }, { ...valid(), agent_id: " " }]) {
    const file = h.json(body);
    assert.equal(await run(["ai-dialer", "batch", "create", "--file", file, "--yes"], h.io), 2);
  }
  assert.equal(h.calls.length, 0);
});
