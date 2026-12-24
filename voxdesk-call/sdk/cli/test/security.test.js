"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { run } = require("../src/index");

function setup(fetch) {
  const lines = [], errors = [];
  return { lines, errors, io: { fetch, out: (s) => lines.push(s), err: (s) => errors.push(s), env: {
    VOXDESK_API_KEY: "secret_token", VOXDESK_BASE_URL: "https://api.test",
  } } };
}

test("no default endpoint, HTTPS only and explicit redirect refusal", async () => {
  let calls = 0, options;
  const h = setup(async (_url, init) => { calls++; options = init; return { ok: true, json: async () => ({}) }; });
  assert.equal(await run(["agents", "list"], { ...h.io, env: { VOXDESK_API_KEY: "secret_token" } }), 2);
  for (const url of ["http://api.test", "https://u:p@api.test", "https://api.test/base", "https://api.test?key=1"]) {
    assert.equal(await run(["agents", "list", "--base-url", url], h.io), 2);
  }
  assert.equal(calls, 0);
  assert.equal(await run(["agents", "list"], h.io), 0);
  assert.equal(options.redirect, "error");
  assert.equal(options.headers.Authorization, "Bearer secret_token");
});

test("upstream response, network errors and output do not echo current credential", async () => {
  const h = setup(async () => ({ ok: false, status: 403, statusText: "secret_token", json: async () => ({ detail: "secret_token" }) }));
  assert.equal(await run(["calls", "list"], h.io), 1);
  h.io.fetch = async () => { throw new Error("secret_token"); };
  assert.equal(await run(["calls", "list"], h.io), 1);
  h.io.fetch = async () => ({ ok: true, json: async () => ({ secret: "secret_token" }) });
  assert.equal(await run(["calls", "list", "--json"], h.io), 0);
  assert.equal(JSON.parse(h.lines[0]).secret, "[REDACTED]");
  assert.ok(!h.lines.concat(h.errors).join(" ").includes("secret_token"));
});

test("redaction does not corrupt numeric JSON values", async () => {
  const h = setup(async () => ({ ok: true, json: async () => ({ total: 123, value: "123" }) }));
  h.io.env.VOXDESK_API_KEY = "123";
  assert.equal(await run(["calls", "list", "--json"], h.io), 0);
  assert.deepEqual(JSON.parse(h.lines[0]), { total: 123, value: "[REDACTED]" });
});

test("unsupported flags or missing base values fail without fetch", async () => {
  let calls = 0;
  const h = setup(async () => { calls++; });
  for (const args of [["agents", "list", "--base-url"], ["agents", "list", "--base-url", "--json"], ["agents", "list", "--yes"], ["agents", "get", "../other"]]) {
    assert.equal(await run(args, h.io), 2);
  }
  assert.equal(calls, 0);
});
