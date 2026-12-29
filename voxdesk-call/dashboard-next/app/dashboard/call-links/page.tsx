// File: dashboard-next/app/dashboard/call-links/page.tsx — public call links (P11)
//
// One screen, because the whole feature is one sentence: "make me a link my
// customers can tap and talk to the agent." Everything here serves that:
//
// * **Create** — pick an agent, name the link, set the ceiling and the daily
//   cap. The language decides which copy the public page opens in.
// * **Share** — copy, QR, WhatsApp, Viber, and "copy for imo". A link that
//   cannot be shared from the phone it was created on is not shipped: imo, like
//   most chat apps in Bangladesh, does not accept a web share sheet, so it gets
//   a clipboard button that says what it is for.
// * **Withdraw** — disable (a poster keeps its URL but the link answers 410) and
//   rotate (new URL, new key, old poster dead). Both are one click and both
//   revoke the credential, so "turned off" really means off.
// * **Metering** — today's minutes are shown per link against the cap, from the
//   server's measured call durations, not from a client-side counter.

"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { GlassCard } from "@/components/enterprise/GlassCard";
import { SectionHeader } from "@/components/enterprise/SectionHeader";
import type { CallLink } from "@/lib/types";

interface AgentOption {
  id: string;
  name: string;
}

const LANGUAGES: Array<{ value: "auto" | "bn" | "en"; label: string }> = [
  { value: "auto", label: "Auto (caller's browser)" },
  { value: "bn", label: "বাংলা (Bangla)" },
  { value: "en", label: "English" },
];

