"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

const id = "12345678-1234-1234-1234-123456789abc";
test("start, resume, launch and other unsupported actions fail before network access", async (t) => {
  const h = fixture(t);
  const commands = [
    ["ai-dialer", "batch", "start", id], ["ai-dialer", "batch", "resume", id],
    ["ai-dialer", "batch", "launch", id], ["ai-dialer", "batch", "pause", id],
    ["ai-dialer", "batch", "cancel", id], ["ai-dialer", "policy", "start", id],
    ["ai-dialer", "campaigns", "list"], ["ai-dialer", "batch", "contacts", "import", id],
  ];
  for (const command of commands) assert.equal(await run([...command, "--yes"], h.io), 2);
  assert.equal(h.calls.length, 0);
});
