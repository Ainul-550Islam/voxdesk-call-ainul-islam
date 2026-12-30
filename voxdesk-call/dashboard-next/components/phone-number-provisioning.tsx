"use client";

// components/phone-number-provisioning.tsx — F4: buy a number without leaving the dashboard.
//
// The panel is deliberately two steps, not one:
//
//   1. **Search** the carrier for the country the operator typed.
//   2. **Provision** the exact number that came back from that search.
//
// The second step never accepts a typed number. A dashboard that lets someone
// type `+880...` and then bills for it is a dashboard where a typo becomes a
// monthly charge for a number nobody can call — so the button carries the E.164
// that the provider just offered, and nothing else.
//
// Numbers with no voice capability are shown but not offered: this product
// answers phone calls, and an SMS-only number would provision successfully and
// then never ring.

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  EMPTY_SEARCH,
  buildProvisionPayload,
  buildSearchPayload,
  canServeVoiceCalls,
  capabilityLabel,
  describeApiError,
  parseSearchResults,
  placeLabel,
  providersFromConfig,
  validateSearch,
  type ProviderBrand,
  type SearchDraft,
  type SearchResult,
} from "@/lib/number-provisioning";

const input: React.CSSProperties = {
  width: "100%",
  padding: "8px 10px",
  border: "1px solid #ccc",
  borderRadius: 6,
  fontSize: 14,
};
const label: React.CSSProperties = { display: "block", fontWeight: 600, fontSize: 13, marginBottom: 4 };
const hint: React.CSSProperties = { color: "#555", fontSize: 12, marginTop: 2 };
const problemStyle: React.CSSProperties = { color: "#b3261e", fontSize: 12, marginTop: 2 };
const button: React.CSSProperties = {
  padding: "8px 14px",
  borderRadius: 6,
  border: "1px solid #1f4f8f",
  background: "#1f4f8f",
  color: "#fff",
  fontSize: 14,
  cursor: "pointer",
};
const cell: React.CSSProperties = { padding: "8px 10px", borderBottom: "1px solid #eee", fontSize: 14 };
const head: React.CSSProperties = { ...cell, textAlign: "left", fontWeight: 600, background: "#fafafa" };

export interface PhoneNumberProvisioningProps {
  /** Called after a successful provision so the parent can refresh its list. */
  onProvisioned?: (e164: string) => void;
}