export default function CallLinksPage() {
  const [links, setLinks] = useState<CallLink[]>([]);
  const [agents, setAgents] = useState<AgentOption[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  // create form
  const [agentId, setAgentId] = useState("");
  const [label, setLabel] = useState("");
  const [language, setLanguage] = useState<"auto" | "bn" | "en">("auto");
  const [maxCallSeconds, setMaxCallSeconds] = useState(600);
  const [dailyMinutesCap, setDailyMinutesCap] = useState(60);
  const [recordingNotice, setRecordingNotice] = useState(true);
  const [creating, setCreating] = useState(false);

  // one-time public key, shown after create/rotate and never again
  const [freshKey, setFreshKey] = useState<{ linkId: string; key: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [list, agentRows] = await Promise.all([api.listCallLinks(), api.listAgents()]);
      setLinks(list.items ?? []);
      const options: AgentOption[] = (Array.isArray(agentRows) ? agentRows : [])
        .map((row) => ({ id: String(row.id ?? ""), name: String(row.name ?? "Untitled") }))
        .filter((option) => option.id !== "");
      setAgents(options);
      setAgentId((current) => current || options[0]?.id || "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load call links");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const copyText = useCallback(async (text: string, what: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setStatus(`${what} copied.`);
    } catch {
      setError(`Could not copy ${what.toLowerCase()} — your browser blocked clipboard access.`);
    }
  }, []);

  const handleCreate = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!agentId) {
      setError("Choose the agent this link should reach.");
      return;
    }
    setCreating(true);
    setError(null);
    setStatus(null);
    try {
      const created = await api.createCallLink({
        agent_id: agentId,
        label: label.trim() || undefined,
        language,
        max_call_seconds: maxCallSeconds,
        daily_minutes_cap: dailyMinutesCap,
        recording_notice: recordingNotice,
      });
      setFreshKey(
        created.public_key ? { linkId: created.id, key: created.public_key } : null,
      );
      setStatus(
        `Created ${created.public_url}. Share that URL — the page needs no other credential.`,
      );
      setLabel("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create the call link");
    } finally {
      setCreating(false);
    }
  };

  const handleRotate = async (link: CallLink) => {
    const ok = window.confirm(
      `Rotate "${link.label || link.slug}"? The old URL stops working immediately and any printed poster becomes dead.`,
    );
    if (!ok) return;
    setBusyId(link.id);
    setError(null);
    setStatus(null);
    try {
      const rotated = await api.rotateCallLink(link.id);
      setFreshKey(
        rotated.public_key ? { linkId: rotated.id, key: rotated.public_key } : null,
      );
      setStatus(`Rotated. The link is now ${rotated.public_url}.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to rotate the link");
    } finally {
      setBusyId(null);
    }
  };

  const handleDisable = async (link: CallLink) => {
    const ok = window.confirm(
      `Disable "${link.label || link.slug}"? Callers will see that the link is switched off, and its key is revoked.`,
    );
    if (!ok) return;
    setBusyId(link.id);
    setError(null);
    setStatus(null);
    try {
      await api.disableCallLink(link.id);
      setStatus("Link disabled and its key revoked.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to disable the link");
    } finally {
      setBusyId(null);
    }
  };

  const handleDownloadQr = async (link: CallLink) => {
    setBusyId(link.id);
    setError(null);
    try {
      const blob = await api.callLinkQrPng(link.id);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `call-link-${link.slug}.png`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to download the QR code");
    } finally {
      setBusyId(null);
    }
  };

  const shareOnWhatsApp = (link: CallLink) => {
    const text = encodeURIComponent(
      `আমাদের সাথে কল করুন / Call us: ${link.public_url}`,
    );
    window.open(`https://wa.me/?text=${text}`, "_blank", "noopener,noreferrer");
  };

  const shareOnViber = (link: CallLink) => {
    // Viber's documented forward scheme. It opens the app's share screen; a
    // desktop browser without Viber simply does nothing, which is why the copy
    // button sits next to it.
    const text = encodeURIComponent(`Call us: ${link.public_url}`);
    window.location.href = `viber://forward?text=${text}`;
  };

  const totalMinutesToday = useMemo(
    () => links.reduce((sum, link) => sum + (link.usage?.minutes_used ?? 0), 0),
    [links],
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1.5rem", padding: "1.5rem" }}>
      <SectionHeader
        eyebrow="Voice AI Control Plane · Part 11"
        title="Public call links"
        description="A link anyone can tap to talk to your agent — no login, no app. Share it on WhatsApp, Viber or imo, or print the QR code on a poster."
      />

      {error && (
        <div
          role="alert"
          style={{
            padding: "0.75rem 1rem",
            borderRadius: "0.6rem",
            background: "rgba(239, 68, 68, 0.16)",
            border: "1px solid rgba(239, 68, 68, 0.4)",
            color: "#fca5a5",
            fontSize: "0.84rem",
          }}
        >
          {error}
        </div>
      )}

      {status && (
        <div
          role="status"
          style={{
            padding: "0.75rem 1rem",
            borderRadius: "0.6rem",
            background: "rgba(16, 185, 129, 0.16)",
            border: "1px solid rgba(16, 185, 129, 0.4)",
            color: "#6ee7b7",
            fontSize: "0.84rem",
          }}
        >
          {status}
        </div>
      )}

      {freshKey && (
        <GlassCard>
          <p style={{ margin: 0, fontSize: "0.82rem", color: "#fcd34d" }}>
            This link&apos;s public key, shown once:
          </p>
          <code
            style={{
              display: "block",
              marginTop: "0.5rem",
              padding: "0.6rem 0.75rem",
              borderRadius: "0.45rem",
              background: "rgba(15, 23, 42, 0.9)",
              color: "#e2e8f0",
              fontSize: "0.78rem",
              wordBreak: "break-all",
            }}
          >
            {freshKey.key}
          </code>
          <p style={{ margin: "0.5rem 0 0", fontSize: "0.74rem", color: "#94a3b8" }}>
            The call page itself never carries this key — it only carries the slug — so you do
            not need to paste it anywhere. Copy it now if you are handing the link to another
            integration; it cannot be read back later.
          </p>
          <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.6rem" }}>
            <button
              type="button"
              onClick={() => void copyText(freshKey.key, "Public key")}
              style={buttonStyle("#1d4ed8")}
            >
              Copy key
            </button>
            <button type="button" onClick={() => setFreshKey(null)} style={buttonStyle("#334155")}>
              Dismiss
            </button>
          </div>
        </GlassCard>
      )}

      <GlassCard>
        <form
          onSubmit={handleCreate}
          data-testid="create-call-link-form"
          style={{
            display: "grid",
            gridTemplateColumns: "1.1fr 1.2fr 150px 130px 130px auto",
            gap: "0.75rem",
            alignItems: "end",
          }}
        >
          <label style={labelStyle}>
            Agent
            <select
              value={agentId}
              onChange={(event) => setAgentId(event.target.value)}
              style={inputStyle}
              required
            >
              {agents.length === 0 && <option value="">No agents yet</option>}
              {agents.map((agent) => (
                <option key={agent.id} value={agent.id}>
                  {agent.name}
                </option>
              ))}
            </select>
          </label>
          <label style={labelStyle}>
            Link name (for you)
            <input
              type="text"
              placeholder="Counter poster · Mirpur"
              value={label}
              onChange={(event) => setLabel(event.target.value)}
              style={inputStyle}
            />
          </label>
          <label style={labelStyle}>
            Page language
            <select
              value={language}
              onChange={(event) =>
                setLanguage(event.target.value as "auto" | "bn" | "en")
              }
              style={inputStyle}
            >
              {LANGUAGES.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label style={labelStyle}>
            Max seconds
            <input
              type="number"
              min={30}
              max={1800}
              step={30}
              value={maxCallSeconds}
              onChange={(event) => setMaxCallSeconds(Number(event.target.value))}
              style={inputStyle}
            />
          </label>
          <label style={labelStyle}>
            Minutes / day
            <input
              type="number"
              min={1}
              max={600}
              value={dailyMinutesCap}
              onChange={(event) => setDailyMinutesCap(Number(event.target.value))}
              style={inputStyle}
            />
          </label>
          <button
            type="submit"
            disabled={creating || agents.length === 0}
            style={buttonStyle(creating ? "#334155" : "#2563eb")}
          >
            {creating ? "Creating…" : "Create link"}
          </button>
        </form>
        <label
          style={{
            display: "flex",
            gap: "0.4rem",
            alignItems: "center",
            marginTop: "0.75rem",
            fontSize: "0.76rem",
            color: "#cbd5e1",
          }}
        >
          <input
            type="checkbox"
            checked={recordingNotice}
            onChange={(event) => setRecordingNotice(event.target.checked)}
          />
          Play a recording notice on the public page (caller is told the call is recorded)
        </label>
        <p style={{ margin: "0.5rem 0 0", fontSize: "0.74rem", color: "#94a3b8" }}>
          Limits are enforced by the server on every call: a per-IP rate limit, the
          maximum length above (the call is ended at the ceiling), and the daily
          minutes cap. Today: {totalMinutesToday.toFixed(1)} minutes across all links.
        </p>
      </GlassCard>

      {loading ? (
        <p style={{ color: "#94a3b8", fontSize: "0.85rem" }}>Loading call links…</p>
      ) : links.length === 0 ? (
        <GlassCard>
          <p style={{ margin: 0, color: "#cbd5e1", fontSize: "0.85rem" }}>
            No call links yet. Create one above and you can put the URL in a WhatsApp
            message within a minute.
          </p>
        </GlassCard>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
          {links.map((link) => {
            const used = link.usage?.minutes_used ?? 0;
            const cap = link.usage?.minutes_cap ?? link.daily_minutes_cap;
            const pct = cap > 0 ? Math.min(100, (used / cap) * 100) : 0;
            const agentName =
              agents.find((agent) => agent.id === link.agent_id)?.name ?? link.agent_id;
            return (
              <GlassCard key={link.id}>
                <div
                  style={{
                    display: "flex",
                    gap: "1.25rem",
                    flexWrap: "wrap",
                    justifyContent: "space-between",
                  }}
                >
                  <div style={{ flex: "1 1 320px", minWidth: 0 }}>
                    <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
                      <h3 style={{ margin: 0, fontSize: "1rem", color: "#f8fafc" }}>
                        {link.label || link.slug}
                      </h3>
                      <span
                        style={{
                          fontSize: "0.68rem",
                          padding: "0.15rem 0.45rem",
                          borderRadius: "999px",
                          border: `1px solid ${link.enabled ? "rgba(16,185,129,0.5)" : "rgba(248,113,113,0.5)"}`,
                          color: link.enabled ? "#6ee7b7" : "#fca5a5",
                        }}
                      >
                        {link.enabled ? "live" : "disabled"}
                      </span>
                    </div>
                    <p style={{ margin: "0.35rem 0 0", fontSize: "0.76rem", color: "#94a3b8" }}>
                      {agentName} · {link.language.toUpperCase()} · max{" "}
                      {link.max_call_seconds}s · cap {link.daily_minutes_cap} min/day
                    </p>
                    <code
                      style={{
                        display: "inline-block",
                        marginTop: "0.4rem",
                        padding: "0.35rem 0.55rem",
                        borderRadius: "0.4rem",
                        background: "rgba(15, 23, 42, 0.9)",
                        color: "#93c5fd",
                        fontSize: "0.76rem",
                        wordBreak: "break-all",
                      }}
                    >
                      {link.public_url}
                    </code>

                    <div style={{ marginTop: "0.55rem" }}>
                      <div
                        style={{
                          height: 6,
                          borderRadius: 999,
                          background: "rgba(148,163,184,0.25)",
                          overflow: "hidden",
                        }}
                      >
                        <div
                          style={{
                            width: `${pct}%`,
                            height: "100%",
                            background: pct >= 100 ? "#f87171" : "#38bdf8",
                          }}
                        />
                      </div>
                      <p style={{ margin: "0.3rem 0 0", fontSize: "0.72rem", color: "#94a3b8" }}>
                        {used.toFixed(1)} of {cap} minutes used today ·{" "}
                        {link.usage?.calls_today ?? 0} call(s)
                        {link.usage?.exhausted ? " · cap reached" : ""}
                      </p>
                    </div>

                    <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap", marginTop: "0.7rem" }}>
                      <button
                        type="button"
                        style={buttonStyle("#0f766e")}
                        onClick={() => void copyText(link.public_url, "Link")}
                      >
                        Copy URL
                      </button>
                      <a
                        href={link.public_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        style={{ ...buttonStyle("#1e293b"), textDecoration: "none" }}
                      >
                        Open page
                      </a>
                      <button
                        type="button"
                        style={buttonStyle("#166534")}
                        onClick={() => shareOnWhatsApp(link)}
                      >
                        WhatsApp
                      </button>
                      <button
                        type="button"
                        style={buttonStyle("#5b21b6")}
                        onClick={() => shareOnViber(link)}
                      >
                        Viber
                      </button>
                      <button
                        type="button"
                        style={buttonStyle("#7c2d12")}
                        onClick={() => void copyText(link.public_url, "Link for imo")}
                      >
                        Copy for imo
                      </button>
                      <button
                        type="button"
                        style={buttonStyle("#1e40af")}
                        disabled={busyId === link.id}
                        onClick={() => void handleDownloadQr(link)}
                      >
                        Download QR
                      </button>
                      <button
                        type="button"
                        style={buttonStyle("#78350f")}
                        disabled={busyId === link.id}
                        onClick={() => void handleRotate(link)}
                      >
                        Rotate
                      </button>
                      <button
                        type="button"
                        style={buttonStyle("#7f1d1d")}
                        disabled={busyId === link.id || !link.enabled}
                        onClick={() => void handleDisable(link)}
                      >
                        Disable
                      </button>
                    </div>
                  </div>

                  {link.qr_svg ? (
                    <div
                      aria-label={`QR code for ${link.public_url}`}
                      style={{
                        width: 148,
                        height: 148,
                        padding: 6,
                        background: "#ffffff",
                        borderRadius: "0.5rem",
                        flex: "0 0 auto",
                      }}
                      // The SVG is produced by `app/services/qr_service.py` from
                      // the link URL: its matrix is drawn as path geometry, not
                      // text, so there is nothing here that could carry markup.
                      dangerouslySetInnerHTML={{ __html: link.qr_svg }}
                    />
                  ) : null}
                </div>
              </GlassCard>
            );
          })}
        </div>
      )}
    </div>
  );
}

const labelStyle: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  gap: "0.3rem",
  fontSize: "0.76rem",
  color: "#cbd5e1",
};

const inputStyle: React.CSSProperties = {
  padding: "0.5rem 0.7rem",
  borderRadius: "0.45rem",
  border: "1px solid rgba(148, 163, 184, 0.25)",
  background: "rgba(15, 23, 42, 0.85)",
  color: "#f8fafc",
};

function buttonStyle(background: string): React.CSSProperties {
  return {
    padding: "0.42rem 0.7rem",
    borderRadius: "0.45rem",
    border: "1px solid rgba(148, 163, 184, 0.25)",
    background,
    color: "#f8fafc",
    fontSize: "0.75rem",
    cursor: "pointer",
  };
}
