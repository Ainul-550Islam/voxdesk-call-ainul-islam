"use strict";
const { arity, id, spec } = require("./common");
function resolve(action, args) {
  if (action === "list") { arity(args, 0); return spec("GET", "/api/calls"); }
  if (action === "get") { arity(args, 1); return spec("GET", `/api/calls/${id(args[0])}`); }
  if (action === "create") {
    arity(args, 1);
    if (args[0] === "phone") return { ...spec("POST", "/api/calls", "file", true), validate: "phoneCall" };
    if (args[0] === "web") return { ...spec("POST", "/api/calls/web-calls", "file", true), validate: "webCall" };
    return null;
  }
  if (action === "export") { arity(args, 0); return { ...spec("POST", "/api/calls/export", "optionalFile"), validate: "callExport" }; }
  return null;
}
module.exports = { resolve };
