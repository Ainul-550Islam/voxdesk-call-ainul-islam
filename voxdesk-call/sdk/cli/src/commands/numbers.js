"use strict";
const { arity, id, spec } = require("./common");
const { CliError } = require("../http");
function resolve(action, args) {
  if (action === "list") { arity(args, 0); return spec("GET", "/api/phone-numbers"); }
  if (action === "search") {
    arity(args, 1);
    if (!/^[A-Za-z]{2}$/.test(args[0])) throw new CliError("arguments", "country must be a two-letter code", 2);
    return { ...spec("POST", "/api/phone-numbers/search"), body: { country: args[0].toUpperCase() } };
  }
  if (action === "get") { arity(args, 1); return spec("GET", `/api/v1/telephony/phone-numbers/${id(args[0])}`); }
  if (action === "buy") { arity(args, 0); return spec("POST", "/api/phone-numbers/provision", "file", true); }
  if (action === "import") { arity(args, 0); return spec("POST", "/api/v1/telephony/phone-numbers", "file", true); }
  if (action === "bind") { arity(args, 1); return spec("POST", `/api/v1/telephony/phone-numbers/${id(args[0])}/bind-agent`, "file", true); }
  if (action === "release") { arity(args, 1); return spec("POST", `/api/phone-numbers/${id(args[0])}/release`, "none", true); }
  return null;
}
module.exports = { resolve };
