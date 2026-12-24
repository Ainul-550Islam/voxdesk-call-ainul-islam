"use strict";
const { CliError } = require("../http");

function arity(args, min, max = min) {
  if (args.length < min || args.length > max || args.some((v) => typeof v !== "string" || !v.trim())) {
    throw new CliError("arguments", `expected ${min === max ? min : `${min}–${max}`} argument(s)`, 2);
  }
}
function id(value) {
  // Encoding '.' and '..' does not stop URL normalization; reject both outright.
  if (typeof value !== "string" || !value.trim() || /[\x00-\x1f\x7f]/.test(value) || value.split(/[\\/]/).some((part) => part === "." || part === "..")) {
    throw new CliError("arguments", "invalid identifier", 2);
  }
  return encodeURIComponent(value);
}
function spec(method, path, bodyMode = "none", mutation = false) {
  return { method, path, bodyMode, mutation };
}
module.exports = { arity, id, spec };
