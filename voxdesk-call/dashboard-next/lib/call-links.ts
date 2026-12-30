// lib/call-links.ts — F4: the operator's side of a public call link.
//
// The backend already owns the truth: `app/services/call_link_service.py` clamps
// the limits, spends the daily quota server-side *before* a call exists, and
// returns the plaintext key exactly once. This module exists so the page has one
// place that knows the same ranges and the same vocabulary, and so those rules
// can be tested without a browser or a server.
//
// Two rules are copied from the service on purpose and must stay in step:
//   * `MIN_CALL_SECONDS .. MAX_CALL_SECONDS` (30 .. 3600) and `1 .. MAX_DAILY_CALL_CAP`
//   * the share URL is `{root}/call/{key}` — the key lives in the path, never in
//     a query parameter, because query strings end up in referrers and logs.
//
// Nothing here formats money, mutates a link, or decides whether a call is
// allowed: that is the server's job, and a UI that second-guesses it is a UI
// that lies after the first refresh.

/** Mirrors `app/services/call_link_service.py`; a drift here is a bug in this file. */
export const LIMITS = {
  minCallSeconds: 30,
  maxCallSeconds: 3600,
  defaultCallSeconds: 300,
  minDailyCap: 1,
  maxDailyCap: 5000,
  defaultDailyCap: 50,
  minExpiryDays: 1,
  maxExpiryDays: 365,
  maxLabelLength: 200,
  keyPrefix: "vdcl_",
} as const;

/** A link exactly as `admin_view()` serialises it. No plaintext key — ever. */
export interface CallLink {
  id: string;
  agent_id: string;
  label: string;
  key_prefix: string;
  status: string;
  max_call_seconds: number;
  daily_call_cap: number;
  daily_count: number;
  daily_remaining: number;
  total_calls: number;
  allowed_origins: string[];
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  created_at: string | null;
  /** Present only on the create response, and only there. */
  url?: string;
  qr_png_url?: string;
}

/** The one-time answer to a create call. The key cannot be fetched again. */
export interface CreatedCallLink extends CallLink {
  key: string;
  url: string;
  qr_png_url: string;
  public_metadata_url: string;
}

export interface LinkDraft {
  agentId: string;
  label: string;
  maxCallSeconds: string;
  dailyCallCap: string;
  expiresInDays: string;
  allowedOrigins: string;
}

export type LinkState = "active" | "exhausted" | "expiring" | "expired" | "revoked";

export const EMPTY_DRAFT: LinkDraft = {
  agentId: "",
  label: "",
  maxCallSeconds: String(LIMITS.defaultCallSeconds),
  dailyCallCap: String(LIMITS.defaultDailyCap),
  expiresInDays: "",
  allowedOrigins: "",
};

function asInt(value: string, fallback: number): number {
  const trimmed = String(value ?? "").trim();
  if (trimmed === "") return fallback;
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isFinite(parsed) ? parsed : fallback;
}

/** `""` means "the server's default", which is not the same as zero. */
function optionalInt(value: string): number | null {
  const trimmed = String(value ?? "").trim();
  if (trimmed === "") return null;
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isFinite(parsed) ? parsed : null;
}

/** Split the origins textarea into a list, dropping blanks and duplicates. */
export function parseOrigins(value: string): string[] {
  const seen = new Set<string>();
  for (const raw of String(value ?? "").split(/[\s,]+/)) {
    const origin = raw.trim().replace(/\/+$/, "");
    if (origin) seen.add(origin);
  }
  return [...seen];
}

/** An origin is scheme + host (+ port). A path here would silently never match. */
export function isValidOrigin(origin: string): boolean {
  const trimmed = origin.trim();
  if (!trimmed) return false;
  if (trimmed === "*") return true;
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return false;
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return false;
  if (parsed.pathname !== "/" && parsed.pathname !== "") return false;
  if (parsed.search || parsed.hash) return false;
  return Boolean(parsed.hostname);
}

/**
 * Field → message. An empty object means the draft can be sent.
 *
 * Only refusals the server would also make are listed: a client that blocks
 * something the server accepts (or accepts something it refuses) teaches the
 * operator to distrust the form.
 */
