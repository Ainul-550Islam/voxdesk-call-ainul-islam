import { describe, expect, it } from "vitest";
import {
  EMPTY_DRAFT,
  LIMITS,
  ONE_TIME_KEY_NOTICE,
  buildCreatePayload,
  isValidOrigin,
  linkState,
  metadataUrl,
  originSummary,
  parseLinkList,
  parseOrigins,
  qrUrl,
  quotaLabel,
  remainingRatio,
  revokeWarning,
  secondsLabel,
  shareUrl,
  sortLinks,
  stateLabel,
  usageBarColor,
  validateDraft,
  type CallLink,
} from "./call-links";

function makeLink(overrides: Partial<CallLink> = {}): CallLink {
  return {
    id: "11111111-2222-3333-4444-555555555555",
    agent_id: "agent-1",
    label: "Front desk",
    key_prefix: "vdcl_abc1234",
    status: "active",
    max_call_seconds: 300,
    daily_call_cap: 50,
    daily_count: 0,
    daily_remaining: 50,
    total_calls: 0,
    allowed_origins: [],
    expires_at: null,
    revoked_at: null,
    last_used_at: null,
    created_at: "2026-12-01T10:00:00Z",
    ...overrides,
  };
}

describe("limit mirrors", () => {
  it("matches the service's clamps, so the form cannot promise something the API refuses", () => {
    // These four numbers are the contract with app/services/call_link_service.py.
    expect(LIMITS.minCallSeconds).toBe(30);
    expect(LIMITS.maxCallSeconds).toBe(3600);
    expect(LIMITS.defaultCallSeconds).toBe(300);
    expect(LIMITS.defaultDailyCap).toBe(50);
    expect(LIMITS.maxDailyCap).toBe(5000);
    expect(LIMITS.keyPrefix).toBe("vdcl_");
  });

  it("starts a draft at the server's own defaults rather than zero", () => {
    expect(EMPTY_DRAFT.maxCallSeconds).toBe("300");
    expect(EMPTY_DRAFT.dailyCallCap).toBe("50");
    expect(EMPTY_DRAFT.expiresInDays).toBe("");
  });
});

describe("validateDraft", () => {
  const valid = { ...EMPTY_DRAFT, agentId: "agent-1" };

  it("accepts a minimal draft", () => {
    expect(validateDraft(valid)).toEqual({});
  });

  it("requires an agent, because a link with no agent has nobody to answer", () => {
    expect(validateDraft({ ...valid, agentId: "  " }).agentId).toMatch(/Choose the agent/);
  });

  it("refuses a negative or too-long duration", () => {
    expect(validateDraft({ ...valid, maxCallSeconds: "10" }).maxCallSeconds).toMatch(/Between 30/);
    expect(validateDraft({ ...valid, maxCallSeconds: "3601" }).maxCallSeconds).toMatch(/Between 30/);
  });

  it("accepts the exact edges of the duration range", () => {
    expect(validateDraft({ ...valid, maxCallSeconds: "30" })).toEqual({});
    expect(validateDraft({ ...valid, maxCallSeconds: "3600" })).toEqual({});
  });

  it("allows an empty duration and lets the server apply its default", () => {
    expect(validateDraft({ ...valid, maxCallSeconds: "" })).toEqual({});
  });

  it("refuses a non-numeric duration instead of silently sending 0", () => {
    expect(validateDraft({ ...valid, maxCallSeconds: "five" }).maxCallSeconds).toMatch(/Whole seconds/);
  });

  it("refuses a daily cap above the service ceiling", () => {
    expect(validateDraft({ ...valid, dailyCallCap: "0" }).dailyCallCap).toMatch(/Between 1/);
    expect(validateDraft({ ...valid, dailyCallCap: "5001" }).dailyCallCap).toMatch(/Between 1/);
  });

  it("refuses an expiry longer than a year", () => {
    expect(validateDraft({ ...valid, expiresInDays: "366" }).expiresInDays).toMatch(/Between 1 and 365/);
    expect(validateDraft({ ...valid, expiresInDays: "365" })).toEqual({});
  });

  it("refuses a label longer than the column allows", () => {
    const long = "x".repeat(LIMITS.maxLabelLength + 1);
    expect(validateDraft({ ...valid, label: long }).label).toMatch(/under 200/);
  });

  it("refuses an origin with a path, because a path can never match an Origin header", () => {
    const problems = validateDraft({ ...valid, allowedOrigins: "https://example.com/page" });
    expect(problems.allowedOrigins).toMatch(/Not an origin/);
  });

  it("names at most three bad origins so the message stays readable", () => {
    const problems = validateDraft({
      ...valid,
      allowedOrigins: "one, two, three, four",
    });
    expect(problems.allowedOrigins).toMatch(/one, two, three/);
  });
});

