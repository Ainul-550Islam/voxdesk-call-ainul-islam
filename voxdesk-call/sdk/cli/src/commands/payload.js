"use strict";
// Narrow local checks, not replacements for server schema validation or policy.
const { CliError } = require("../http");
const { validateBatchBody } = require("./batch-dialer-guards");

function validateBody(kind, body) {
  if (!kind) return body;
  if (!body || typeof body !== "object" || Array.isArray(body)) throw new CliError("body", "request body must be a JSON object", 2);
  if (kind === "batchCreate" || kind === "batchRecipients") return validateBatchBody(kind, body);
  if (kind === "phoneCall") {
    if (typeof body.to !== "string" || !/^\+[1-9][0-9]{7,14}$/.test(body.to)) throw new CliError("body", "phone call requires an E.164 'to'", 2);
    if (typeof body.idempotency_key !== "string" || !/^[\x21-\x7e]{8,128}$/.test(body.idempotency_key)) throw new CliError("body", "phone call requires a printable 8–128 character idempotency_key", 2);
  }
  if (kind === "webCall") {
    if (typeof body.agent_id !== "string" || !body.agent_id.trim()) throw new CliError("body", "web call requires agent_id", 2);
    if (Object.hasOwn(body, "idempotency_key")) throw new CliError("body", "web-call endpoint ignores idempotency keys; omit the key and do not retry blindly", 2);
  }
  if (kind === "conductor") {
    for (const field of ["auto_publish", "auto_deploy"]) {
      if (Object.hasOwn(body, field) && body[field] !== false) throw new CliError("body", "automatic publish and deploy are not allowed by this CLI", 2);
    }
  }
  if (kind === "callExport") {
    if (body.format !== undefined && body.format !== "json") throw new CliError("body", "only JSON call export is supported", 2);
    if (body.redact_pii === false || body.sign_recordings === true) throw new CliError("body", "raw PII and signed recording export are not supported", 2);
    return { ...body, format: "json", redact_pii: true, sign_recordings: false };
  }
  return body;
}
module.exports = { validateBody };
