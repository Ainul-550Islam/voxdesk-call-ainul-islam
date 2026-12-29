"use client";

import { useEffect, useMemo, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type {
  Language,
  LanguageCatalog,
  LanguageRoundtripResult,
} from "@/lib/types";

const inputStyle: React.CSSProperties = {
  width: "100%",
  padding: "9px 11px",
  borderRadius: 8,
  border: "1px solid #d8d8e2",
  background: "#fff",
  color: "#17171f",
};
const buttonStyle: React.CSSProperties = {
  padding: "8px 12px",
  borderRadius: 8,
  border: "1px solid #d8d8e2",
  background: "#fff",
  color: "#17171f",
  cursor: "pointer",
};
const badgeStyle = (color: string, background: string): React.CSSProperties => ({
  display: "inline-block",
  padding: "3px 7px",
  borderRadius: 999,
  fontSize: 11,
  fontWeight: 700,
  color,
  background,
});

function messageFor(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "The language request failed";
}

function ProviderList({ language, category }: { language: Language; category: "stt" | "tts" }) {
  const rows = category === "stt" ? language.stt : language.tts;
  if (!rows.length) return <div className="muted">No provider mapping catalogued.</div>;
  return (
    <div style={{ display: "grid", gap: 8 }}>
      {rows.map((row) => (
        <div key={`${row.category}:${row.provider}`} style={{ padding: 10, border: "1px solid #e5e5ec", borderRadius: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
            <strong>{row.provider}</strong>
            <span style={badgeStyle(row.selectable ? "#087443" : "#8a4b08", row.selectable ? "#e9f8f0" : "#fff4df")}>
              {row.selectable ? "selectable" : row.implemented ? "not configured/selectable" : "not implemented"}
            </span>
          </div>
          <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
            provider code: {row.provider_code} · locale: {row.locale}
          </div>
          {row.reason && <div style={{ fontSize: 12, color: "#8a4b08", marginTop: 4 }}>{row.reason}</div>}
        </div>
      ))}
    </div>
  );
}

export default function LanguagesPage() {
  const [catalog, setCatalog] = useState<LanguageCatalog | null>(null);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<Language | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [sentence, setSentence] = useState("");
  const [roundtrip, setRoundtrip] = useState<LanguageRoundtripResult | null>(null);

  async function load(refresh = false) {
    setLoading(true);
    setError(null);
    try {
      const next = await api.languages(refresh);
      setCatalog(next);
      setSelected((current) => {
        if (!current) return null;
        return next.languages.find((row) => row.code === current.code) ?? current;
      });
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(); }, []);

  const filtered = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    const rows = catalog?.languages ?? [];
    if (!needle) return rows;
    return rows.filter((row) =>
      [row.code, row.label, row.native, ...row.stt_providers, ...row.tts_providers]
        .join(" ")
        .toLocaleLowerCase()
        .includes(needle),
    );
  }, [catalog, query]);

  function inspect(row: Language) {
    setSelected(row);
    setRoundtrip(null);
    setNotice(null);
    setError(null);
    setSentence(row.sample_sentence || row.safety?.sample_sentence || "");
  }

  async function enable(row: Language) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await api.enableLanguage(row.code);
      setNotice(`Enabled ${result.language} for future calls. Configuration validated; no live provider call was made.`);
      await load();
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
    }
  }

  async function testRoundtrip() {
    if (!selected) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    setRoundtrip(null);
    try {
      const result = await api.runLanguageRoundtrip(selected.code, { sentence: sentence || undefined });
      setRoundtrip(result);
      setNotice(result.passed ? "Round-trip text comparison passed." : "Round-trip did not pass; inspect the transcript and error.");
      await load();
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
    }
  }

  if (loading && !catalog) return <div className="loading" data-testid="languages-loading">Loading provider language catalog…</div>;

  return (
    <main style={{ display: "grid", gap: 18 }}>
      <header className="page-head">
        <h1>Languages & safety</h1>
        <p className="muted">
          Provider-backed language discovery. Catalog support is not a live provider test; enablement also requires complete localized safety phrases.
        </p>
      </header>

      {error && <div className="error-banner" role="alert">{error}</div>}
      {notice && <div role="status" style={{ padding: 10, borderRadius: 8, background: "#eef8f1", color: "#17633b" }}>{notice}</div>}

      {catalog && (
        <section className="card" style={{ padding: 16 }}>
          <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginBottom: 12 }}>
            <div><strong>{catalog.distinct_language_count}</strong><div className="muted">distinct catalog entries</div></div>
            <div><strong>{catalog.routeable_count}</strong><div className="muted">configured STT + TTS routes</div></div>
            <div><strong>{catalog.tested_count}</strong><div className="muted">round-trip recorded</div></div>
          </div>
          <p className="muted" style={{ fontSize: 12 }}>{catalog.note}</p>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <input aria-label="Search languages" placeholder="Search language, code, or provider" value={query} onChange={(event) => setQuery(event.target.value)} style={{ ...inputStyle, maxWidth: 420 }} />
            <button type="button" style={buttonStyle} onClick={() => void load(true)} disabled={busy}>Refresh catalog</button>
          </div>
        </section>
      )}

      <section className="card" style={{ padding: 16 }}>
        <h2>Language catalog</h2>
        <div style={{ display: "grid", gap: 8, marginTop: 12 }}>
          {filtered.map((row) => (
            <article key={row.code} style={{ display: "grid", gridTemplateColumns: "minmax(180px, 1fr) auto", gap: 12, alignItems: "center", padding: 12, border: "1px solid #e5e5ec", borderRadius: 10 }}>
              <button type="button" onClick={() => inspect(row)} style={{ textAlign: "left", border: 0, background: "transparent", padding: 0, cursor: "pointer", color: "inherit" }}>
                <strong>{row.label} <span className="muted">({row.code})</span></strong>
                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>{row.native} · {row.stt_providers.length} STT / {row.tts_providers.length} TTS mappings</div>
              </button>
              <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap", justifyContent: "flex-end" }}>
                <span style={badgeStyle(row.status === "tested" ? "#175cd3" : "#5b5b68", row.status === "tested" ? "#eaf2ff" : "#f0f0f4")}>{row.status}</span>
                <span style={badgeStyle(row.routeable ? "#087443" : "#8a4b08", row.routeable ? "#e9f8f0" : "#fff4df")}>{row.routeable ? "routeable" : "not routeable"}</span>
                <span style={badgeStyle(row.safety_ready ? "#087443" : "#a12222", row.safety_ready ? "#e9f8f0" : "#fff0f0")}>{row.safety_ready ? "safety ready" : "safety missing"}</span>
                <button type="button" style={{ ...buttonStyle, opacity: row.enableable && !busy ? 1 : 0.5 }} disabled={!row.enableable || busy} onClick={() => void enable(row)}>Enable</button>
              </div>
            </article>
          ))}
          {!filtered.length && <div className="muted">No languages match this search.</div>}
        </div>
      </section>

      {selected && (
        <section className="card" style={{ padding: 16 }} data-testid="language-detail">
          <div style={{ display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
            <div>
              <h2 style={{ margin: 0 }}>{selected.label} ({selected.code})</h2>
              <p className="muted">{selected.native} · {selected.status} · {selected.routeable ? "routeable" : "no configured complete route"}</p>
            </div>
            <button type="button" style={buttonStyle} onClick={() => void enable(selected)} disabled={!selected.enableable || busy}>Enable this language</button>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(250px, 1fr))", gap: 12, marginTop: 16 }}>
            <div><h3>STT providers</h3><ProviderList language={selected} category="stt" /></div>
            <div><h3>TTS providers</h3><ProviderList language={selected} category="tts" /></div>
          </div>

          <div style={{ marginTop: 16, padding: 12, borderRadius: 8, background: selected.safety_ready ? "#f0faf4" : "#fff5f5" }}>
            <h3>Safety phrases</h3>
            {selected.safety ? (
              <div style={{ display: "grid", gap: 6, fontSize: 13 }}>
                <div><strong>AI disclosure:</strong> {selected.safety.ai_disclosure}</div>
                <div><strong>Opt-out:</strong> {selected.safety.opt_out_words.join(", ")}</div>
                <div><strong>Human request:</strong> {selected.safety.human_request.join(" | ")}</div>
                <div><strong>Complaint:</strong> {selected.safety.complaint.join(" | ")}</div>
              </div>
            ) : (
              <div>No complete safety profile. Enable is refused until AI disclosure, opt-out, human-request, complaint, replies, and a sample sentence are supplied.</div>
            )}
            {selected.missing.length > 0 && <div style={{ marginTop: 8, color: "#a12222" }}>Missing/blocked: {selected.missing.join(", ")}</div>}
          </div>

          <div style={{ marginTop: 16 }}>
            <h3>Round-trip check (TTS → STT)</h3>
            <p className="muted" style={{ fontSize: 12 }}>This compares normalized text; it does not establish real-world accuracy. A fake transport is never marked as a live provider call.</p>
            <textarea aria-label="Round-trip sentence" rows={3} value={sentence} onChange={(event) => setSentence(event.target.value)} style={inputStyle} />
            <button type="button" style={{ ...buttonStyle, marginTop: 8 }} disabled={busy || !selected.supported} onClick={() => void testRoundtrip()}>Run round-trip</button>
          </div>

          {roundtrip && (
            <div style={{ marginTop: 14, padding: 12, border: "1px solid #e5e5ec", borderRadius: 8 }}>
              <strong>{roundtrip.passed ? "Passed" : "Failed"}</strong>
              <div className="muted">similarity {roundtrip.similarity} · live provider call: {roundtrip.live_provider_call ? "yes" : "no"}</div>
              {roundtrip.transcribed && <div style={{ marginTop: 8 }}><strong>Transcript:</strong> {roundtrip.transcribed}</div>}
              {roundtrip.error && <div style={{ color: "#a12222", marginTop: 8 }}>{roundtrip.error}</div>}
              {roundtrip.audio_wav_base64 && (
                <audio controls style={{ width: "100%", marginTop: 12 }} src={`data:audio/wav;base64,${roundtrip.audio_wav_base64}`} aria-label="Round-trip sample audio" />
              )}
            </div>
          )}
        </section>
      )}
    </main>
  );
}
