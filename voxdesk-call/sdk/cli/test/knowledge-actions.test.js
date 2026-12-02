"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { run } = require("../src/index");
const { fixture } = require("../test-support/harness");

test("multipart upload is explicit and lets fetch set the boundary", async (t) => {
  const h = fixture(t), file = path.join(h.dir, "guide.txt");
  fs.writeFileSync(file, "knowledge fixture");
  assert.equal(await run(["knowledge", "upload", "--file", file], h.io), 2);
  assert.equal(await run(["knowledge", "upload", "--file", file, "--dry-run"], h.io), 0);
  assert.equal(h.calls.length, 0);
  assert.equal(await run(["knowledge", "upload", "--file", file, "--yes"], h.io), 0);
  const req = h.calls[0];
  assert.equal(req.url, "https://api.test/api/knowledge/documents");
  assert.equal(req.init.headers["Content-Type"], undefined);
  assert.ok(req.init.body instanceof FormData);
  assert.equal(req.init.body.get("file").name, "guide.txt");
  assert.equal(await req.init.body.get("file").text(), "knowledge fixture");
});

test("crawl, reindex and soft-delete use the existing routes", async (t) => {
  const h = fixture(t), file = h.json({ url: "https://public.test/", max_depth: 0 });
  const cases = [
    [["knowledge", "crawl", "--file", file, "--yes"], "/api/knowledge/urls", "POST"],
    [["knowledge", "sync", "doc", "--yes"], "/api/knowledge/documents/doc/reindex", "POST"],
    [["knowledge", "delete", "doc", "--yes"], "/api/knowledge/documents/doc", "DELETE"],
  ];
  for (const [args, endpoint, method] of cases) {
    assert.equal(await run(args, h.io), 0);
    const request = h.calls.pop();
    assert.equal(request.url, `https://api.test${endpoint}`);
    assert.equal(request.init.method, method);
  }
});

test("oversized, symlink and non-file upload input is refused", async (t) => {
  const h = fixture(t), file = path.join(h.dir, "large.bin"), link = path.join(h.dir, "link.bin");
  fs.writeFileSync(file, "x");
  fs.truncateSync(file, 10 * 1024 * 1024 + 1);
  fs.symlinkSync(file, link);
  for (const input of [file, link, h.dir]) {
    assert.equal(await run(["knowledge", "upload", "--file", input, "--yes"], h.io), 2);
  }
  assert.equal(h.calls.length, 0);
});
