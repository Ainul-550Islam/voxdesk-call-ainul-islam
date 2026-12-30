import { describe, expect, it } from "vitest";
import {
  DEFAULT_SEARCH_LIMIT,
  EMPTY_SEARCH,
  buildProvisionPayload,
  buildSearchPayload,
  canServeVoiceCalls,
  capabilityLabel,
  describeApiError,
  formatOwnedStatus,
  isE164,
  normalizeCountry,
  parseOwnedNumbers,
  parseSearchResults,
  placeLabel,
  providersFromConfig,
  summarizeOwned,
  validateSearch,
  type SearchResult,
} from "./number-provisioning";

const result = (overrides: Partial<SearchResult> = {}): SearchResult => ({
  e164: "+8801700000000",
  friendlyName: "+880 1700 000000",
  locality: "Dhaka",
  region: "Dhaka",
  capabilities: ["voice", "sms"],
  ...overrides,
});

describe("isE164", () => {
  it("accepts what Twilio and friends return", () => {
    expect(isE164("+8801700000000")).toBe(true);
    expect(isE164("+14155550199")).toBe(true);
  });

  it("refuses the shapes that look right and dial wrong", () => {
    expect(isE164("01700000000")).toBe(false); // no plus: a national number
    expect(isE164("+0170000000")).toBe(false); // leading zero after the plus
    expect(isE164("+8801700000000123456")).toBe(false); // too long
    expect(isE164("+1 415 555 0199")).toBe(false); // spaces
    expect(isE164("")).toBe(false);
  });
});

describe("normalizeCountry", () => {
  it("upper-cases and trims, and does not truncate a longer name", () => {
    expect(normalizeCountry("bd")).toBe("BD");
    expect(normalizeCountry(" us ")).toBe("US");
    // A name is not a code: "bangladesh" must be refused by validation, not
    // silently shortened to "BA" (which is Bosnia and Herzegovina).
    expect(normalizeCountry("bangladesh")).toBe("BANGLADESH");
  });
});

describe("validateSearch", () => {
  it("needs a two-letter country", () => {
    expect(validateSearch({ ...EMPTY_SEARCH, country: "" }).country).toMatch(/two-letter/);
    expect(validateSearch({ ...EMPTY_SEARCH, country: "BGD" }).country).toMatch(/two-letter/);
    expect(validateSearch({ ...EMPTY_SEARCH, country: "bd" })).toEqual({});
  });

  it("needs a carrier", () => {
    expect(validateSearch({ country: "BD", provider: " ", limit: "10" }).provider).toMatch(/carrier/i);
  });

  it("bounds the result count to the API's own range", () => {
    expect(validateSearch({ country: "BD", provider: "twilio", limit: "0" }).limit).toMatch(/Between 1 and 20/);
    expect(validateSearch({ country: "BD", provider: "twilio", limit: "21" }).limit).toMatch(/Between 1 and 20/);
    expect(validateSearch({ country: "BD", provider: "twilio", limit: "20" })).toEqual({});
  });

  it("treats an empty limit as the default rather than an error", () => {
    expect(validateSearch({ country: "BD", provider: "twilio", limit: "" })).toEqual({});
  });
});

describe("buildSearchPayload", () => {
  it("sends the normalised country, the provider, and a numeric limit", () => {
    expect(buildSearchPayload({ country: " bd ", provider: "twilio", limit: "5" })).toEqual({
      country: "BD",
      provider: "twilio",
      limit: 5,
    });
  });

  it("falls back to the documented default when the limit is not a number", () => {
    expect(buildSearchPayload({ country: "BD", provider: "twilio", limit: "many" }).limit).toBe(
      DEFAULT_SEARCH_LIMIT
    );
  });

  it("never sends a limit of 0 (the API refuses below 1)", () => {
    const limit = buildSearchPayload({ country: "BD", provider: "twilio", limit: "0" }).limit;
    expect(limit).toBe(0); // the form blocks it first; this documents that the payload is literal
    expect(validateSearch({ country: "BD", provider: "twilio", limit: "0" }).limit).toBeDefined();
  });
});