describe("isValidOrigin", () => {
  it("accepts schemes and wildcard", () => {
    expect(isValidOrigin("https://example.com")).toBe(true);
    expect(isValidOrigin("http://localhost:3000")).toBe(true);
    expect(isValidOrigin("*")).toBe(true);
  });

  it("refuses paths, queries, fragments and non-http schemes", () => {
    expect(isValidOrigin("https://example.com/embed")).toBe(false);
    expect(isValidOrigin("https://example.com?a=1")).toBe(false);
    expect(isValidOrigin("https://example.com#x")).toBe(false);
    expect(isValidOrigin("ftp://example.com")).toBe(false);
    expect(isValidOrigin("example.com")).toBe(false);
    expect(isValidOrigin("")).toBe(false);
  });
});

describe("parseOrigins", () => {
  it("splits on commas and whitespace and trims trailing slashes", () => {
    expect(parseOrigins("https://a.com/,  https://b.com\nhttps://c.com")).toEqual([
      "https://a.com",
      "https://b.com",
      "https://c.com",
    ]);
  });

  it("de-duplicates", () => {
    expect(parseOrigins("https://a.com https://a.com/")).toEqual(["https://a.com"]);
  });

  it("returns nothing for an empty box", () => {
    expect(parseOrigins("")).toEqual([]);
    expect(parseOrigins("   ,  ")).toEqual([]);
  });
});

describe("buildCreatePayload", () => {
  const base = { ...EMPTY_DRAFT, agentId: "agent-7" };

  it("omits empty optional fields so the server's defaults apply", () => {
    const payload = buildCreatePayload({ ...base, maxCallSeconds: "", dailyCallCap: "", expiresInDays: "" });
    expect(payload).toEqual({ agent_id: "agent-7" });
    expect("max_call_seconds" in payload).toBe(false);
  });

  it("sends numbers as integers, never strings", () => {
    const payload = buildCreatePayload({ ...base, maxCallSeconds: "420", dailyCallCap: "12", expiresInDays: "7" });
    expect(payload.max_call_seconds).toBe(420);
    expect(payload.daily_call_cap).toBe(12);
    expect(payload.expires_in_days).toBe(7);
  });

  it("trims the agent id and the label, and drops a blank label", () => {
    expect(buildCreatePayload({ ...base, agentId: " agent-7 ", label: "   " })).toEqual({
      agent_id: "agent-7",
      max_call_seconds: 300,
      daily_call_cap: 50,
    });
    expect(buildCreatePayload({ ...base, label: " Front desk " }).label).toBe("Front desk");
  });

  it("sends origins only when there are some", () => {
    expect(buildCreatePayload({ ...base, allowedOrigins: "  " })).toEqual({
      agent_id: "agent-7",
      max_call_seconds: 300,
      daily_call_cap: 50,
    });
    expect(buildCreatePayload({ ...base, allowedOrigins: "https://a.com" }).allowed_origins).toEqual([
      "https://a.com",
    ]);
  });

  it("never sends a field the API forbids (extra='forbid' is a 422)", () => {
    const allowed = new Set([
      "agent_id",
      "label",
      "max_call_seconds",
      "daily_call_cap",
      "allowed_origins",
      "expires_in_days",
    ]);
    const payload = buildCreatePayload({
      agentId: "a",
      label: "l",
      maxCallSeconds: "60",
      dailyCallCap: "2",
      expiresInDays: "3",
      allowedOrigins: "https://a.com",
    });
    for (const key of Object.keys(payload)) expect(allowed.has(key)).toBe(true);
  });
});

describe("parseLinkList", () => {
  it("reads the items array", () => {
    expect(parseLinkList({ items: [makeLink()], count: 1 })).toHaveLength(1);
  });

  it("treats a missing or wrong-shaped body as empty instead of throwing", () => {
    expect(parseLinkList(null)).toEqual([]);
    expect(parseLinkList({})).toEqual([]);
    expect(parseLinkList({ items: "nope" })).toEqual([]);
    expect(parseLinkList({ items: [{ id: "x" }] })).toEqual([]);
  });

  it("drops rows without an id or a key prefix", () => {
    const rows = [{ id: "1", key_prefix: "vdcl_a" }, { id: "2" }, { key_prefix: "vdcl_b" }, null];
    expect(parseLinkList({ items: rows })).toHaveLength(1);
  });
});

describe("quota", () => {
  it("computes the remaining ratio", () => {
    expect(remainingRatio({ daily_remaining: 25, daily_call_cap: 50 })).toBe(0.5);
    expect(remainingRatio({ daily_remaining: 0, daily_call_cap: 0 })).toBe(0);
  });

  it("clamps a server value that exceeds the cap", () => {
    expect(remainingRatio({ daily_remaining: 80, daily_call_cap: 50 })).toBe(1);
    expect(remainingRatio({ daily_remaining: -5, daily_call_cap: 50 })).toBe(0);
  });

  it("labels used, remaining and lifetime honestly", () => {
    const link = makeLink({ daily_call_cap: 10, daily_remaining: 4, daily_count: 6, total_calls: 19 });
    expect(quotaLabel(link)).toBe("6/10 today · 4 left · 19 all time");
  });

  it("colours the bar red when the day is spent, amber when it is nearly spent", () => {
    expect(usageBarColor(0)).toBe("#b3261e");
    expect(usageBarColor(0.1)).toBe("#b26a00");
    expect(usageBarColor(0.9)).toBe("#1f7a3d");
  });
});

