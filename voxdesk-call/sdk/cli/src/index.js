"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { validateBody } = require("./commands/payload");
const { CliError, origin, request } = require("./http");
const auth = require("./auth");
const { arity, spec } = require("./commands/common");
const modules = {
  agents: require("./commands/agents"), numbers: require("./commands/numbers"),
  calls: require("./commands/calls"), knowledge: require("./commands/knowledge"),
  analytics: require("./commands/analytics"), conductor: require("./commands/conductor"),
  "ai-dialer": require("./commands/ai-dialer"),
};

function usage() {
  return [
    "voxdesk <resource> <action> [arguments] [options]",
    "  auth login|logout|whoami",
    "  agents list|get|create|update|publish|rollback|delete|export|import",
    "  numbers list|get|search|buy|import|bind|release",
    "  calls list|get|create phone|create web|export",
    "  knowledge list|get|search|upload|crawl|sync|delete",
    "  analytics overview|query; conductor list|get|ask|propose|apply; workflows catalog",
    "  ai-dialer batch list|get|create|analytics|contacts list|contacts add",
    "  ai-dialer policy get|precheck|pacing|abandonment|contacts|attempts (read only)",
    "  Batch start/resume/launch are intentionally unavailable in this draft.",
    "  --base-url <HTTPS origin>  --profile <name>  --json",
    "  --file <JSON file>  --yes  --dry-run  --help",
    "Writes require --yes; --dry-run describes a write without sending it.",
    "Login saves VOXDESK_API_KEY in a local plaintext POSIX 0600 profile file.",
  ].join("\n");
}

function parseArgs(argv) {
  const positional = [], flags = {};
  const valueFlags = { "--base-url": "baseUrl", "--profile": "profile", "--file": "file" };
  let endFlags = false;
  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i];
    if (!endFlags && token === "--") { endFlags = true; continue; }
    if (!endFlags && ["--json", "--help", "-h", "--yes", "--dry-run"].includes(token)) {
      const name = ({ "--json": "json", "--help": "help", "-h": "help", "--yes": "yes", "--dry-run": "dryRun" })[token];
      if (flags[name]) throw new CliError("arguments", `duplicate flag: ${token}`, 2);
      flags[name] = true; continue;
    }
    const equal = !endFlags ? token.indexOf("=") : -1;
    const key = equal >= 0 ? token.slice(0, equal) : token;
    if (!endFlags && Object.hasOwn(valueFlags, key)) {
      const value = equal >= 0 ? token.slice(equal + 1) : argv[++i];
      if (!value || value.startsWith("--") || flags[valueFlags[key]] !== undefined) throw new CliError("arguments", `missing or duplicate value for ${key}`, 2);
      flags[valueFlags[key]] = value; continue;
    }
    if (!endFlags && token.startsWith("-")) throw new CliError("unknown_flag", `unknown flag: ${token}`, 2);
    positional.push(token);
  }
  return { positional, flags };
}

function route(positional) {
  const [resource, action, ...args] = positional;
  let command;
  if (resource === "workflows" && action === "catalog") { arity(args, 0); command = spec("GET", "/api/workflow-library/catalog"); }
  else if (Object.hasOwn(modules, resource)) command = modules[resource].resolve(action, args);
  if (!command) throw new CliError("unknown_command", "unknown or unsupported command", 2);
  const actualPath = command.path;
  // Preserve the original exported route(...).path(id) interface.
  return { ...command, args, path: () => actualPath };
}

function readBytes(file, maxBytes) {
  let fd;
  try {
    const flags = fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0) | (fs.constants.O_NONBLOCK || 0);
    fd = fs.openSync(file, flags);
    const stat = fs.fstatSync(fd);
    if (!stat.isFile() || stat.size > maxBytes) throw new Error("file size");
    const buffer = Buffer.alloc(maxBytes + 1);
    let offset = 0, n;
    while (offset < buffer.length && (n = fs.readSync(fd, buffer, offset, buffer.length - offset, null)) > 0) offset += n;
    if (offset > maxBytes) throw new Error("file size");
    return buffer.subarray(0, offset);
  } catch { throw new CliError("input_file", "cannot safely read input file or size limit exceeded", 2); }
  finally { if (fd !== undefined) fs.closeSync(fd); }
}
function readJsonObject(file) {
  let data;
  try { data = JSON.parse(readBytes(file, 1024 * 1024).toString("utf8")); }
  catch (e) {
    if (e instanceof CliError) throw e;
    throw new CliError("input_file", "cannot parse JSON object file", 2);
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) throw new CliError("input_file", "JSON input must be an object", 2);
  return data;
}
function readUpload(file) {
  const name = path.basename(file);
  if (!name || name === "." || name === ".." || /[\x00-\x1f\x7f]/.test(name)) throw new CliError("input_file", "invalid upload filename", 2);
  const bytes = readBytes(file, 10 * 1024 * 1024);
  const form = new FormData();
  form.append("file", new Blob([bytes], { type: "application/octet-stream" }), name);
  return form;
}

function renderTable(rows, columns) {
  if (!rows.length) return "(empty)";
  const widths = columns.map((column) => Math.max(column.length, ...rows.map((row) => String(row[column] == null ? "" : row[column]).length)));
  const line = (values) => values.map((value, index) => String(value).padEnd(widths[index])).join("  ");
  return [line(columns), line(widths.map((width) => "-".repeat(width))), ...rows.map((row) => line(columns.map((column) => row[column] == null ? "" : row[column])))].join("\n");
}

