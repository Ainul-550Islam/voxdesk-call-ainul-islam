"use strict";
const { arity, id, spec } = require("./common");
function resolve(action, args) {
  if (action === "list") { arity(args, 0); return spec("GET", "/api/v1/conductor/proposals"); }
  if (action === "get") { arity(args, 1); return spec("GET", `/api/v1/conductor/proposals/${id(args[0])}`); }
  if (action === "ask") { arity(args, 0); return spec("POST", "/api/v1/conductor/investigate-calls", "file"); }
  if (action === "propose") { arity(args, 0); return { ...spec("POST", "/api/v1/conductor/proposals", "file", true), validate: "conductor" }; }
  if (action === "apply") { arity(args, 1); return { ...spec("POST", `/api/v1/conductor/proposals/${id(args[0])}/apply`, "optionalFile", true), validate: "conductor" }; }
  return null;
}
module.exports = { resolve };
