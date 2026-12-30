"use client";

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { getToken } from "@/lib/auth";
import type { SpamEntry, SpamEvent } from "@/lib/types";

const RULE_LABELS: Record<string, string> = {
  blocklist: "On the block list",
  call_burst: "Called too many times in 10 minutes",
  attestation_failed: "Caller ID failed verification",
};

export default function SpamPage() {
  const [entries, setEntries] = useState<SpamEntry[] | null>(null);
  const [events, setEvents] = useState<SpamEvent[]>([]);
  const [phone, setPhone] = useState("");
  const [listKind, setListKind] = useState<"allow" | "block">("block");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const [e, ev] = await Promise.all([api.spamEntries(), api.spamEvents()]);
      setEntries(e);
      setEvents(ev);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load the spam shield");
    }
  }

  useEffect(() => {
    if (!getToken()) return;
    load();
  }, []);

  async function add(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.addSpamEntry({ phone: phone.trim(), list_kind: listKind, reason: reason.trim() });
      setPhone("");
      setReason("");
      setNotice(`Saved to the ${listKind} list.`);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the number");
    } finally {
      setBusy(false);
    }
  }

  async function run(action: () => Promise<unknown>, done: string) {
    setError(null);
    setNotice(null);
    try {
      await action();
      setNotice(done);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The change was not saved");
    }
  }

  if (error && !entries) return <div className="error-banner">{error}</div>;
  if (!entries) return <div className="loading">Loading…</div>;

  const active = entries.filter((e) => e.removed_at === null);

  return (
    <>
      <header className="page-head">
        <h1>Spam shield</h1>
        <p>
          Calls from numbers on the block list, or from a number that calls over and over, are rejected
          before the agent answers. Every block is listed below and can be reversed. Numbers on the allow
          list are never blocked.
        </p>
      </header>

      {error && <div className="error-banner">{error}</div>}
      {notice && <div className="notice-banner">{notice}</div>}

      <section className="card">
        <h2>Add a number</h2>
        <form onSubmit={add} className="inline-form">
          <input
            aria-label="Phone number"
            placeholder="+8801XXXXXXXXX"
            value={phone}
            maxLength={32}
            onChange={(e) => setPhone(e.target.value)}
          />
          <select aria-label="List" value={listKind} onChange={(e) => setListKind(e.target.value as "allow" | "block")}>
            <option value="block">Block</option>
            <option value="allow">Allow</option>
          </select>
          <input
            aria-label="Reason"
            placeholder="Reason (optional)"
            value={reason}
            maxLength={120}
            onChange={(e) => setReason(e.target.value)}
          />
          <button type="submit" disabled={busy || phone.trim().length < 6}>Save</button>
        </form>
      </section>

      <section className="card">
        <h2>Lists ({active.length})</h2>
        {active.length === 0 ? (
          <p>No numbers on a list.</p>
        ) : (
          <table>
            <thead>
              <tr><th>Number</th><th>List</th><th>Reason</th><th>Source</th><th /></tr>
            </thead>
            <tbody>
              {active.map((row) => (
                <tr key={row.id}>
                  <td>{row.phone}</td>
                  <td>{row.list_kind}</td>
                  <td>{row.reason || "—"}</td>
                  <td>{row.source}</td>
                  <td>
                    <button type="button" onClick={() => run(() => api.removeSpamEntry(row.id), "Removed from the list.")}>
                      Remove
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card">
        <h2>Screened calls</h2>
        {events.length === 0 ? (
          <p>No calls have been blocked or flagged.</p>
        ) : (
          <table>
            <thead>
              <tr><th>When</th><th>From</th><th>Decision</th><th>Why</th><th /></tr>
            </thead>
            <tbody>
              {events.map((ev) => (
                <tr key={ev.id}>
                  <td>{new Date(ev.created_at).toLocaleString()}</td>
                  <td>{ev.from_number}</td>
                  <td>{ev.reversed ? "reversed" : ev.decision}</td>
                  <td>{RULE_LABELS[ev.rule] ?? ev.rule}</td>
                  <td>
                    {ev.decision === "blocked" && !ev.reversed && (
                      <button
                        type="button"
                        onClick={() => run(() => api.reverseSpamEvent(ev.id), "Block reversed; the number is now allowed.")}
                      >
                        Reverse block
                      </button>
                    )}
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