export default function PhoneNumberProvisioning({ onProvisioned }: PhoneNumberProvisioningProps) {
  const [providers, setProviders] = useState<ProviderBrand[]>([]);
  const [draft, setDraft] = useState<SearchDraft>(EMPTY_SEARCH);
  const [results, setResults] = useState<SearchResult[]>([]);
  const [searching, setSearching] = useState(false);
  const [provisioning, setProvisioning] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [searched, setSearched] = useState(false);

  const problems = useMemo(() => validateSearch(draft), [draft]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const res = await fetch("/api/phone-numbers", { credentials: "include" });
        if (!res.ok) return;
        const body = await res.json();
        if (cancelled) return;
        const brands = providersFromConfig(body);
        setProviders(brands);
        const firstConfigured = brands.find((brand) => brand.configured);
        if (firstConfigured) setDraft((current) => ({ ...current, provider: firstConfigured.key }));
      } catch {
        // A missing provider list is not fatal: the search still works with the default.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const search = useCallback(async () => {
    if (Object.keys(validateSearch(draft)).length > 0) {
      setError("Fix the highlighted fields first.");
      return;
    }
    setSearching(true);
    setError(null);
    setNotice(null);
    setResults([]);
    try {
      const res = await fetch("/api/phone-numbers/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify(buildSearchPayload(draft)),
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) {
        setError(describeApiError(body, "The carrier search failed. Try again or pick another carrier."));
        return;
      }
      const found = parseSearchResults(body);
      setResults(found);
      setSearched(true);
      if (found.length === 0) {
        setNotice("The carrier returned no numbers for that country. Try another country or carrier.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "The carrier search failed.");
    } finally {
      setSearching(false);
    }
  }, [draft]);

  const provision = useCallback(
    async (result: SearchResult) => {
      setProvisioning(result.e164);
      setError(null);
      setNotice(null);
      try {
        const res = await fetch("/api/phone-numbers/provision", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "include",
          body: JSON.stringify(buildProvisionPayload(result, draft.provider, draft.country)),
        });
        const body = await res.json().catch(() => null);
        if (!res.ok) {
          setError(describeApiError(body, `Could not provision ${result.e164}.`));
          return;
        }
        setNotice(`${result.e164} is yours. Assign an agent to it below to start answering calls.`);
        setResults((current) => current.filter((row) => row.e164 !== result.e164));
        onProvisioned?.(result.e164);
      } catch (err) {
        setError(err instanceof Error ? err.message : `Could not provision ${result.e164}.`);
      } finally {
        setProvisioning(null);
      }
    },
    [draft.provider, draft.country, onProvisioned]
  );

  const configuredProviders = providers.filter((brand) => brand.configured);

  return (
    <section style={{ border: "1px solid #ddd", borderRadius: 8, padding: 16, margin: "16px 0" }}>
      <h2 style={{ fontSize: 17, marginTop: 0 }}>Get a number</h2>
      <p style={{ color: "#555", fontSize: 13, marginTop: 0 }}>
        Search the carrier for a country, then buy one of the numbers it offers. Provisioning charges
        your carrier account, so nothing is bought until you press the button on a specific number.
      </p>

      {error && (
        <div role="alert" style={{ background: "#fdecea", border: "1px solid #f5c2c0", padding: 10, borderRadius: 6, margin: "10px 0" }}>
          {error}
        </div>
      )}
      {notice && (
        <div role="status" style={{ background: "#e8f5e9", border: "1px solid #b7dfb9", padding: 10, borderRadius: 6, margin: "10px 0" }}>
          {notice}
        </div>
      )}

      <div style={{ display: "grid", gridTemplateColumns: "120px minmax(0, 1fr) 120px auto", gap: 12, alignItems: "end" }}>
        <div>
          <label style={label} htmlFor="country">
            Country
          </label>
          <input
            id="country"
            style={input}
            value={draft.country}
            maxLength={2}
            placeholder="BD"
            onChange={(e) => setDraft({ ...draft, country: e.target.value.toUpperCase() })}
          />
          {problems.country && <div style={problemStyle}>{problems.country}</div>}
        </div>
        <div>
          <label style={label} htmlFor="provider">
            Carrier
          </label>
          <select
            id="provider"
            style={input}
            value={draft.provider}
            onChange={(e) => setDraft({ ...draft, provider: e.target.value })}
          >
            {(configuredProviders.length > 0 ? configuredProviders : providers).map((brand) => (
              <option key={brand.key} value={brand.key}>
                {brand.label}
              </option>
            ))}
            {providers.length === 0 && <option value="twilio">twilio</option>}
          </select>
          {problems.provider && <div style={problemStyle}>{problems.provider}</div>}
        </div>
        <div>
          <label style={label} htmlFor="limit">
            Results
          </label>
          <input
            id="limit"
            style={input}
            inputMode="numeric"
            value={draft.limit}
            onChange={(e) => setDraft({ ...draft, limit: e.target.value })}
          />
          {problems.limit && <div style={problemStyle}>{problems.limit}</div>}
        </div>
        <button type="button" style={{ ...button, opacity: searching ? 0.6 : 1 }} disabled={searching} onClick={() => void search()}>
          {searching ? "Searching…" : "Search"}
        </button>
      </div>

      <div style={hint}>
        Only carriers this deployment holds credentials for are offered first; a carrier with no
        credentials fails at the provider, not in this form.
      </div>

      {results.length > 0 && (
        <table style={{ width: "100%", borderCollapse: "collapse", marginTop: 14 }}>
          <thead>
            <tr>
              <th style={head}>Number</th>
              <th style={head}>Place</th>
              <th style={head}>Capabilities</th>
              <th style={head} />
            </tr>
          </thead>
          <tbody>
            {results.map((result) => (
              <tr key={result.e164}>
                <td style={cell}>
                  <div style={{ fontWeight: 600 }}>{result.e164}</div>
                  {result.friendlyName !== result.e164 && (
                    <div style={{ color: "#666", fontSize: 12 }}>{result.friendlyName}</div>
                  )}
                </td>
                <td style={cell}>{placeLabel(result)}</td>
                <td style={cell}>
                  <span style={{ color: canServeVoiceCalls(result) ? "#1f7a3d" : "#b3261e" }}>
                    {capabilityLabel(result)}
                  </span>
                </td>
                <td style={cell}>
                  <button
                    type="button"
                    style={{
                      ...button,
                      opacity: provisioning === result.e164 || !canServeVoiceCalls(result) ? 0.5 : 1,
                    }}
                    disabled={provisioning === result.e164 || !canServeVoiceCalls(result)}
                    onClick={() => void provision(result)}
                    title={
                      canServeVoiceCalls(result)
                        ? `Provision ${result.e164}`
                        : "The carrier says this number cannot take voice calls."
                    }
                  >
                    {provisioning === result.e164 ? "Provisioning…" : "Provision"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {searched && results.length === 0 && !searching && (
        <p style={{ color: "#555", fontSize: 13 }}>No numbers to show. Search again to refresh the list.</p>
      )}
    </section>
  );
}
