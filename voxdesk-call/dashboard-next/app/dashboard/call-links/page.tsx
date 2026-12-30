"use client";

// app/dashboard/call-links/page.tsx — F4: the operator's page for public call links.
//
// The whole page is shaped by one fact from the backend: the plaintext key is
// returned **once**, by `POST /api/call-links`, and the server keeps only a
// SHA-256 of it. So this page has two states that must not be confused —
// "here is your new link" (with the URL, the QR, and a copy button) and
// "here are your links" (prefixes only). After the first navigation away, the
// URL is gone for good, and the copy says so instead of pretending otherwise.
//
// No `next/link` or `next/navigation` imports on purpose: this route only needs
// React state and relative `fetch` calls, and keeping it that way is what lets
// the file typecheck in an environment where the Next package's types are
// incomplete.

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  EMPTY_DRAFT,
  LIMITS,
  ONE_TIME_KEY_NOTICE,
  buildCreatePayload,
  linkState,
  originSummary,
  parseLinkList,
  quotaLabel,
  remainingRatio,
  revokeWarning,
  secondsLabel,
  sortLinks,
  stateLabel,
  usageBarColor,
  validateDraft,
  type CallLink,
  type CreatedCallLink,
  type LinkDraft,
} from "@/lib/call-links";

interface AgentOption {
  id: string;
  name: string;
}

const cell: React.CSSProperties = { padding: "10px 12px", borderBottom: "1px solid #e6e6e6", fontSize: 14 };
const head: React.CSSProperties = { ...cell, textAlign: "left", fontWeight: 600, background: "#fafafa" };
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

