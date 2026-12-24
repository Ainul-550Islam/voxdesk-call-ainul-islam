"use strict";
// Limited legacy batch/CC2-policy access, not full AI Dialer parity.
// Do not expose start/resume: the reconstructed batch route has known
// concurrent-admission and ambiguous-provider-outcome safety gaps.
const { CliError } = require("../http");
const { arity, spec } = require("./common");

function uuid(value) {
  if (typeof value !== "string" || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)) {
    throw new CliError("arguments", "a canonical UUID is required", 2);
  }
  return value.toLowerCase();
}

function resolve(action, args) {
  if (action === "batch") {
    const [operation, ...rest] = args;
    if (operation === "list") { arity(rest, 0); return spec("GET", "/api/batch-calls"); }
    if (operation === "create") { arity(rest, 0); return { ...spec("POST", "/api/batch-calls", "file", true), validate: "batchCreate" }; }
    if (operation === "get" || operation === "analytics") {
      arity(rest, 1);
      return spec("GET", `/api/batch-calls/${uuid(rest[0])}${operation === "analytics" ? "/analytics" : ""}`);
    }
    if (operation === "contacts") {
      const [verb, ...ids] = rest;
      if (verb === "list") { arity(ids, 1); return spec("GET", `/api/batch-calls/${uuid(ids[0])}/recipients`); }
      if (verb === "add") {
        arity(ids, 1);
        return { ...spec("POST", `/api/batch-calls/${uuid(ids[0])}/recipients`, "file", true), validate: "batchRecipients" };
      }
    }
    return null;
  }
  if (action === "policy") {
    const [operation, ...rest] = args;
    const suffixes = { get: "", precheck: "/precheck", pacing: "/pacing", abandonment: "/abandonment", contacts: "/contacts", attempts: "/attempts" };
    if (!Object.hasOwn(suffixes, operation)) return null;
    arity(rest, 1);
    return spec("GET", `/api/cc2/dialer/policies/${uuid(rest[0])}${suffixes[operation]}`);
  }
  return null;
}
module.exports = { resolve };
