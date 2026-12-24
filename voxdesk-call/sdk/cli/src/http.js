"use strict";

class CliError extends Error {
  constructor(code, message, exitCode = 1) {
    super(message);
    this.code = code;
    this.exitCode = exitCode;
  }
}

function origin(value) {
  let url;
  try { url = new URL(value); } catch { throw new CliError("base_url", "invalid API origin", 2); }
  if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash || url.pathname !== "/") {
    throw new CliError("base_url", "API origin must be HTTPS with no path, credentials, query or fragment", 2);
  }
  return url.origin;
}

async function request(ctx, command) {
  let response;
  try {
    const multipart = typeof FormData !== "undefined" && command.body instanceof FormData;
    const headers = { Authorization: `Bearer ${ctx.apiKey}`, "User-Agent": "voxdesk-cli/1.0.0" };
    if (!multipart) headers["Content-Type"] = "application/json";
    response = await ctx.fetch(ctx.baseUrl + command.path, {
      method: command.method, headers,
      body: multipart ? command.body : command.body === undefined ? undefined : JSON.stringify(command.body),
      redirect: "error",
    });
  } catch {
    // A write may have reached the server: never retry it automatically.
    throw new CliError("network", "cannot reach API (or redirect refused); write outcome may be unknown, reconcile before retry");
  }
  if (!response.ok) {
    // Never reflect arbitrary upstream error messages that might include secrets.
    throw new CliError(`http_${response.status}`, `API request failed (HTTP ${response.status}); reconcile writes before retry`);
  }
  if (response.status === 204 || response.status === 205) return null;
  try { return await response.json(); }
  catch { throw new CliError("invalid_response", "API returned a non-JSON success response; write outcome may be unknown, reconcile before retry"); }
}

module.exports = { CliError, origin, request };
