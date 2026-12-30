"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { getToken } from "@/lib/auth";
import type { SiteSetupDraft, SiteSetupFact } from "@/lib/types";

const KIND_LABELS: Record<string, string> = {
  business_name: "Business name",
  phone: "Phone",
  address: "Address",
  opening_hours: "Opening hours",
  service_price: "Service and price",
  faq: "FAQ",
};

export default function WebsiteSetupPage() {
  const [drafts, setDrafts] = useState<SiteSetupDraft[] | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [url, setUrl] = useState("");
  const [picked, setPicked] = useState<number[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const selected = drafts?.find((d) => d.id === selectedId) ?? null;

  async function load() {
    try {
      const rows = await api.siteSetupDrafts();
      setDrafts(rows);
      if (!selectedId && rows.length) setSelectedId(rows[0].id);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load drafts");
    }
  }

  useEffect(() => {
    if (!getToken()) return;
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    setPicked(selected ? selected.approved_facts : []);
  }, [selectedId, selected?.status]);

  async function start(event: React.FormEvent) {
    event.preventDefault();
    const value = url.trim();
    if (!value) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const draft = await api.startSiteSetup(value);
      setUrl("");
      setSelectedId(draft.id);
      setNotice("Reading the website. Refresh in a moment to see the draft facts.");
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not start the site read");
    } finally {
      setBusy(false);
    }
  }

  async function approve() {
    if (!selected || picked.length === 0) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.approveSiteSetupFacts(selected.id, picked);
      setNotice(`Approved ${picked.length} fact(s). Publish to add them to the agent.`);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Approval failed");
    } finally {
      setBusy(false);
    }
  }

  async function publish() {
    if (!selected) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await api.publishSiteSetup(selected.id);
      setNotice(`Published: ${result.published_keys.join(", ") || "nothing new"}.`);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Publish failed");
    } finally {
      setBusy(false);
    }
  }

  function toggle(fact: SiteSetupFact) {
    setPicked((current) =>
      current.includes(fact.index) ? current.filter((i) => i !== fact.index) : [...current, fact.index],
    );
  }

  if (error && !drafts) return <div className="error-banner">{error}</div>;
  if (!drafts) return <div className="loading">Loading…</div>;

  return (
    <>
      <header className="page-head">
        <h1>Website setup</h1>
        <p>
          Paste your website address. We read your public pages and draft what your agent should know:
          hours, services, prices, address and FAQs. Each fact shows the page it came from. Nothing is
          used until you approve the facts you want and publish them.
        </p>
      </header>

      {error && <div className="error-banner">{error}</div>}
      {notice && <div className="notice-banner">{notice}</div>}

      <section className="card">
        <h2>Read a website</h2>
        <form onSubmit={start} className="inline-form">
          <input
            aria-label="Website address"
            placeholder="https://yourbusiness.example"
            value={url}
            maxLength={2048}
            onChange={(e) => setUrl(e.target.value)}
          />
          <button type="submit" disabled={busy || !url.trim()}>Read website</button>
        </form>
      </section>

      <section className="card">
        <h2>Drafts</h2>
        {drafts.length === 0 ? (
          <p>No drafts yet.</p>
        ) : (
          <ul>
            {drafts.map((d) => (
              <li key={d.id}>
                <button type="button" onClick={() => setSelectedId(d.id)} aria-pressed={d.id === selectedId}>
                  {d.source_url}
                </button>{" "}
                <span>{d.status}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <p>
        <Link href="/dashboard/setup/test">Test the agent against the approved facts</Link>
      </p>

      {selected && (
        <section className="card">
          <h2>Draft from {selected.source_url}</h2>
          <p>Status: {selected.status}</p>
          {selected.error && <div className="error-banner">{selected.error}</div>}
          {selected.pages_visited.length > 0 && (
            <p>Pages read: {selected.pages_visited.join(", ")}</p>
          )}

          {selected.facts.length === 0 ? (
            <p>No facts found yet.</p>
          ) : (
            <table>
              <thead>
                <tr>
                  <th aria-label="Approve" />
                  <th>Kind</th>
                  <th>Fact</th>
                  <th>Source page</th>
                  <th>Quote from the page</th>
                </tr>
              </thead>
              <tbody>
                {selected.facts.map((fact) => (
                  <tr key={fact.index}>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`Approve ${fact.key}`}
                        checked={picked.includes(fact.index)}
                        disabled={selected.status === "published" || busy}
                        onChange={() => toggle(fact)}
                      />
                    </td>
                    <td>{KIND_LABELS[fact.kind] ?? fact.kind}</td>
                    <td>{fact.value}</td>
                    <td>
                      <a href={fact.source_url} target="_blank" rel="noreferrer">{fact.source_url}</a>
                    </td>
                    <td><q>{fact.quote}</q></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          {selected.status !== "published" && selected.facts.length > 0 && (
            <div className="inline-form">
              <button type="button" onClick={approve} disabled={busy || picked.length === 0}>
                Approve selected ({picked.length})
              </button>
              <button
                type="button"
                onClick={publish}
                disabled={busy || selected.approved_facts.length === 0}
              >
                Publish approved facts
              </button>
            </div>
          )}
        </section>
      )}
    </>
  );
}