export function validateDraft(draft: LinkDraft): Record<string, string> {
  const problems: Record<string, string> = {};

  if (!String(draft.agentId ?? "").trim()) {
    problems.agentId = "Choose the agent that answers this link.";
  }

  if (String(draft.label ?? "").length > LIMITS.maxLabelLength) {
    problems.label = `Keep the label under ${LIMITS.maxLabelLength} characters.`;
  }

  const seconds = String(draft.maxCallSeconds ?? "").trim();
  if (seconds !== "") {
    const value = Number.parseInt(seconds, 10);
    if (!Number.isFinite(value)) {
      problems.maxCallSeconds = "Whole seconds only.";
    } else if (value < LIMITS.minCallSeconds || value > LIMITS.maxCallSeconds) {
      problems.maxCallSeconds = `Between ${LIMITS.minCallSeconds} and ${LIMITS.maxCallSeconds} seconds.`;
    }
  }

  const cap = String(draft.dailyCallCap ?? "").trim();
  if (cap !== "") {
    const value = Number.parseInt(cap, 10);
    if (!Number.isFinite(value)) {
      problems.dailyCallCap = "Whole numbers only.";
    } else if (value < LIMITS.minDailyCap || value > LIMITS.maxDailyCap) {
      problems.dailyCallCap = `Between ${LIMITS.minDailyCap} and ${LIMITS.maxDailyCap} calls.`;
    }
  }

  const expiry = String(draft.expiresInDays ?? "").trim();
  if (expiry !== "") {
    const value = Number.parseInt(expiry, 10);
    if (!Number.isFinite(value)) {
      problems.expiresInDays = "Whole days only.";
    } else if (value < LIMITS.minExpiryDays || value > LIMITS.maxExpiryDays) {
      problems.expiresInDays = `Between ${LIMITS.minExpiryDays} and ${LIMITS.maxExpiryDays} days.`;
    }
  }

  const origins = parseOrigins(draft.allowedOrigins);
  const bad = origins.filter((origin) => !isValidOrigin(origin));
  if (bad.length > 0) {
    problems.allowedOrigins = `Not an origin: ${bad.slice(0, 3).join(", ")}. Use https://example.com, no path.`;
  }

  return problems;
}

export function isDraftValid(draft: LinkDraft): boolean {
  return Object.keys(validateDraft(draft)).length === 0;
}

/**
 * The JSON body for `POST /api/call-links`.
 *
 * Empty optional fields are **omitted**, not sent as `null`: the server applies
 * its own defaults (5 minutes, 50 calls) and `extra="forbid"` means an unexpected
 * key is a 422, not a quiet no-op.
 */
export function buildCreatePayload(draft: LinkDraft): Record<string, unknown> {
  const payload: Record<string, unknown> = { agent_id: String(draft.agentId ?? "").trim() };
  const label = String(draft.label ?? "").trim();
  if (label) payload.label = label;
  const seconds = optionalInt(draft.maxCallSeconds);
  if (seconds !== null) payload.max_call_seconds = seconds;
  const cap = optionalInt(draft.dailyCallCap);
  if (cap !== null) payload.daily_call_cap = cap;
  const origins = parseOrigins(draft.allowedOrigins);
  if (origins.length > 0) payload.allowed_origins = origins;
  const expiry = optionalInt(draft.expiresInDays);
  if (expiry !== null) payload.expires_in_days = expiry;
  return payload;
}

/** Tolerant reader for `GET /api/call-links` — a missing `items` is an empty list. */
export function parseLinkList(body: unknown): CallLink[] {
  const items = (body as { items?: unknown } | null)?.items;
  if (!Array.isArray(items)) return [];
  return items.filter((row): row is CallLink => {
    if (!row || typeof row !== "object") return false;
    const candidate = row as Partial<CallLink>;
    return typeof candidate.id === "string" && typeof candidate.key_prefix === "string";
  });
}

export function remainingRatio(link: Pick<CallLink, "daily_remaining" | "daily_call_cap">): number {
  const cap = Number(link.daily_call_cap) || 0;
  if (cap <= 0) return 0;
  const remaining = Math.max(0, Math.min(Number(link.daily_remaining) || 0, cap));
  return remaining / cap;
}

/**
 * The label the operator sees. `exhausted` outranks `active` because a link that
 * cannot start a call today is not usable, whatever its row says.
 */
