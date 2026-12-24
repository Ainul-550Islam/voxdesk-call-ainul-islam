"use strict";
const { arity, id, spec } = require("./common");

function resolve(action, args) {
  if (action === "list") { arity(args, 0); return spec("GET", "/api/agents"); }
  if (action === "create") { arity(args, 0); return spec("POST", "/api/agents", "file", true); }
  if (action === "import") { arity(args, 0); return spec("POST", "/api/agents/import?apply=true", "file", true); }
  if (["get", "export", "update", "publish", "rollback", "delete"].includes(action)) {
    arity(args, 1); const agent = id(args[0]);
    if (action === "get") return spec("GET", `/api/agents/${agent}`);
    if (action === "export") return spec("GET", `/api/agents/${agent}/export`);
    if (action === "update") return spec("PUT", `/api/agents/${agent}`, "file", true);
    if (action === "publish") return spec("POST", `/api/agents/${agent}/publish`, "optionalFile", true);
    if (action === "rollback") return spec("POST", `/api/agents/${agent}/rollback`, "file", true);
    return spec("DELETE", `/api/v1/agents/${agent}`, "none", true);
  }
  return null;
}
module.exports = { resolve };
