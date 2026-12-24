"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { run } = require("../src/index");

function fixture(t) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "vox-cli-auth-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  const lines = [], errors = [], calls = [];
  const env = { HOME: home, VOXDESK_API_KEY: "vdk_secretvalue", VOXDESK_BASE_URL: "https://tenant.test" };
  const io = { env, out: (x) => lines.push(x), err: (x) => errors.push(x), fetch: async (...x) => { calls.push(x); return { ok: true, json: async () => ({}) }; } };
  return { home, env, io, lines, errors, calls };
}

test("login, local whoami, profile-bound request and logout", async (t) => {
  const f = fixture(t);
  assert.equal(await run(["auth", "login", "--profile", "work", "--json"], f.io), 0);
  assert.deepEqual(JSON.parse(f.lines[0]), { profile: "work", stored: true, verified: false });
  const file = path.join(f.home, ".config", "voxdesk", "credentials.json");
  assert.equal(fs.statSync(file).mode & 0o777, 0o600);
  assert.equal(fs.statSync(path.dirname(file)).mode & 0o777, 0o700);
  assert.equal(await run(["auth", "whoami", "--profile", "work", "--json"], f.io), 0);
  assert.equal(JSON.parse(f.lines[1]).verified, false);
  assert.equal(await run(["agents", "list", "--profile", "work"], { ...f.io, env: { HOME: f.home } }), 0);
  assert.equal(f.calls[0][1].headers.Authorization, "Bearer vdk_secretvalue");
  assert.equal(await run(["auth", "logout", "--profile", "work"], f.io), 0);
  assert.equal(await run(["auth", "whoami", "--profile", "work"], f.io), 2);
  assert.ok(!f.lines.concat(f.errors).join(" ").includes("vdk_secretvalue"));
});

test("profile origin mismatch is rejected before request", async (t) => {
  const f = fixture(t);
  assert.equal(await run(["auth", "login"], f.io), 0);
  assert.equal(await run(["agents", "list", "--profile", "default", "--base-url", "https://other.test"], f.io), 2);
  assert.equal(f.calls.length, 0);
});

test("insecure permissions and symlinked credential file are refused", async (t) => {
  const f = fixture(t);
  assert.equal(await run(["auth", "login"], f.io), 0);
  const file = path.join(f.home, ".config", "voxdesk", "credentials.json");
  fs.chmodSync(file, 0o644);
  assert.equal(await run(["auth", "whoami"], f.io), 2);
  fs.unlinkSync(file);
  fs.symlinkSync(path.join(f.home, "elsewhere"), file);
  assert.equal(await run(["auth", "login"], f.io), 2);
  assert.equal(f.calls.length, 0);
});

test("invalid profile names and insecure base origins are refused without echo", async (t) => {
  const f = fixture(t);
  assert.equal(await run(["auth", "login", "--profile", "../bad"], f.io), 2);
  assert.equal(await run(["auth", "login", "--base-url", "http://tenant.test"], f.io), 2);
  assert.ok(!f.errors.join(" ").includes(f.env.VOXDESK_API_KEY));
});
