"use strict";
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vox-cli-actions-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const calls = [], output = [], errors = [];
  const io = { env: { VOXDESK_API_KEY: "vdk_testkey", VOXDESK_BASE_URL: "https://api.test" },
    fetch: async (url, init) => { calls.push({ url, init }); return { ok: true, status: 200, json: async () => ({ ok: true }) }; },
    out: (line) => output.push(line), err: (line) => errors.push(line) };
  const json = (data) => { const file = path.join(dir, "request.json"); fs.writeFileSync(file, JSON.stringify(data)); return file; };
  return { dir, calls, output, errors, io, json };
}
module.exports = { fixture };
