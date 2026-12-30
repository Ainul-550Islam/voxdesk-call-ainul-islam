// lib/number-provisioning.ts — F4: buying a phone number from the dashboard.
//
// The backend surface is `app/api/phone_numbers_routes.py`:
//
//   GET  /api/phone-numbers                  → { numbers: [...], providers: {...} }
//   POST /api/phone-numbers/search           → { numbers: [...] }        (provider search)
//   POST /api/phone-numbers/provision        → the owned row
//   POST /api/phone-numbers/{id}/assign      → bind it to a tenant use
//
// Two things this module refuses to do, because the dashboard is where a
// mistake becomes a bill:
//
//  * **It never guesses a number.** The search response is parsed strictly; a
//    row without a usable E.164 is dropped rather than rendered as "".
//  * **It never invents a country.** Provisioning takes the E.164 that came back
//    from a search, so the operator buys the number they saw, not one they typed.

export interface ProviderBrand {
  /** The provider key the API expects, e.g. `twilio`. */
  key: string;
  label: string;
  /** Whether this deployment has credentials for it (from `public_config()`). */
  configured: boolean;
  note?: string;
}

export interface SearchResult {
  e164: string;
  friendlyName: string;
  locality: string;
  region: string;
  capabilities: string[];
}

export interface OwnedNumber {
  id: string;
  e164: string;
  provider: string;
  status: string;
  country: string;
  label: string;
}

export interface SearchDraft {
  country: string;
  provider: string;
  limit: string;
}

export const MIN_SEARCH_LIMIT = 1;
export const MAX_SEARCH_LIMIT = 20;
export const DEFAULT_SEARCH_LIMIT = 10;

/** Mirrors the API's `limit: int = Field(default=10, ge=1, le=20)`. */
export const EMPTY_SEARCH: SearchDraft = { country: "", provider: "twilio", limit: "10" };

const E164 = /^\+[1-9]\d{6,14}$/;

export function isE164(value: string): boolean {
  return E164.test(String(value ?? "").trim());
}

/** A country must be the ISO-3166 alpha-2 the search endpoint expects. */
export function normalizeCountry(value: string): string {
  // No truncation: "BGD" must fail the two-letter check, not become "BG" and
  // quietly search Bulgaria. The input caps the length; this refuses the rest.
  return String(value ?? "").trim().toUpperCase();
}

export function providersFromConfig(body: unknown): ProviderBrand[] {
  const raw = (body as { providers?: unknown } | null)?.providers;
  const brands: ProviderBrand[] = [];
  if (Array.isArray(raw)) {
    for (const entry of raw) {
      if (typeof entry === "string") brands.push({ key: entry, label: entry, configured: true });
      else if (entry && typeof entry === "object") {
        const row = entry as Record<string, unknown>;
        const key = String(row.key ?? row.name ?? row.provider ?? "").trim();
        if (!key) continue;
        brands.push({
          key,
          label: String(row.label ?? row.display_name ?? key),
          configured: row.configured === undefined ? true : Boolean(row.configured),
          note: typeof row.note === "string" ? row.note : undefined,
        });
      }
    }
  } else if (raw && typeof raw === "object") {
    for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
      const row = (value ?? {}) as Record<string, unknown>;
      brands.push({
        key,
        label: String(row.label ?? key),
        configured: row.configured === undefined ? true : Boolean(row.configured),
        note: typeof row.note === "string" ? row.note : undefined,
      });
    }
  }
  return brands;
}

export function validateSearch(draft: SearchDraft): Record<string, string> {
  const problems: Record<string, string> = {};
  const country = normalizeCountry(draft.country);
  if (!/^[A-Z]{2}$/.test(country)) {
    problems.country = "Use the two-letter country code the provider expects, e.g. BD or US.";
  }
  if (!String(draft.provider ?? "").trim()) {
    problems.provider = "Choose a carrier.";
  }
  const limit = String(draft.limit ?? "").trim();
  if (limit !== "") {
    const value = Number.parseInt(limit, 10);
    if (!Number.isFinite(value) || value < MIN_SEARCH_LIMIT || value > MAX_SEARCH_LIMIT) {
      problems.limit = `Between ${MIN_SEARCH_LIMIT} and ${MAX_SEARCH_LIMIT} results.`;
    }
  }
  return problems;
}

export function buildSearchPayload(draft: SearchDraft): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    country: normalizeCountry(draft.country),
    provider: String(draft.provider ?? "").trim() || "twilio",
  };
  const limit = Number.parseInt(String(draft.limit ?? "").trim(), 10);
  payload.limit = Number.isFinite(limit) ? limit : DEFAULT_SEARCH_LIMIT;
  return payload;
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

