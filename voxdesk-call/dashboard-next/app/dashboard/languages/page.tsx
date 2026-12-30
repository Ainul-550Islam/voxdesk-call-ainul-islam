"use client";

import { useEffect, useMemo, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { getToken } from "@/lib/auth";
import type { Language, LanguageRoundtrip, LanguagesCatalog } from "@/lib/types";

/**
 * Part 7 P31: languages from the providers' own lists.
 *
 * Shows whether each language is `tested` (a round-trip check passed) or `untested`, and whether
 * a configured STT and TTS provider both support it. P32: a language can only be enabled once it
 * has its safety phrases (AI disclosure, opt-out words, "I want a person"); the row lists what is
 * missing and the server refuses the enable otherwise.
 */
export default function LanguagesPage() {
  const [catalog, setCatalog] = useState<LanguagesCatalog | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [results, setResults] = useState<Record<string, LanguageRoundtrip | string>>({});
  const [enableErrors, setEnableErrors] = useState<Record<string, string>>({});

  async function load(q: string) {
    try {
      setCatalog(await api.languagesCatalog(q));
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load languages");
    }
  }

  useEffect(() => {
    if (getToken()) load("");
  }, []);

  useEffect(() => {
    if (!getToken()) return;
    const handle = setTimeout(() => load(query), 250);
    return () => clearTimeout(handle);
  }, [query]);

  async function check(language: Language) {
    setBusy((b) => ({ ...b, [language.code]: true }));
    try {
      const out = await api.runLanguageRoundtrip(language.code);
      setResults((r) => ({ ...r, [language.code]: out }));
      await load(query);
    } catch (err) {
      const message = err instanceof ApiError ? err.message : "Round-trip check failed";
      setResults((r) => ({ ...r, [language.code]: message }));
    } finally {
      setBusy((b) => ({ ...b, [language.code]: false }));
    }
  }

  async function toggle(language: Language) {
    setBusy((b) => ({ ...b, [language.code]: true }));
    try {
      if (language.enabled) {
        await api.disableLanguage(language.code);
      } else {
        await api.enableLanguage(language.code);
      }
      setEnableErrors((e) => ({ ...e, [language.code]: "" }));
      await load(query);
    } catch (err) {
      const message = err instanceof ApiError ? err.message : "Could not change the language";
      setEnableErrors((e) => ({ ...e, [language.code]: message }));
    } finally {
      setBusy((b) => ({ ...b, [language.code]: false }));
    }
  }

  const rows = useMemo(() => catalog?.languages ?? [], [catalog]);

  return (
    <div style={{ padding: 24, maxWidth: 1100 }}>
      <h1 style={{ fontSize: 22, fontWeight: 600, marginBottom: 4 }}>Languages</h1>
      <p style={{ color: "#555", marginBottom: 16 }}>
        Languages come from each speech provider&apos;s published list. A call is only sent to a provider that
        lists the language. <strong>Untested</strong> means no round-trip check has passed yet.
      </p>

      {error && (
        <div role="alert" style={{ background: "#fdecec", padding: 12, borderRadius: 6, marginBottom: 12 }}>
          {error}
        </div>
      )}

      {catalog && (
        <div style={{ display: "flex", gap: 24, marginBottom: 16, flexWrap: "wrap" }}>
          <Stat label="Distinct languages" value={catalog.distinct_languages} />
          <Stat label="Tested" value={catalog.tested_count} />
          <Stat label="Untested" value={catalog.untested_count} />
          <Stat label="Routable now" value={catalog.routable_count} />
        </div>
      )}

      <input
        aria-label="Search languages"
        placeholder="Search by name or code"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        style={{ padding: 8, width: 320, border: "1px solid #ccc", borderRadius: 6, marginBottom: 16 }}
      />

      {catalog && (
        <details style={{ marginBottom: 16 }}>
          <summary>Speech providers ({catalog.providers.length})</summary>
          <table style={{ marginTop: 8, borderCollapse: "collapse", fontSize: 14 }}>
            <thead>
              <tr>
                <th style={th}>Category</th>
                <th style={th}>Provider</th>
                <th style={th}>Configured</th>
                <th style={th}>Note</th>
              </tr>
            </thead>
            <tbody>
              {catalog.providers.map((p) => (
                <tr key={`${p.category}:${p.provider}`}>
                  <td style={td}>{p.category.toUpperCase()}</td>
                  <td style={td}>{p.provider}</td>
                  <td style={td}>{p.configured ? "yes" : "no"}</td>
                  <td style={td}>{p.reason || "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}

      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 14 }}>
        <thead>
          <tr>
            <th style={th}>Language</th>
            <th style={th}>Code</th>
            <th style={th}>Status</th>
            <th style={th}>Speech-to-text</th>
            <th style={th}>Text-to-speech</th>
            <th style={th}>Routing</th>
            <th style={th}>Check</th>
            <th style={th}>Enable</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((language) => {
            const result = results[language.code];
            return (
              <tr key={language.code}>
                <td style={td}>{language.name}</td>
                <td style={td}>{language.code}</td>
                <td style={td}>
                  <span
                    style={{
                      padding: "2px 8px",
                      borderRadius: 999,
                      background: language.status === "tested" ? "#e6f6ea" : "#f1f1f1",
                    }}
                  >
                    {language.status}
                  </span>
                </td>
                <td style={td}>{language.stt_providers.join(", ") || "none"}</td>
                <td style={td}>{language.tts_providers.join(", ") || "none"}</td>
                <td style={td}>
                  {language.routable
                    ? `STT ${language.selected_stt}, TTS ${language.selected_tts}`
                    : language.reason}
                </td>
                <td style={td}>
                  <button
                    type="button"
                    disabled={!language.routable || busy[language.code]}
                    onClick={() => check(language)}
                  >
                    {busy[language.code] ? "Checking…" : "Run check"}
                  </button>
                  {typeof result === "string" && <div style={{ color: "#a00" }}>{result}</div>}
                  {result && typeof result !== "string" && (
                    <div style={{ color: result.passed ? "#070" : "#a00" }}>
                      {result.passed ? "Passed" : "Failed"} ({Math.round(result.score * 100)}%) via{" "}
                      {result.stt_provider}/{result.tts_provider}
                    </div>
                  )}
                </td>
                <td style={td}>
                  <button
                    type="button"
                    disabled={busy[language.code] || (!language.enabled && !language.phrases_ready)}
                    title={
                      language.phrases_ready
                        ? undefined
                        : `Needs safety phrases: ${language.missing_phrases.join(", ")}`
                    }
                    onClick={() => toggle(language)}
                  >
                    {language.enabled ? "Disable" : "Enable"}
                  </button>
                  <div style={{ color: language.enabled ? "#070" : "#555", fontSize: 12 }}>
                    {language.enabled ? "Enabled" : "Not enabled"}
                  </div>
                  {!language.phrases_ready && (
                    <div style={{ color: "#a60", fontSize: 12 }}>
                      Missing phrases: {language.missing_phrases.join(", ")}
                    </div>
                  )}
                  {enableErrors[language.code] && (
                    <div role="alert" style={{ color: "#a00", fontSize: 12 }}>
                      {enableErrors[language.code]}
                    </div>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>

      {catalog && rows.length === 0 && <p style={{ marginTop: 16 }}>No language matches that search.</p>}
    </div>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div>
      <div style={{ fontSize: 20, fontWeight: 600 }}>{value}</div>
      <div style={{ color: "#555", fontSize: 13 }}>{label}</div>
    </div>
  );
}

const th: React.CSSProperties = { textAlign: "left", borderBottom: "1px solid #ddd", padding: "6px 8px" };
const td: React.CSSProperties = { borderBottom: "1px solid #f0f0f0", padding: "6px 8px", verticalAlign: "top" };