export function linkState(link: CallLink, now: Date = new Date()): LinkState {
  if (link.revoked_at || String(link.status).toLowerCase() === "revoked") return "revoked";
  if (link.expires_at) {
    const expiry = new Date(link.expires_at);
    if (!Number.isNaN(expiry.getTime())) {
      const ms = expiry.getTime() - now.getTime();
      if (ms <= 0) return "expired";
      if (ms <= 48 * 60 * 60 * 1000) return "expiring";
    }
  }
  if (Number(link.daily_remaining) <= 0) return "exhausted";
  return "active";
}

export function stateLabel(state: LinkState): string {
  switch (state) {
    case "revoked":
      return "Revoked";
    case "expired":
      return "Expired";
    case "exhausted":
      return "Cap reached today";
    case "expiring":
      return "Expires soon";
    default:
      return "Active";
  }
}

/** Short, human duration for the limit column: 30 → "30s", 300 → "5 min". */
export function secondsLabel(seconds: number): string {
  const value = Math.max(0, Math.round(Number(seconds) || 0));
  if (value < 60) return `${value}s`;
  const minutes = Math.floor(value / 60);
  const rest = value % 60;
  return rest === 0 ? `${minutes} min` : `${minutes} min ${rest}s`;
}

export function quotaLabel(
  link: Pick<CallLink, "daily_remaining" | "daily_call_cap" | "daily_count" | "total_calls">
): string {
  const cap = Number(link.daily_call_cap) || 0;
  const remaining = Math.max(0, Number(link.daily_remaining) || 0);
  const usedToday = Math.max(0, cap - remaining);
  const lifetime = Number(link.total_calls) || 0;
  return `${usedToday}/${cap} today · ${remaining} left · ${lifetime} all time`;
}

/** Operators sort by "what needs attention", not by creation time. */
const STATE_ORDER: Record<LinkState, number> = {
  active: 0,
  expiring: 1,
  exhausted: 2,
  expired: 3,
  revoked: 4,
};

export function sortLinks(links: CallLink[], now: Date = new Date()): CallLink[] {
  return [...links].sort((a, b) => {
    const byState = STATE_ORDER[linkState(a, now)] - STATE_ORDER[linkState(b, now)];
    if (byState !== 0) return byState;
    const aTime = a.created_at ? Date.parse(a.created_at) : 0;
    const bTime = b.created_at ? Date.parse(b.created_at) : 0;
    return bTime - aTime;
  });
}

export function shareUrl(key: string, root: string = ""): string {
  const trimmed = String(root ?? "").replace(/\/+$/, "");
  return `${trimmed}/call/${String(key ?? "").trim()}`;
}

export function qrUrl(key: string): string {
  return `/api/public/call-links/${String(key ?? "").trim()}/qr.png`;
}

export function metadataUrl(key: string): string {
  return `/api/public/call-links/${String(key ?? "").trim()}`;
}

export function originSummary(link: Pick<CallLink, "allowed_origins">): string {
  const origins = Array.isArray(link.allowed_origins) ? link.allowed_origins.filter(Boolean) : [];
  if (origins.length === 0) return "Any origin";
  if (origins.length === 1) return origins[0];
  return `${origins.length} origins`;
}

/**
 * What the revoke dialog should say. Revoking is irreversible — the plaintext
 * key was never stored, so there is no "un-revoke" that can bring a link back.
 */
export function revokeWarning(link: Pick<CallLink, "label" | "key_prefix" | "total_calls">): string {
  const name = link.label?.trim() || `${link.key_prefix}…`;
  const calls = Number(link.total_calls) || 0;
  const history = calls === 1 ? "1 call has" : `${calls} calls have`;
  return (
    `Revoke "${name}"? Anyone holding the link will be refused immediately, ` +
    `and it cannot be restored. ${history} already used it.`
  );
}

/** The key is shown once, so the copy affordance says so out loud. */
export const ONE_TIME_KEY_NOTICE =
  "Copy this link now. For your protection only a hash is stored, so this is the only time the full key exists — it cannot be shown again. Revoke and create a new link if you lose it.";

export function usageBarColor(ratio: number): string {
  if (!Number.isFinite(ratio) || ratio <= 0) return "#b3261e";
  if (ratio <= 0.2) return "#b26a00";
  return "#1f7a3d";
}
