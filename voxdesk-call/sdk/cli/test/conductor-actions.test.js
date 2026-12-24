"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

test("ask maps to the existing selected-call investigation endpoint", async (t) => {
  const h = fixture(t), file = h.json({ call_ids: ["7a4f42f1-bc17-4b03-977c-24aefb972087"], question: "What failed?" });
  assert.equal(await run(["conductor", "ask", "--file", file], h.io), 0);
  assert.equal(h.calls[0].url, "https://api.test/api/v1/conductor/investigate-calls");
  assert.equal(h.calls[0].init.method, "POST");
});

test("propose and apply require explicit confirmation and reject auto-deploy flags", async (t) => {
  const h = fixture(t), file = h.json({ request_text: "Make a draft suggestion" });
  assert.equal(await run(["conductor", "propose", "--file", file], h.io), 2);
  assert.equal(await run(["conductor", "propose", "--file", file, "--yes"], h.io), 0);
  assert.equal(h.calls[0].url, "https://api.test/api/v1/conductor/proposals");
  assert.equal(await run(["conductor", "apply", "proposal", "--yes"], h.io), 0);
  assert.equal(h.calls[1].url, "https://api.test/api/v1/conductor/proposals/proposal/apply");
  assert.deepEqual(JSON.parse(h.calls[1].init.body), {});
  const dangerous = h.json({ auto_deploy: true });
  assert.equal(await run(["conductor", "apply", "proposal", "--file", dangerous, "--yes"], h.io), 2);
  assert.equal(h.calls.length, 2);
});