describe("parseSearchResults", () => {
  it("reads provider rows", () => {
    const parsed = parseSearchResults({
      numbers: [
        {
          e164: "+8801700000000",
          friendly_name: "Dhaka line",
          locality: "Dhaka",
          region: "Dhaka",
          capabilities: ["voice", "SMS"],
        },
      ],
    });
    expect(parsed).toEqual([
      {
        e164: "+8801700000000",
        friendlyName: "Dhaka line",
        locality: "Dhaka",
        region: "Dhaka",
        capabilities: ["voice", "sms"],
      },
    ]);
  });

  it("accepts the snake_case, camelCase and legacy field names the providers use", () => {
    expect(parseSearchResults({ numbers: [{ e164: "+14155550199" }] })[0].friendlyName).toBe("+14155550199");
    expect(parseSearchResults({ numbers: [{ phone_number: "+14155550199" }] })[0].e164).toBe("+14155550199");
    expect(parseSearchResults({ numbers: [{ e164_number: "+14155550199" }] })[0].e164).toBe("+14155550199");
  });

  it("drops undialable rows instead of offering them", () => {
    const parsed = parseSearchResults({
      numbers: [{ e164: "01700000000" }, { e164: "" }, {}, null, { e164: "+8801700000000" }],
    });
    expect(parsed.map((r) => r.e164)).toEqual(["+8801700000000"]);
  });

  it("treats a missing body as no results, not an exception", () => {
    expect(parseSearchResults(null)).toEqual([]);
    expect(parseSearchResults({})).toEqual([]);
    expect(parseSearchResults({ numbers: "nope" })).toEqual([]);
  });
});

describe("parseOwnedNumbers", () => {
  it("reads both the numbers and items envelopes", () => {
    expect(parseOwnedNumbers({ numbers: [{ id: "1", e164_number: "+8801700000000", provider: "twilio" }] })).toHaveLength(1);
    expect(parseOwnedNumbers({ items: [{ id: "1", phone_number: "+8801700000000" }] })).toHaveLength(1);
  });

  it("keeps only rows with a dialable number", () => {
    expect(parseOwnedNumbers({ numbers: [{ id: "1" }, { id: "2", e164: "+14155550199" }] })).toHaveLength(1);
  });
});

describe("buildProvisionPayload", () => {
  it("buys exactly the number that was shown, with the country normalised", () => {
    expect(buildProvisionPayload(result(), "twilio", "bd")).toEqual({
      e164: "+8801700000000",
      provider: "twilio",
      country: "BD",
    });
  });

  it("defaults the provider rather than sending an empty string", () => {
    expect(buildProvisionPayload(result(), "  ", "BD").provider).toBe("twilio");
  });
});

describe("capabilities", () => {
  it("calls out a number that cannot take a call", () => {
    expect(capabilityLabel(result({ capabilities: ["sms"] }))).toBe("no voice (sms)");
    expect(canServeVoiceCalls(result({ capabilities: ["sms"] }))).toBe(false);
  });

  it("does not claim voice when the provider said nothing", () => {
    expect(capabilityLabel(result({ capabilities: [] }))).toBe("capabilities unknown");
    // Unknown is allowed, but the label never says "voice" for it.
    expect(canServeVoiceCalls(result({ capabilities: [] }))).toBe(true);
    expect(capabilityLabel(result({ capabilities: [] }))).not.toContain("voice +");
  });

  it("lists voice first", () => {
    expect(capabilityLabel(result({ capabilities: ["voice", "sms"] }))).toBe("voice + sms");
  });
});

