"use client";

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { getToken } from "@/lib/auth";
import type { VocabularyKind, VocabularyTerm } from "@/lib/types";

const KINDS: VocabularyKind[] = ["product", "person", "place", "other"];
const MAX_TERMS = 100;

export default function VocabularyPage() {
  const [terms, setTerms] = useState<VocabularyTerm[] | null>(null);
  const [term, setTerm] = useState("");
  const [kind, setKind] = useState<VocabularyKind>("product");
  const [boost, setBoost] = useState("2");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setTerms(await api.vocabularyTerms());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load vocabulary");
    }
  }

  useEffect(() => {
    if (!getToken()) return;
    load();
  }, []);

  async function addTerm(event: React.FormEvent) {
    event.preventDefault();
    const value = term.trim();
    if (!value) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.addVocabularyTerm({ term: value, kind, boost: Number(boost) || 2 });
      setTerm("");
      setNotice(`Added "${value}".`);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not add the term");
    } finally {
      setBusy(false);
    }
  }

  async function removeTerm(row: VocabularyTerm) {
    setError(null);
    try {
      await api.deleteVocabularyTerm(row.id);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not remove the term");
    }
  }

  async function importFile(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const csv = await file.text();
      const result = await api.importVocabulary(csv);
      const parts = [`Added ${result.added.length}`, `skipped ${result.skipped.length} duplicate(s)`];
      if (result.errors.length) parts.push(`${result.errors.length} row(s) not imported: ${result.errors.join("; ")}`);
      setNotice(parts.join(", ") + ".");
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Import failed");
    } finally {
      setBusy(false);
    }
  }

  if (error && !terms) return <div className="error-banner">{error}</div>;
  if (!terms) return <div className="loading">Loading…</div>;

  return (
    <>
      <header className="page-head">
        <h1>Vocabulary</h1>
        <p>
          Product and person names your business uses. They are sent to the speech-to-text
          provider as boost terms, so callers&apos; words are heard correctly. Up to {MAX_TERMS} terms.
        </p>
      </header>

      {error && <div className="error-banner">{error}</div>}
      {notice && <div className="notice-banner">{notice}</div>}

      <section className="card">
        <h2>Add a term</h2>
        <form onSubmit={addTerm} className="inline-form">
          <input
            aria-label="Term"
            placeholder="e.g. Zenith Plus or Dr. Rahim"
            value={term}
            maxLength={64}
            onChange={(e) => setTerm(e.target.value)}
          />
          <select aria-label="Kind" value={kind} onChange={(e) => setKind(e.target.value as VocabularyKind)}>
            {KINDS.map((k) => (
              <option key={k} value={k}>{k}</option>
            ))}
          </select>
          <input
            aria-label="Boost"
            type="number"
            min={1}
            max={10}
            step={0.5}
            value={boost}
            onChange={(e) => setBoost(e.target.value)}
            title="How strongly to favour this word (1 to 10)"
          />
          <button type="submit" disabled={busy || !term.trim()}>Add</button>
        </form>
      </section>

      <section className="card">
        <h2>Import from CSV</h2>
        <p>One term per line: <code>term,kind,boost</code>. A header row is optional. Kind and boost may be left blank.</p>
        <input type="file" accept=".csv,text/csv" onChange={importFile} disabled={busy} aria-label="CSV file" />
      </section>

      <section className="card">
        <h2>Terms ({terms.length}/{MAX_TERMS})</h2>
        {terms.length === 0 ? (
          <p>No terms yet. Add the names callers are most likely to say.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Term</th>
                <th>Kind</th>
                <th>Boost</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {terms.map((row) => (
                <tr key={row.id}>
                  <td>{row.term}</td>
                  <td>{row.kind}</td>
                  <td>{row.boost}</td>
                  <td>
                    <button type="button" onClick={() => removeTerm(row)}>Remove</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}
