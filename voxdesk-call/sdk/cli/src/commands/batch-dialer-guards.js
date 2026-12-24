"use strict";
// Client-side guardrails only: not compliance authorization or a DNC guarantee.
const { CliError } = require("../http");
const E164 = /^\+[1-9][0-9]{7,14}$/;

function checkedRecipients(value, { allowEmpty }) {
  if (!Array.isArray(value) || value.length > 5000 || (!allowEmpty && value.length === 0)) {
    throw new CliError("body", "recipients must be an array of 1–5000 entries (or empty for creation)", 2);
  }
  for (const recipient of value) {
    if (!recipient || typeof recipient !== "object" || Array.isArray(recipient) || typeof recipient.phone !== "string" || !E164.test(recipient.phone)) {
      throw new CliError("body", "each recipient must have an E.164 phone", 2);
    }
  }
}
function checkedDnc(body) {
  if (Object.hasOwn(body, "check_dnc") && body.check_dnc !== true) {
    throw new CliError("body", "this CLI does not permit disabling DNC pre-screening", 2);
  }
}
function validateBatchBody(kind, body) {
  checkedDnc(body);
  if (kind === "batchCreate") {
    if (typeof body.name !== "string" || !body.name.trim() || body.name.length > 200 ||
        typeof body.agent_id !== "string" || !body.agent_id.trim() || body.agent_id.length > 80) {
      throw new CliError("body", "batch creation requires name and agent_id", 2);
    }
    if (body.scheduled_at !== undefined && body.scheduled_at !== null) {
      throw new CliError("body", "this draft only creates unscheduled batches", 2);
    }
    if (typeof body.idempotency_key !== "string" || !/^[\x21-\x7e]{8,128}$/.test(body.idempotency_key)) {
      throw new CliError("body", "batch creation requires a printable 8–128 character idempotency_key", 2);
    }
    if (body.recipients !== undefined) checkedRecipients(body.recipients, { allowEmpty: true });
    return { ...body, check_dnc: true };
  }
  if (kind === "batchRecipients") {
    checkedRecipients(body.recipients, { allowEmpty: false });
    if (Object.hasOwn(body, "skip_duplicates") && body.skip_duplicates !== true) {
      throw new CliError("body", "this CLI requires skip_duplicates=true", 2);
    }
    return { ...body, check_dnc: true, skip_duplicates: true };
  }
  throw new CliError("body", "unknown batch validation mode", 2);
}
module.exports = { validateBatchBody };
