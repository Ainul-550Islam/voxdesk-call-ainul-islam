"use strict";
const { arity, id, spec } = require("./common");
function resolve(action, args) {
  if (action === "list") { arity(args, 0); return spec("GET", "/api/knowledge/documents"); }
  if (action === "get") { arity(args, 1); return spec("GET", `/api/knowledge/documents/${id(args[0])}`); }
  if (action === "search") { arity(args, 1, 30); return { ...spec("POST", "/api/knowledge/search"), body: { query: args.join(" ") } }; }
  if (action === "upload") { arity(args, 0); return spec("POST", "/api/knowledge/documents", "uploadFile", true); }
  if (action === "crawl") { arity(args, 0); return spec("POST", "/api/knowledge/urls", "file", true); }
  if (action === "sync") { arity(args, 1); return spec("POST", `/api/knowledge/documents/${id(args[0])}/reindex`, "none", true); }
  if (action === "delete") { arity(args, 1); return spec("DELETE", `/api/knowledge/documents/${id(args[0])}`, "none", true); }
  return null;
}
module.exports = { resolve };
