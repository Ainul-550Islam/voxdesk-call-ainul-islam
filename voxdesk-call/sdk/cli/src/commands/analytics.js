"use strict";
const { arity, spec } = require("./common");
function resolve(action, args) {
  if (action === "overview") { arity(args, 0); return spec("GET", "/api/analytics/overview"); }
  if (action === "query") { arity(args, 0); return spec("POST", "/api/v1/analytics/query", "optionalFile"); }
  return null;
}
module.exports = { resolve };
