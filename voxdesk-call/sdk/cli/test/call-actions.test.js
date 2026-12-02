"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

test("phone and web calls are explicit writes, with a phone idempotency key", async (t) => {
  const h = fixture(t);
  const phone = h.json({ to: "+12025550123", idempotency_key: "controlled-0001" });
  assert.equal(await run(["calls", "create", "phone", "--file", phone], h.io), 2);
  assert.equal(await run(["calls", "create", "phone", "--file", phone, "--dry-run"], h.io), 0);
  assert.equal(h.calls.length, 0);
  assert.equal(await run(["calls", "create", "phone", "--file", phone, "--yes"], h.io), 0);
  assert.equal(h.calls[0].url, "https://api.test/api/calls");
  assert.equal(JSON.parse(h.calls[0].init.body).idempotency_key, "controlled-0001");
  const web = h.json({ agent_id: "agent-1" });
  assert.equal(await run(["calls", "create", "web", "--file", web, "--yes"], h.io), 0);
  assert.equal(h.calls[1].url, "https://api.test/api/calls/web-calls");
});

test("invalid phone input, missing key, and web idempotency illusion are rejected", async (t) => {
  const h = fixture(t);
  for (const body of [{ to: "+12025550123" }, { to: "not-e164", idempotency_key: "abcdefgh" }]) {
    const file = h.json(body);
    assert.equal(await run(["calls", "create", "phone", "--file", file, "--yes"], h.io), 2);
  }
  const web = h.json({ agent_id: "agent", idempotency_key: "abcdefgh" });
  assert.equal(await run(["calls", "create", "web", "--file", web, "--yes"], h.io), 2);
  assert.equal(h.calls.length, 0);
});

test("call export forces JSON redaction and rejects signed recordings", async (t) => {
  const h = fixture(t);
  assert.equal(await run(["calls", "export", "--json"], h.io), 0);
  assert.deepEqual(JSON.parse(h.calls[0].init.body), { format: "json", redact_pii: true, sign_recordings: false });
  for (const body of [{ format: "csv" }, { redact_pii: false }, { sign_recordings: true }]) {
    const file = h.json(body);
    assert.equal(await run(["calls", "export", "--file", file], h.io), 2);
  }
  assert.equal(h.calls.length, 1);
});