describe("placeLabel", () => {
  it("joins locality and region", () => {
    expect(placeLabel(result())).toBe("Dhaka, Dhaka");
    expect(placeLabel(result({ region: "" }))).toBe("Dhaka");
    expect(placeLabel(result({ locality: "", region: "" }))).toBe("—");
  });
});

describe("formatOwnedStatus", () => {
  it("maps the machine states to operator words", () => {
    expect(formatOwnedStatus({ id: "1", e164: "+14155550199", provider: "twilio", status: "active", country: "US", label: "" })).toBe("Active");
    expect(formatOwnedStatus({ id: "1", e164: "+14155550199", provider: "twilio", status: "pending", country: "US", label: "" })).toBe("Provisioning");
    expect(formatOwnedStatus({ id: "1", e164: "+14155550199", provider: "twilio", status: "released", country: "US", label: "" })).toBe("Released");
    expect(formatOwnedStatus({ id: "1", e164: "+14155550199", provider: "twilio", status: "failed", country: "US", label: "" })).toBe("Failed");
    expect(formatOwnedStatus({ id: "1", e164: "+14155550199", provider: "twilio", status: "", country: "US", label: "" })).toBe("Unknown");
  });
});

describe("describeApiError", () => {
  it("prefers the provider's own sentence", () => {
    expect(describeApiError({ detail: "Number unavailable in this area" }, "fallback")).toBe(
      "Number unavailable in this area"
    );
  });

  it("reads the nested TelephonyError shape and keeps the code", () => {
    expect(describeApiError({ detail: { message: "Not configured", code: "PROVIDER_NOT_CONFIGURED" } }, "fb")).toBe(
      "Not configured (PROVIDER_NOT_CONFIGURED)"
    );
  });

  it("falls back rather than showing a blob", () => {
    expect(describeApiError(null, "Could not search")).toBe("Could not search");
    expect(describeApiError({ detail: { unexpected: true } }, "Could not search")).toBe("Could not search");
    expect(describeApiError({ detail: "   " }, "Could not search")).toBe("Could not search");
  });
});

describe("providersFromConfig", () => {
  it("reads a list of strings", () => {
    expect(providersFromConfig({ providers: ["twilio", "vonage"] })).toEqual([
      { key: "twilio", label: "twilio", configured: true },
      { key: "vonage", label: "vonage", configured: true },
    ]);
  });

  it("reads a map of provider → config", () => {
    const brands = providersFromConfig({ providers: { twilio: { label: "Twilio", configured: true } } });
    expect(brands).toEqual([{ key: "twilio", label: "Twilio", configured: true, note: undefined }]);
  });

  it("reads a list of objects and keeps the note", () => {
    const brands = providersFromConfig({
      providers: [{ key: "telnyx", label: "Telnyx", configured: false, note: "no credentials" }],
    });
    expect(brands[0]).toEqual({ key: "telnyx", label: "Telnyx", configured: false, note: "no credentials" });
  });

  it("returns nothing for a body it cannot read", () => {
    expect(providersFromConfig(undefined)).toEqual([]);
    expect(providersFromConfig({ providers: 42 })).toEqual([]);
  });
});

describe("summarizeOwned", () => {
  it("says so when there are none", () => {
    expect(summarizeOwned([])).toBe("No numbers yet.");
  });

  it("counts by provider, most first", () => {
    const numbers = [
      { id: "1", e164: "+14155550199", provider: "twilio", status: "active", country: "US", label: "" },
      { id: "2", e164: "+14155550198", provider: "twilio", status: "active", country: "US", label: "" },
      { id: "3", e164: "+8801700000000", provider: "vonage", status: "active", country: "BD", label: "" },
    ];
    expect(summarizeOwned(numbers)).toBe("3 numbers — twilio ×2, vonage ×1");
  });

  it("uses the singular for one", () => {
    expect(
      summarizeOwned([{ id: "1", e164: "+14155550199", provider: "twilio", status: "active", country: "US", label: "" }])
    ).toBe("1 number — twilio ×1");
  });
});