function safeOutput(text, secret) { return secret ? String(text).split(secret).join("[REDACTED]") : String(text); }
function redactValue(value, secret) {
  if (typeof value === "string") return safeOutput(value, secret);
  if (Array.isArray(value)) return value.map((item) => redactValue(item, secret));
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [safeOutput(key, secret), redactValue(item, secret)]));
  }
  return value;
}

async function run(argv, io) {
  const out = io.out || (() => {}), err = io.err || (() => {}), env = io.env || {};
  try {
    const { positional, flags } = parseArgs(argv);
    if (flags.help || positional.length === 0) { out(usage()); return flags.help ? 0 : 2; }
    const name = auth.profileName(flags.profile || "default");
    if (positional[0] === "auth") {
      const [, action, ...args] = positional; arity(args, 0);
      if (flags.file || flags.yes || flags.dryRun) throw new CliError("arguments", "unsupported auth option", 2);
      if (action === "login") {
        auth.login(env, name, flags.baseUrl || env.VOXDESK_BASE_URL);
        const secret = env.VOXDESK_API_KEY || env.VOXDESK_TOKEN;
        out(flags.json ? JSON.stringify(redactValue({ profile: name, stored: true, verified: false }, secret)) : safeOutput(`Profile ${name} saved locally; credentials were not verified.`, secret));
        return 0;
      }
      if (action === "logout") {
        const existing = auth.getProfile(env, name);
        const removed = auth.logout(env, name);
        const secret = existing?.apiKey || env.VOXDESK_API_KEY || env.VOXDESK_TOKEN;
        out(flags.json ? JSON.stringify(redactValue({ profile: name, removed }, secret)) : safeOutput(`Profile ${name}: ${removed ? "removed locally" : "not found"}.`, secret));
        return 0;
      }
      if (action === "whoami") {
        const profile = auth.getProfile(env, name);
        if (!profile) throw new CliError("profile", "profile not found", 2);
        out(flags.json ? JSON.stringify(redactValue({ profile: name, base_url: profile.baseUrl, verified: false }, profile.apiKey)) : safeOutput(`Profile ${name} — ${profile.baseUrl} (local only; not verified)`, profile.apiKey));
        return 0;
      }
      throw new CliError("unknown_command", "unknown or unsupported auth command", 2);
    }
    const command = route(positional);
    const pathname = command.path();
    if (flags.file && command.bodyMode === "none") throw new CliError("arguments", "--file is not supported for this command", 2);
    if ((flags.yes || flags.dryRun) && !command.mutation) throw new CliError("arguments", "--yes/--dry-run apply only to mutations", 2);
    if (flags.yes && flags.dryRun) throw new CliError("arguments", "choose --yes or --dry-run", 2);
    if (command.mutation && !flags.yes && !flags.dryRun) throw new CliError("confirmation", "mutation requires --yes or --dry-run", 2);
    if (["file", "uploadFile"].includes(command.bodyMode) && !flags.file) throw new CliError("arguments", "this command requires --file", 2);
    const input = flags.file ? (command.bodyMode === "uploadFile" ? readUpload(flags.file) : readJsonObject(flags.file)) : command.bodyMode === "optionalFile" ? {} : command.body;
    const body = validateBody(command.validate, input);
    let key = env.VOXDESK_API_KEY || env.VOXDESK_TOKEN, base = flags.baseUrl || env.VOXDESK_BASE_URL;
    if (flags.profile || !key) {
      const profile = auth.getProfile(env, name);
      if (!profile) throw new CliError("credential", "no API key: set VOXDESK_API_KEY or configure a profile", 2);
      if (base && origin(base) !== profile.baseUrl) throw new CliError("base_url", "profile key is bound to a different API origin", 2);
      key = profile.apiKey; base = profile.baseUrl;
    }
    if (!key) throw new CliError("credential", "no API key: set VOXDESK_API_KEY", 2);
    auth.credential(key);
    if (!base) throw new CliError("base_url", "no API origin: set VOXDESK_BASE_URL or --base-url", 2);
    base = origin(base);
    if (flags.dryRun) {
      const plan = { dry_run: true, method: command.method, path: pathname, sent: false };
      out(JSON.stringify(redactValue(plan, key), null, flags.json ? 2 : 0)); return 0;
    }
    const payload = await request({ fetch: io.fetch, apiKey: key, baseUrl: base }, { method: command.method, path: pathname, body });
    let text;
    if (!flags.json && payload && Array.isArray(payload.integrations)) text = renderTable(payload.integrations.map((row) => ({ key: row.key, name: row.name, auth: row.auth })), ["key", "name", "auth"]);
    else if (!flags.json && payload && Array.isArray(payload.agents)) text = renderTable(payload.agents, ["id", "name", "status"]);
    else text = JSON.stringify(redactValue(payload, key), null, 2);
    out(flags.json || !(payload && (Array.isArray(payload.integrations) || Array.isArray(payload.agents))) ? text : safeOutput(text, key));
    return 0;
  } catch (error) {
    err(safeOutput(error instanceof CliError ? error.message : "operation failed", env.VOXDESK_API_KEY || env.VOXDESK_TOKEN));
    return error instanceof CliError ? error.exitCode : 1;
  }
}
module.exports = { run, parseArgs, route, renderTable, usage, CliError };
