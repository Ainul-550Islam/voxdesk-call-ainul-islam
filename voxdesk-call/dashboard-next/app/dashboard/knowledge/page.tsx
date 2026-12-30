"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { getToken } from "@/lib/auth";
import { formatDateTime, titleCase } from "@/lib/format";
import type {
  DocumentListResponse,
  KnowledgeGap,
  KnowledgeGapListResponse,
  KnowledgeGapSummary,
  KnowledgeStats,
  SearchResponse,
} from "@/lib/types";

export default function KnowledgePage() {
  const [documents, setDocuments] = useState<DocumentListResponse | null>(null);
  const [stats, setStats] = useState<KnowledgeStats | null>(null);
  const [search, setSearch] = useState("");
  const [results, setResults] = useState<SearchResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [searching, setSearching] = useState(false);
  // F16 — the questions nobody could answer.
  const [gaps, setGaps] = useState<KnowledgeGapListResponse | null>(null);
  const [gapSummary, setGapSummary] = useState<KnowledgeGapSummary | null>(null);
  const [gapStatus, setGapStatus] = useState<"open" | "all">("open");
  const [busyGap, setBusyGap] = useState<string | null>(null);

  useEffect(() => {
    if (!getToken()) return;
    let cancelled = false;
    Promise.all([api.knowledgeDocuments(), api.knowledgeStats()])
      .then(([docs, stat]) => {
        if (cancelled) return;
        setDocuments(docs);
        setStats(stat);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof ApiError ? err.message : "Failed to load knowledge");
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Gaps load separately: a tenant on an older API build still gets documents,
  // and a gap-endpoint failure must not blank the page.
  const loadGaps = useCallback(async (status: "open" | "all") => {
    try {
      const [listing, summary] = await Promise.all([
        api.knowledgeGaps(status),
        api.knowledgeGapSummary(),
      ]);
      setGaps(listing);
      setGapSummary(summary);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load unanswered questions");
    }
  }, []);

  useEffect(() => {
    if (!getToken()) return;
    void loadGaps("open");
  }, [loadGaps]);

  async function changeGapStatus(gap: KnowledgeGap, status: "resolved" | "dismissed") {
    setBusyGap(gap.id);
    setError(null);
    try {
      await api.setKnowledgeGapStatus(gap.id, status);
      await loadGaps(gapStatus);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not update the question");
    } finally {
      setBusyGap(null);
    }
  }

  async function toggleGapStatus() {
    const next = gapStatus === "open" ? "all" : "open";
    setGapStatus(next);
    await loadGaps(next);
  }

  async function runSearch(event: React.FormEvent) {
    event.preventDefault();
    const query = search.trim();
    if (!query) return;
    setSearching(true);
    setError(null);
    try {
      setResults(await api.knowledgeSearch(query));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Search failed");
    } finally {
      setSearching(false);
    }
  }

  if (error) return <div className="error-banner">{error}</div>;
  if (!documents || !stats) return <div className="loading">Loading…</div>;

  return (
    <>
      <header className="page-head">
        <h1>Knowledge base</h1>
        <p className="muted">
          {stats.total_documents} documents · {stats.searchable_chunks} searchable
          chunks · model {stats.embedding_model}
        </p>
      </header>

      <form className="filters" onSubmit={runSearch}>
        <input
          aria-label="Search knowledge"
          placeholder="Search the knowledge base…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <button type="submit" className="primary" disabled={searching}>
          {searching ? "Searching…" : "Search"}
        </button>
      </form>

      {results ? (
        <section className="card">
          <h2>
            Results for “{results.query}” ({results.count})
          </h2>
          {results.results.length === 0 ? (
            <div className="empty">No matching chunks.</div>
          ) : (
            <ul className="hit-list">
              {results.results.map((hit) => (
                <li key={hit.chunk_id}>
                  <div className="hit-head">
                    <strong>{hit.title}</strong>
                    <span className="muted">score {hit.score.toFixed(3)}</span>
                  </div>
                  <p>{hit.text}</p>
                </li>
              ))}
            </ul>
          )}
        </section>
      ) : null}

      <section className="card">
        <div className="hit-head">
          <h2>Unanswered questions</h2>
          <button type="button" onClick={() => void toggleGapStatus()}>
            {gapStatus === "open" ? "Show all" : "Show open only"}
          </button>
        </div>
        <p className="muted">
          What callers asked and the agent could not answer. The text is redacted
          before it is stored — no phone number, e-mail, card or SSN reaches this
          list — and the same question asked twice is one row with a count.
        </p>
        {gapSummary ? (
          <p className="muted">
            {gapSummary.open_total} open · {gapSummary.asked_total} times asked
          </p>
        ) : null}
        {!gaps || gaps.gaps.length === 0 ? (
          <div className="empty">
            Nothing unanswered. Every question so far was covered by the documents.
          </div>
        ) : (
          <div className="table-wrap" tabIndex={0} role="region" aria-label="Data table">
            <table>
              <thead>
                <tr>
                  <th>Question</th>
                  <th>Asked</th>
                  <th>Status</th>
                  <th>Last asked</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {gaps.gaps.map((gap) => (
                  <tr key={gap.id}>
                    <td>{gap.question}</td>
                    <td>{gap.occurrences}</td>
                    <td>
                      <span className={`badge ${gap.status}`}>{titleCase(gap.status)}</span>
                    </td>
                    <td>{formatDateTime(gap.last_seen_at)}</td>
                    <td>
                      {gap.status === "open" ? (
                        <>
                          <button
                            type="button"
                            className="primary"
                            disabled={busyGap === gap.id}
                            onClick={() => void changeGapStatus(gap, "resolved")}
                          >
                            Mark answered
                          </button>{" "}
                          <button
                            type="button"
                            disabled={busyGap === gap.id}
                            onClick={() => void changeGapStatus(gap, "dismissed")}
                          >
                            Dismiss
                          </button>
                        </>
                      ) : (
                        <span className="muted">
                          {gap.resolved_at ? formatDateTime(gap.resolved_at) : "—"}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card">
        <h2>Documents</h2>
        {documents.documents.length === 0 ? (
          <div className="empty">No documents uploaded yet.</div>
        ) : (
          <div className="table-wrap" tabIndex={0} role="region" aria-label="Data table">
            <table>
              <thead>
                <tr>
                  <th>Title</th>
                  <th>Status</th>
                  <th>Type</th>
                  <th>Chunks</th>
                  <th>Size</th>
                  <th>Indexed</th>
                </tr>
              </thead>
              <tbody>
                {documents.documents.map((doc) => (
                  <tr key={doc.id}>
                    <td>{doc.title}</td>
                    <td>
                      <span className={`badge ${doc.status}`}>{titleCase(doc.status)}</span>
                    </td>
                    <td>{doc.source_type}</td>
                    <td>{doc.chunk_count}</td>
                    <td>{doc.file_size}</td>
                    <td>{formatDateTime(doc.indexed_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
