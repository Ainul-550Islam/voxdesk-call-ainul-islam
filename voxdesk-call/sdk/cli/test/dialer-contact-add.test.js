"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

const id = "12345678-1234-1234-1234-123456789abc";
test("contact addition requires confirmation, screening and duplicate skipping", async (t) => {
  const h = fixture(t), file = h.json({ recipients: [{ phone: "+12025550123", name: "Test" }] });
  assert.equal(await run(["ai-dialer", "batch", "contacts", "add", id, "--file", file], h.io), 2);
  assert.equal(await run(["ai-dialer", "batch", "contacts", "add", id, "--file", file, "--yes"], h.io), 0);
  assert.equal(h.calls[0].url, `https://api.test/api/batch-calls/${id}/recipients`);
  assert.deepEqual(JSON.parse(h.calls[0].init.body), { recipients: [{ phone: "+12025550123", name: "Test" }], check_dnc: true, skip_duplicates: true });
});

test("contact addition rejects invalid numbers, empty lists and unsafe flags", async (t) => {
  const h = fixture(t);
  for (const body of [{ recipients: [] }, { recipients: [{ phone: "2025550123" }] },
    { recipients: [{ phone: "+12025550123" }], check_dnc: false },
    { recipients: [{ phone: "+12025550123" }], skip_duplicates: false }]) {
    const file = h.json(body);
    assert.equal(await run(["ai-dialer", "batch", "contacts", "add", id, "--file", file, "--yes"], h.io), 2);
  }
  assert.equal(h.calls.length, 0);
});