/** Tolerant of the provider shapes, strict about what it will show. */
export function parseSearchResults(body: unknown): SearchResult[] {
  const items = (body as { numbers?: unknown } | null)?.numbers;
  if (!Array.isArray(items)) return [];
  const out: SearchResult[] = [];
  for (const row of items) {
    if (!row || typeof row !== "object") continue;
    const candidate = row as Record<string, unknown>;
    const e164 = text(candidate.e164) || text(candidate.phone_number) || text(candidate.e164_number);
    if (!isE164(e164)) continue; // an undialable row is not a choice
    out.push({
      e164,
      friendlyName: text(candidate.friendly_name) || text(candidate.friendlyName) || e164,
      locality: text(candidate.locality) || text(candidate.city),
      region: text(candidate.region) || text(candidate.state),
      capabilities: Array.isArray(candidate.capabilities)
        ? candidate.capabilities.map((c) => String(c).toLowerCase())
        : [],
    });
  }
  return out;
}

export function parseOwnedNumbers(body: unknown): OwnedNumber[] {
  const raw = (body as { numbers?: unknown } | null)?.numbers ?? (body as { items?: unknown } | null)?.items;
  if (!Array.isArray(raw)) return [];
  const out: OwnedNumber[] = [];
  for (const row of raw) {
    if (!row || typeof row !== "object") continue;
    const candidate = row as Record<string, unknown>;
    const e164 =
      text(candidate.e164) || text(candidate.e164_number) || text(candidate.phone_number);
    if (!isE164(e164)) continue;
    out.push({
      id: String(candidate.id ?? ""),
      e164,
      provider: text(candidate.provider) || "unknown",
      status: text(candidate.status) || "unknown",
      country: text(candidate.country) || "",
      label: text(candidate.friendly_name) || text(candidate.label) || "",
    });
  }
  return out;
}

export function buildProvisionPayload(result: SearchResult, provider: string, country: string): Record<string, unknown> {
  return {
    e164: result.e164,
    provider: String(provider ?? "").trim() || "twilio",
    country: normalizeCountry(country),
  };
}

/** Voice first: a number with no voice capability cannot answer a call. */
export function capabilityLabel(result: SearchResult): string {
  if (result.capabilities.length === 0) return "capabilities unknown";
  const hasVoice = result.capabilities.includes("voice");
  const extra = result.capabilities.filter((c) => c !== "voice").sort();
  if (!hasVoice) return `no voice (${extra.join(", ")})`;
  return extra.length === 0 ? "voice" : `voice + ${extra.join(", ")}`;
}

export function canServeVoiceCalls(result: SearchResult): boolean {
  // Unknown is not a refusal: some providers return no capability list at all,
  // and the number is still usable. What must never happen is claiming voice
  // support that the provider explicitly denied.
  if (result.capabilities.length === 0) return true;
  return result.capabilities.includes("voice");
}

export function placeLabel(result: SearchResult): string {
  const parts = [result.locality, result.region].filter(Boolean);
  return parts.length === 0 ? "—" : parts.join(", ");
}

export function formatOwnedStatus(number: OwnedNumber): string {
  const status = number.status.toLowerCase();
  if (status === "active" || status === "assigned" || status === "in_use") return "Active";
  if (status === "pending" || status === "provisioning") return "Provisioning";
  if (status === "released" || status === "deleted") return "Released";
  if (status === "failed" || status === "error") return "Failed";
  return number.status || "Unknown";
}

/**
 * The API raises `TelephonyError.as_dict()` inside `detail`. Operators get the
 * provider's own sentence when there is one, and a plain fallback when there
 * is not — never a raw JSON blob in a table cell.
 */
export function describeApiError(body: unknown, fallback: string): string {
  const record = (body ?? {}) as Record<string, unknown>;
  const detail = record.detail ?? record.error;
  if (typeof detail === "string" && detail.trim()) return detail.trim();
  if (detail && typeof detail === "object") {
    const inner = detail as Record<string, unknown>;
    const message = text(inner.message) || text(inner.detail);
    if (message) {
      const code = text(inner.code);
      return code ? `${message} (${code})` : message;
    }
  }
  return fallback;
}

/** Numbers a tenant already owns, grouped by provider, for the summary line. */
export function summarizeOwned(numbers: OwnedNumber[]): string {
  if (numbers.length === 0) return "No numbers yet.";
  const byProvider = new Map<string, number>();
  for (const number of numbers) byProvider.set(number.provider, (byProvider.get(number.provider) ?? 0) + 1);
  const parts = [...byProvider.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([provider, count]) => `${provider} ×${count}`);
  return `${numbers.length} number${numbers.length === 1 ? "" : "s"} — ${parts.join(", ")}`;
}
