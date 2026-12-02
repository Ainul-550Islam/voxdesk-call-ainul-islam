"use strict";

// Local POSIX profile store. Credentials are plaintext at rest, not a keychain.
// It is not designed for concurrent profile updates or hostile same-user code.
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const crypto = require("node:crypto");
const { CliError, origin } = require("./http");

function profileName(value) {
  if (typeof value !== "string" || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(value)) {
    throw new CliError("profile", "invalid profile name", 2);
  }
  return value;
}
function credential(value) {
  if (typeof value !== "string" || !/^[A-Za-z0-9._~+\/-]{1,4096}={0,2}$/.test(value)) {
    throw new CliError("credential", "set a nonempty URL-safe bearer credential", 2);
  }
  return value;
}
function directory(env) {
  if (process.platform === "win32" || typeof process.getuid !== "function") {
    throw new CliError("profile_store", "profile storage requires POSIX permissions; use environment variables", 2);
  }
  const base = env.XDG_CONFIG_HOME || path.join(env.HOME || os.homedir(), ".config");
  if (!path.isAbsolute(base)) throw new CliError("profile_store", "config directory must be absolute", 2);
  return path.join(base, "voxdesk");
}
function checkDirectory(dir, create) {
  if (create) fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  let stat;
  try { stat = fs.lstatSync(dir); } catch (e) { if (e.code === "ENOENT" && !create) return false; throw e; }
  if (!stat.isDirectory() || stat.isSymbolicLink() || stat.uid !== process.getuid() || (stat.mode & 0o077)) {
    throw new CliError("profile_store", "profile directory must be owned by you and inaccessible to group/others", 2);
  }
  return true;
}
function readStore(env) {
  const dir = directory(env);
  if (!checkDirectory(dir, false)) return Object.create(null);
  const file = path.join(dir, "credentials.json");
  let fd;
  try {
    fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
    const stat = fs.fstatSync(fd);
    if (!stat.isFile() || stat.uid !== process.getuid() || (stat.mode & 0o077) || stat.size > 1024 * 1024) {
      throw new CliError("profile_store", "credentials file must be a small, owner-only regular file", 2);
    }
    const buffer = Buffer.alloc(1024 * 1024 + 1);
    let offset = 0, n;
    while (offset < buffer.length && (n = fs.readSync(fd, buffer, offset, buffer.length - offset, null)) > 0) offset += n;
    if (offset > 1024 * 1024) throw new Error("credentials file too large");
    const data = JSON.parse(buffer.subarray(0, offset).toString("utf8"));
    if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("invalid data");
    const result = Object.create(null);
    for (const [name, item] of Object.entries(data)) {
      profileName(name);
      if (!item || typeof item !== "object" || Array.isArray(item)) throw new Error("invalid profile");
      result[name] = { baseUrl: origin(item.baseUrl), apiKey: credential(item.apiKey) };
    }
    return result;
  } catch (error) {
    if (error.code === "ENOENT") return Object.create(null);
    if (error instanceof CliError) throw error;
    throw new CliError("profile_store", "cannot safely read credentials file", 2);
  } finally { if (fd !== undefined) fs.closeSync(fd); }
}
function writeStore(env, profiles) {
  const dir = directory(env);
  checkDirectory(dir, true);
  const destination = path.join(dir, "credentials.json");
  // Refuse to overwrite an insecure, malformed or symlinked existing file.
  readStore(env);
  const tmp = path.join(dir, `.credentials-${crypto.randomBytes(16).toString("hex")}`);
  let fd;
  try {
    fd = fs.openSync(tmp, fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | fs.constants.O_NOFOLLOW, 0o600);
    fs.fchmodSync(fd, 0o600);
    fs.writeFileSync(fd, `${JSON.stringify(profiles, null, 2)}\n`, "utf8");
    fs.fsyncSync(fd);
    fs.closeSync(fd); fd = undefined;
    fs.renameSync(tmp, destination);
  } finally {
    if (fd !== undefined) fs.closeSync(fd);
    try { fs.unlinkSync(tmp); } catch (e) { if (e.code !== "ENOENT") throw e; }
  }
}
function login(env, name, baseUrl) {
  name = profileName(name);
  const item = { baseUrl: origin(baseUrl), apiKey: credential(env.VOXDESK_API_KEY || env.VOXDESK_TOKEN) };
  const store = readStore(env);
  store[name] = item;
  writeStore(env, store);
}
function logout(env, name) {
  name = profileName(name);
  const store = readStore(env);
  if (!Object.hasOwn(store, name)) return false;
  delete store[name];
  writeStore(env, store);
  return true;
}
function getProfile(env, name) {
  return readStore(env)[profileName(name)] || null;
}
module.exports = { login, logout, getProfile, profileName, credential };