describe("linkState", () => {
  const now = new Date("2026-12-29T12:00:00Z");

  it("is active for a live link with allowance left", () => {
    expect(linkState(makeLink(), now)).toBe("active");
  });

  it("is exhausted when today's allowance is gone, even if the row says active", () => {
    expect(linkState(makeLink({ daily_remaining: 0 }), now)).toBe("exhausted");
  });

  it("is expiring inside 48 hours and expired after", () => {
    expect(linkState(makeLink({ expires_at: "2026-12-30T11:00:00Z" }), now)).toBe("expiring");
    expect(linkState(makeLink({ expires_at: "2026-12-29T11:59:00Z" }), now)).toBe("expired");
    expect(linkState(makeLink({ expires_at: "2027-06-01T00:00:00Z" }), now)).toBe("active");
  });

  it("is revoked when revoked_at is set, whatever else is true", () => {
    expect(linkState(makeLink({ revoked_at: "2026-12-20T00:00:00Z", daily_remaining: 50 }), now)).toBe("revoked");
    expect(linkState(makeLink({ status: "REVOKED" }), now)).toBe("revoked");
  });

  it("ignores an unparseable expiry instead of inventing one", () => {
    expect(linkState(makeLink({ expires_at: "not-a-date" }), now)).toBe("active");
  });

  it("has a label for every state", () => {
    const labels = (["active", "exhausted", "expiring", "expired", "revoked"] as const).map(stateLabel);
    expect(labels).toEqual(["Active", "Cap reached today", "Expires soon", "Expired", "Revoked"]);
    expect(new Set(labels).size).toBe(5);
  });
});

describe("sortLinks", () => {
  const now = new Date("2026-12-29T12:00:00Z");

  it("puts what needs attention first, then newest first", () => {
    const active = makeLink({ id: "a", created_at: "2026-12-01T00:00:00Z" });
    const fresh = makeLink({ id: "b", created_at: "2026-12-28T00:00:00Z" });
    const revoked = makeLink({ id: "c", revoked_at: "2026-12-02T00:00:00Z" });
    const exhausted = makeLink({ id: "d", daily_remaining: 0 });
    expect(sortLinks([revoked, active, exhausted, fresh], now).map((l) => l.id)).toEqual([
      "b",
      "a",
      "d",
      "c",
    ]);
  });

  it("does not mutate the input", () => {
    const links = [makeLink({ id: "z", revoked_at: "2026-12-02T00:00:00Z" }), makeLink({ id: "a" })];
    const before = links.map((l) => l.id);
    sortLinks(links, now);
    expect(links.map((l) => l.id)).toEqual(before);
  });
});

describe("urls", () => {
  it("puts the key in the path, never in a query string", () => {
    expect(shareUrl("vdcl_x", "https://voxdesk.example")).toBe("https://voxdesk.example/call/vdcl_x");
    expect(shareUrl("vdcl_x", "https://voxdesk.example/")).toBe("https://voxdesk.example/call/vdcl_x");
    expect(shareUrl("vdcl_x")).toBe("/call/vdcl_x");
  });

  it("derives the public QR and metadata endpoints from the same key", () => {
    expect(qrUrl("vdcl_x")).toBe("/api/public/call-links/vdcl_x/qr.png");
    expect(metadataUrl("vdcl_x")).toBe("/api/public/call-links/vdcl_x");
  });
});

describe("copy for the operator", () => {
  it("summarises origins without dumping a list into a table cell", () => {
    expect(originSummary(makeLink({ allowed_origins: [] }))).toBe("Any origin");
    expect(originSummary(makeLink({ allowed_origins: ["https://a.com"] }))).toBe("https://a.com");
    expect(originSummary(makeLink({ allowed_origins: ["https://a.com", "https://b.com"] }))).toBe("2 origins");
  });

  it("says revoking is forever, because no plaintext key survives to restore", () => {
    const text = revokeWarning(makeLink({ label: "Clinic line", total_calls: 3 }));
    expect(text).toContain('"Clinic line"');
    expect(text).toContain("cannot be restored");
    expect(text).toContain("3 calls have already used it");
  });

  it("falls back to the key prefix when a link has no label", () => {
    expect(revokeWarning(makeLink({ label: "" }))).toContain("vdcl_abc1234");
  });

  it("uses the singular for a single call", () => {
    expect(revokeWarning(makeLink({ total_calls: 1 }))).toContain("1 call has already used it");
  });

  it("tells the operator the key is shown once", () => {
    expect(ONE_TIME_KEY_NOTICE).toMatch(/only time/);
    expect(ONE_TIME_KEY_NOTICE).toMatch(/cannot be shown again/);
  });

  it("formats durations the way an operator reads them", () => {
    expect(secondsLabel(30)).toBe("30s");
    expect(secondsLabel(300)).toBe("5 min");
    expect(secondsLabel(90)).toBe("1 min 30s");
    expect(secondsLabel(3600)).toBe("60 min");
  });
});
