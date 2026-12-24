"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

test("number mutations require confirmation, match endpoint shape and dry runs do not send", async (t) => {
  const h = fixture(t), file = h.json({ number: "+12025550123", e164: "+12025550123" });
  const cases = [
    [["numbers", "buy", "--file", file], "/api/phone-numbers/provision"],
    [["numbers", "import", "--file", file], "/api/v1/telephony/phone-numbers"],
    [["numbers", "bind", "a/b", "--file", file], "/api/v1/telephony/phone-numbers/a%2Fb/bind-agent"],
    [["numbers", "release", "a"], "/api/phone-numbers/a/release"],
  ];
  for (const [args, endpoint] of cases) {
    assert.equal(await run(args, h.io), 2);
    assert.equal(await run([...args, "--dry-run", "--json"], h.io), 0);
    assert.equal(JSON.parse(h.output.at(-1)).sent, false);
    assert.equal(h.calls.length, 0);
    assert.equal(await run([...args, "--yes"], h.io), 0);
    const req = h.calls.pop();
    assert.equal(req.url, `https://api.test${endpoint}`);
    assert.equal(req.init.method, "POST");
  }
});
