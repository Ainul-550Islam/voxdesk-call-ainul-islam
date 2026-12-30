"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { getToken } from "@/lib/auth";
import type { SelftestRun, SiteSetupDraft } from "@/lib/types";

const POLL_MS = 3000;

export default function SelftestPage() {
  const [drafts, setDrafts] = useState<SiteSetupDraft[] | null>(null);
  const [draftId, setDraftId] = useState("");
  const [agentId, setAgentId] = useState("");
  const [agentVersion, setAgentVersion] = useState("1");
  const [agentKind, setAgentKind] = useState<"voice" | "chat">("voice");
  const [run, setRun] = useState<SelftestRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!getToken()) return;
    api
      .siteSetupDrafts()
      .then((rows) => {
        const testable = rows.filter((d) => d.status === "approved" || d.status === "published");
        setDrafts(testable);
        if (testable.length) setDraftId(testable[0].id);
      })
      .catch((err) => setError(err instanceof ApiError ? err.message : "Failed to load drafts"));
  }, []);

  // Poll the run until it finishes. The worker writes the result; the page only reads it.
  useEffect(() => {
    if (!run || run.status === "done" || run.status === "failed") return;
    const timer = setTimeout(async () => {
      try {
        setRun(await api.selftestRun(run.id));
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Could not refresh the run");
      }
    }, POLL_MS);
    return () => clearTimeout(timer);
  }, [run]);

  async function start(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const started = await api.startSelftest(draftId, {
        agent_id: agentId.trim(),
        agent_version_number: Number(agentVersion),
        agent_kind: agentKind,
      });
      setRun(started);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not start the self-test");
    } finally {
      setBusy(false);
    }
  }

  if (error && !drafts) return <div className="error-banner">{error}</div>;
  if (!drafts) return <div className="loading">Loading…</div>;

  const score = run && run.status === "done" ? `${run.passed} of ${run.total} passed` : null;

  return (
    <>
      <header className="page-head">
        <h1>Agent self-test</h1>
        <p>
          Each approved fact becomes a question. The agent answers it through a simulated call, and the
          reply is checked against the fact. A wrong answer is marked wrong and shows the page it came from.
          Needs a live model: without one the test fails rather than passing.
        </p>
        <p><Link href="/dashboard/setup">Back to website setup</Link></p>
      </header>

      {error && <div className="error-banner">{error}</div>}

      {drafts.length === 0 ? (
        <section className="card">
          <p>No approved draft yet. Approve facts on the website setup page first.</p>
        </section>
      ) : (
        <section className="card">
          <h2>Run a self-test</h2>
          <form onSubmit={start} className="inline-form">
            <select aria-label="Draft" value={draftId} onChange={(e) => setDraftId(e.target.value)}>
              {drafts.map((d) => (
                <option key={d.id} value={d.id}>{d.source_url} ({d.approved_facts.length} approved)</option>
              ))}
            </select>
            <input
              aria-label="Agent ID"
              placeholder="Agent ID"
              value={agentId}
              maxLength={128}
              onChange={(e) => setAgentId(e.target.value)}
            />
            <input
              aria-label="Agent version"
              type="number"
              min={1}
              value={agentVersion}
              onChange={(e) => setAgentVersion(e.target.value)}
            />
            <select aria-label="Agent kind" value={agentKind} onChange={(e) => setAgentKind(e.target.value as "voice" | "chat")}>
              <option value="voice">voice</option>
              <option value="chat">chat</option>
            </select>
            <button type="submit" disabled={busy || !draftId || !agentId.trim()}>Run self-test</button>
          </form>
        </section>
      )}

      {run && (
        <section className="card">
          <h2>Scorecard</h2>
          <p>Status: {run.status}{score ? ` — ${score}` : ""}</p>
          {run.status === "failed" && <div className="error-banner">{run.error || "The self-test could not run."}</div>}
          {run.items.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Question</th>
                  <th>Expected (approved fact)</th>
                  <th>Agent reply</th>
                  <th>Result</th>
                  <th>Source page</th>
                </tr>
              </thead>
              <tbody>
                {run.items.map((item) => (
                  <tr key={`${item.fact_index}-${item.question}`}>
                    <td>{item.question}</td>
                    <td>{item.expected}</td>
                    <td>{item.reply || "(no reply)"}</td>
                    <td>{item.passed ? "Pass" : `Fail: ${item.reason}`}</td>
                    <td>
                      <a href={item.source_url} target="_blank" rel="noreferrer">{item.source_url}</a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      )}
    </>
  );
}
