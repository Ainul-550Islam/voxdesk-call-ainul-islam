"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { run } = require("../src/index");

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vox-cli-write-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "body.json");
  fs.writeFileSync(file, JSON.stringify({ name: "draft", target_version: 2 }));
  const calls = [], lines = [], errors = [];
  const io = { env: { VOXDESK_API_KEY: "vdk_test", VOXDESK_BASE_URL: "https://api.test" },
    out: (s) => lines.push(s), err: (s) => errors.push(s),
    fetch: async (url, init) => { calls.push({ url, init }); return { ok: true, json: async () => ({ id: "a" }) }; } };
  return { file, calls, lines, errors, io };
}

test("each implemented mutation requires confirmation and dry run never calls API", async (t) => {
  const f = fixture(t);
  const cases = [
    [["agents", "create", "--file", f.file], "POST", "/api/agents"],
    [["agents", "update", "a", "--file", f.file], "PUT", "/api/agents/a"],
    [["agents", "publish", "a"], "POST", "/api/agents/a/publish"],
    [["agents", "rollback", "a", "--file", f.file], "POST", "/api/agents/a/rollback"],
    [["agents", "delete", "a"], "DELETE", "/api/v1/agents/a"],
    [["agents", "import", "--file", f.file], "POST", "/api/agents/import?apply=true"],
  ];
  for (const [args, method, url] of cases) {
    assert.equal(await run(args, f.io), 2);
    assert.equal(await run([...args, "--dry-run", "--json"], f.io), 0);
    const plan = JSON.parse(f.lines.at(-1));
    assert.deepEqual(plan, { dry_run: true, method, path: url, sent: false });
    assert.equal(f.calls.length, 0);
    assert.equal(await run([...args, "--yes"], f.io), 0);
    const sent = f.calls.pop();
    assert.equal(sent.url, `https://api.test${url}`);
    assert.equal(sent.init.method, method);
    if (args.includes("--file")) assert.deepEqual(JSON.parse(sent.init.body), { name: "draft", target_version: 2 });
  }
});

test("invalid JSON and contradictory confirmation flags do not send", async (t) => {
  const f = fixture(t);
  fs.writeFileSync(f.file, "[1,2]");
  assert.equal(await run(["agents", "create", "--file", f.file, "--yes"], f.io), 2);
  assert.equal(await run(["agents", "publish", "x", "--yes", "--dry-run"], f.io), 2);
  assert.equal(f.calls.length, 0);
});
