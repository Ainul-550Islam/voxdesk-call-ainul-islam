"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

test("ambiguous network and unreadable success do not imply a write failed or succeeded", async (t) => {
  const h = fixture(t), file = h.json({ e164: "+12025550123" });
  h.io.fetch = async () => { throw new Error("private transport detail"); };
  assert.equal(await run(["numbers", "buy", "--file", file, "--yes"], h.io), 1);
  assert.match(h.errors.at(-1), /outcome may be unknown/);
  assert.doesNotMatch(h.errors.at(-1), /private transport detail/);
  h.io.fetch = async () => ({ ok: true, status: 200, json: async () => { throw new Error("bad JSON"); } });
  assert.equal(await run(["numbers", "buy", "--file", file, "--yes"], h.io), 1);
  assert.match(h.errors.at(-1), /outcome may be unknown/);
});

test("204 is a successful empty response", async (t) => {
  const h = fixture(t);
  h.io.fetch = async () => ({ ok: true, status: 204 });
  assert.equal(await run(["knowledge", "delete", "x", "--yes", "--json"], h.io), 0);
  assert.equal(JSON.parse(h.output.at(-1)), null);
});