export default function CallLinksPage() {
  const [links, setLinks] = useState<CallLink[]>([]);
  const [agents, setAgents] = useState<AgentOption[]>([]);
  const [draft, setDraft] = useState<LinkDraft>(EMPTY_DRAFT);
  const [showRevoked, setShowRevoked] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [created, setCreated] = useState<CreatedCallLink | null>(null);
  const [copied, setCopied] = useState(false);
  const [revoking, setRevoking] = useState<CallLink | null>(null);
  const [revokeReason, setRevokeReason] = useState("");

  const problems = useMemo(() => validateDraft(draft), [draft]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [linkRes, agentRes] = await Promise.all([
        fetch(`/api/call-links?include_revoked=${showRevoked ? "true" : "false"}`, { credentials: "include" }),
        fetch("/api/v1/agents", { credentials: "include" }),
      ]);
      if (linkRes.ok) {
        setLinks(parseLinkList(await linkRes.json()));
      } else {
        const body = await linkRes.json().catch(() => null);
        setError(body?.detail?.message ?? "Could not load call links.");
      }
      if (agentRes.ok) {
        const body = await agentRes.json();
        const rows = Array.isArray(body?.items) ? body.items : Array.isArray(body) ? body : [];
        setAgents(
          rows
            .filter((row: unknown): row is { id: string; name?: string } => Boolean(row && typeof (row as { id?: unknown }).id === "string"))
            .map((row: { id: string; name?: string }) => ({ id: row.id, name: row.name ?? row.id }))
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load call links.");
    } finally {
      setLoading(false);
    }
  }, [showRevoked]);

  useEffect(() => {
    void load();
  }, [load]);

  const create = useCallback(async () => {
    if (Object.keys(validateDraft(draft)).length > 0) {
      setError("Fix the highlighted fields first.");
      return;
    }
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch("/api/call-links", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify(buildCreatePayload(draft)),
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) {
        setError(body?.error?.message ?? body?.detail?.message ?? "Could not create the link.");
        return;
      }
      setCreated(body as CreatedCallLink);
      setCopied(false);
      setDraft({ ...EMPTY_DRAFT, agentId: draft.agentId });
      setNotice("Link created. Copy the URL now — it will not be shown again.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create the link.");
    } finally {
      setSaving(false);
    }
  }, [draft, load]);

  const copy = useCallback(async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
    } catch {
      setCopied(false);
      setError("Your browser refused clipboard access — select the URL and copy it by hand.");
    }
  }, []);

  const confirmRevoke = useCallback(async () => {
    if (!revoking) return;
    setSaving(true);
    setError(null);
    try {
      const res = await fetch(`/api/call-links/${revoking.id}/revoke`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ reason: revokeReason.slice(0, 255) }),
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) {
        setError(body?.error?.message ?? body?.detail?.message ?? "Could not revoke the link.");
        return;
      }
      setNotice(`Revoked ${revoking.key_prefix}…. The next visitor is refused.`);
      setRevoking(null);
      setRevokeReason("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not revoke the link.");
    } finally {
      setSaving(false);
    }
  }, [revoking, revokeReason, load]);

  const ordered = useMemo(() => sortLinks(links), [links]);

  return (
    <main style={{ padding: 24, maxWidth: 1100, margin: "0 auto", fontFamily: "system-ui, sans-serif" }}>
      <h1 style={{ fontSize: 22, marginBottom: 4 }}>Call links</h1>
      <p style={{ color: "#555", marginTop: 0, fontSize: 14 }}>
        A call link is a public URL that opens a web call with one agent. It carries its own daily
        allowance and maximum call length, and the key in it is a credential — so it is shown once,
        and revoking is permanent.
      </p>

      {error && (
        <div role="alert" style={{ background: "#fdecea", border: "1px solid #f5c2c0", padding: 10, borderRadius: 6, margin: "12px 0" }}>
          {error}
        </div>
      )}
      {notice && (
        <div role="status" style={{ background: "#e8f5e9", border: "1px solid #b7dfb9", padding: 10, borderRadius: 6, margin: "12px 0" }}>
          {notice}
        </div>
      )}

      {created && (
        <section style={{ border: "1px solid #1f4f8f", borderRadius: 8, padding: 16, margin: "16px 0" }}>
          <h2 style={{ fontSize: 17, marginTop: 0 }}>Your new link</h2>
          <p style={{ fontSize: 13, color: "#7a3b00", background: "#fff4e5", padding: 10, borderRadius: 6 }}>
            {ONE_TIME_KEY_NOTICE}
          </p>
          <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
            <code style={{ background: "#f4f4f4", padding: "8px 10px", borderRadius: 6, wordBreak: "break-all" }}>
              {created.url}
            </code>
            <button type="button" style={button} onClick={() => void copy(created.url)}>
              {copied ? "Copied" : "Copy link"}
            </button>
            <a href={created.qr_png_url} target="_blank" rel="noreferrer" style={{ fontSize: 14 }}>
              Open QR image
            </a>
          </div>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={created.qr_png_url}
            alt="QR code for the new call link"
            width={160}
            height={160}
            style={{ marginTop: 12, border: "1px solid #ddd", borderRadius: 6 }}
          />
          <div style={{ marginTop: 8, fontSize: 13, color: "#555" }}>
            {created.label || "Untitled link"} · {secondsLabel(created.max_call_seconds)} max ·{" "}
            {created.daily_call_cap}/day
          </div>
        </section>
      )}

      <section style={{ border: "1px solid #ddd", borderRadius: 8, padding: 16, margin: "16px 0" }}>
        <h2 style={{ fontSize: 17, marginTop: 0 }}>Create a link</h2>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: 14 }}>
          <div>
            <label style={label} htmlFor="agent">
              Agent
            </label>
            <select
              id="agent"
              style={input}
              value={draft.agentId}
              onChange={(e) => setDraft({ ...draft, agentId: e.target.value })}
            >
              <option value="">Choose an agent…</option>
              {agents.map((agent) => (
                <option key={agent.id} value={agent.id}>
                  {agent.name}
                </option>
              ))}
            </select>
            {problems.agentId && <div style={problemStyle}>{problems.agentId}</div>}
          </div>

          <div>
            <label style={label} htmlFor="label">
              Label (shown to you only)
            </label>
            <input
              id="label"
              style={input}
              value={draft.label}
              maxLength={LIMITS.maxLabelLength}
              placeholder="Front desk — December campaign"
              onChange={(e) => setDraft({ ...draft, label: e.target.value })}
            />
            {problems.label && <div style={problemStyle}>{problems.label}</div>}
          </div>

          <div>
            <label style={label} htmlFor="seconds">
              Maximum call length (seconds)
            </label>
            <input
              id="seconds"
              style={input}
              inputMode="numeric"
              value={draft.maxCallSeconds}
              onChange={(e) => setDraft({ ...draft, maxCallSeconds: e.target.value })}
            />
            <div style={hint}>
              {LIMITS.minCallSeconds}–{LIMITS.maxCallSeconds}s. Empty uses the server default of{" "}
              {LIMITS.defaultCallSeconds}s. The call is cut at this length whatever is happening.
            </div>
            {problems.maxCallSeconds && <div style={problemStyle}>{problems.maxCallSeconds}</div>}
          </div>

          <div>
            <label style={label} htmlFor="cap">
              Calls per day
            </label>
            <input
              id="cap"
              style={input}
              inputMode="numeric"
              value={draft.dailyCallCap}
              onChange={(e) => setDraft({ ...draft, dailyCallCap: e.target.value })}
            />
            <div style={hint}>
              1–{LIMITS.maxDailyCap}. Spent server-side before the call exists, and it resets at
              midnight UTC.
            </div>
            {problems.dailyCallCap && <div style={problemStyle}>{problems.dailyCallCap}</div>}
          </div>

          <div>
            <label style={label} htmlFor="expiry">
              Expires after (days)
            </label>
            <input
              id="expiry"
              style={input}
              inputMode="numeric"
              value={draft.expiresInDays}
              placeholder="never"
              onChange={(e) => setDraft({ ...draft, expiresInDays: e.target.value })}
            />
            {problems.expiresInDays && <div style={problemStyle}>{problems.expiresInDays}</div>}
          </div>

          <div>
            <label style={label} htmlFor="origins">
              Allowed embed origins (optional)
            </label>
            <input
              id="origins"
              style={input}
              value={draft.allowedOrigins}
              placeholder="https://clinic.example, https://booking.example"
              onChange={(e) => setDraft({ ...draft, allowedOrigins: e.target.value })}
            />
            <div style={hint}>Empty means any origin. A path is refused: an Origin header never has one.</div>
            {problems.allowedOrigins && <div style={problemStyle}>{problems.allowedOrigins}</div>}
          </div>
        </div>
        <div style={{ marginTop: 14 }}>
          <button type="button" style={{ ...button, opacity: saving ? 0.6 : 1 }} disabled={saving} onClick={() => void create()}>
            {saving ? "Creating…" : "Create link"}
          </button>
        </div>
      </section>

      <section style={{ border: "1px solid #ddd", borderRadius: 8, padding: 16 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
          <h2 style={{ fontSize: 17, margin: 0 }}>Your links ({ordered.length})</h2>
          <label style={{ fontSize: 13, display: "flex", gap: 6, alignItems: "center" }}>
            <input type="checkbox" checked={showRevoked} onChange={(e) => setShowRevoked(e.target.checked)} />
            Show revoked
          </label>
        </div>

        {loading ? (
          <p style={{ color: "#555" }}>Loading…</p>
        ) : ordered.length === 0 ? (
          <p style={{ color: "#555" }}>
            No links yet. Create one above and share the URL or the QR code — the visitor needs no app.
          </p>
        ) : (
          <table style={{ width: "100%", borderCollapse: "collapse", marginTop: 10 }}>
            <thead>
              <tr>
                <th style={head}>Link</th>
                <th style={head}>State</th>
                <th style={head}>Today</th>
                <th style={head}>Limit</th>
                <th style={head}>Origins</th>
                <th style={head}>Expires</th>
                <th style={head} />
              </tr>
            </thead>
            <tbody>
              {ordered.map((link) => {
                const state = linkState(link);
                const ratio = remainingRatio(link);
                return (
                  <tr key={link.id}>
                    <td style={cell}>
                      <div style={{ fontWeight: 600 }}>{link.label || "Untitled link"}</div>
                      <div style={{ color: "#666", fontSize: 12 }}>
                        {link.key_prefix}… · agent {link.agent_id}
                      </div>
                    </td>
                    <td style={cell}>{stateLabel(state)}</td>
                    <td style={cell}>
                      <div style={{ fontSize: 12, marginBottom: 4 }}>{quotaLabel(link)}</div>
                      <div style={{ height: 6, background: "#eee", borderRadius: 3, width: 120 }}>
                        <div
                          style={{
                            height: 6,
                            width: `${Math.round(ratio * 100)}%`,
                            background: usageBarColor(ratio),
                            borderRadius: 3,
                          }}
                        />
                      </div>
                    </td>
                    <td style={cell}>
                      {secondsLabel(link.max_call_seconds)} / {link.daily_call_cap} per day
                    </td>
                    <td style={cell}>{originSummary(link)}</td>
                    <td style={cell}>
                      {link.expires_at ? new Date(link.expires_at).toLocaleDateString() : "Never"}
                    </td>
                    <td style={cell}>
                      {link.revoked_at ? (
                        <span style={{ color: "#666", fontSize: 12 }}>Revoked</span>
                      ) : (
                        <button
                          type="button"
                          style={{ ...button, background: "#fff", color: "#b3261e", borderColor: "#b3261e" }}
                          onClick={() => {
                            setRevoking(link);
                            setRevokeReason("");
                          }}
                        >
                          Revoke
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </section>

      {revoking && (
        <div
          role="dialog"
          aria-modal="true"
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(0,0,0,0.35)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 16,
          }}
        >
          <div style={{ background: "#fff", borderRadius: 8, padding: 20, maxWidth: 520, width: "100%" }}>
            <h2 style={{ fontSize: 17, marginTop: 0 }}>Revoke this link?</h2>
            <p style={{ fontSize: 14 }}>{revokeWarning(revoking)}</p>
            <label style={label} htmlFor="reason">
              Reason (kept in the audit trail)
            </label>
            <input
              id="reason"
              style={input}
              value={revokeReason}
              maxLength={255}
              placeholder="Posted in the wrong group chat"
              onChange={(e) => setRevokeReason(e.target.value)}
            />
            <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", marginTop: 16 }}>
              <button type="button" style={{ ...button, background: "#fff", color: "#333", borderColor: "#ccc" }} onClick={() => setRevoking(null)}>
                Cancel
              </button>
              <button
                type="button"
                style={{ ...button, background: "#b3261e", borderColor: "#b3261e", opacity: saving ? 0.6 : 1 }}
                disabled={saving}
                onClick={() => void confirmRevoke()}
              >
                {saving ? "Revoking…" : "Revoke permanently"}
              </button>
            </div>
          </div>
        </div>
      )}
    </main>
  );
}
