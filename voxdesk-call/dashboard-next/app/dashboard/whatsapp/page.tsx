// File: dashboard-next/app/dashboard/whatsapp/page.tsx — WhatsApp voice (P12)
//
// The screen answers three questions and nothing else:
//
// 1. **Is WhatsApp calling switched on for this business?** — answered from
//    Twilio, live, on every load (`GET /api/whatsapp-calling`). There is no
//    "setup complete" flag stored anywhere, so this page cannot show a stale
//    green tick over a sender that has gone offline.
// 2. **What is still missing?** — the checklist splits into what the server can
//    measure (credentials, the saved sender, the sender's status, the messaging
//    limit, the voice endpoint, the "Call now" template) and the six jobs only a
//    human can do: Meta verification, the call button in WhatsApp Manager, the
//    first real call. The manual list is shown verbatim so nobody waits for code
//    that cannot arrive.
// 3. **Can I send the button right now?** — the "Call now" template is the only
//    way a customer can start a call from the chat, and the API refuses to send
//    it while the setup is incomplete, with the missing item named.

"use client";

import React, { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { GlassCard } from "@/components/enterprise/GlassCard";
import { SectionHeader } from "@/components/enterprise/SectionHeader";
import type { WhatsAppSetup } from "@/lib/types";

export default function WhatsAppCallsPage() {
  const [setup, setSetup] = useState<WhatsAppSetup | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // sender form
  const [e164, setE164] = useState("");
  const [senderSid, setSenderSid] = useState("");
  // voice endpoint
  const [applicationSid, setApplicationSid] = useState("");
  // the two outbound template actions
  const [toNumber, setToNumber] = useState("");

  const load = useCallback(async (announce = false) => {
    setLoading(true);
    setError(null);
    try {
      const state = await api.getWhatsAppSetup();
      setSetup(state);
      setE164((current) => current || state.sender?.e164 || "");
      setSenderSid((current) => current || state.sender?.sender_sid || "");
      setApplicationSid(
        (current) => current || state.twilio?.voice_application_sid || "",
      );
      if (announce) setStatus("Re-checked against Twilio.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load the WhatsApp setup");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handleSaveSender = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const state = await api.saveWhatsAppSender({
        e164: e164.trim(),
        sender_sid: senderSid.trim(),
      });
      setSetup(state);
      setStatus(
        state.sender
          ? `Saved ${state.sender.whatsapp_address}. This number is now a tenant number with the WhatsApp capability.`
          : "Saved.",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save the sender");
    } finally {
      setBusy(false);
    }
  };

  const handleVoiceApplication = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const state = await api.setWhatsAppVoiceApplication(applicationSid.trim());
      setSetup(state);
      setStatus(
        "Voice endpoint set. WhatsApp calling is active on the sender once Twilio finishes updating it.",
      );
    } catch (err) {
      // Twilio refuses this below a 2,000-conversation limit; the API passes that
      // message through instead of hiding it behind "try again".
      setError(err instanceof Error ? err.message : "Twilio refused the voice endpoint");
    } finally {
      setBusy(false);
    }
  };

  const handleSendButton = async () => {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const result = await api.sendWhatsAppCallButton(toNumber.trim());
      setStatus(
        `"Call now" sent (${result.status}). The customer taps it to call this agent.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send the call button");
    } finally {
      setBusy(false);
    }
  };

  const handleSendPermission = async () => {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const result = await api.sendWhatsAppCallPermission(toNumber.trim());
      setStatus(
        `Call permission requested (${result.status}). The answer arrives as ACCEPTED or REJECTED on the sender's messaging webhook.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to request call permission");
    } finally {
      setBusy(false);
    }
  };

  const ready = setup?.can_send_call_button ?? false;
  const blocking = (setup?.checklist ?? []).filter((item) => item.blocking && !item.done);

  return (
    <main style={{ padding: "1.25rem", display: "flex", flexDirection: "column", gap: "1rem" }}>
      <SectionHeader
        title="WhatsApp Calls"
        description="Let a customer call the agent from the same WhatsApp chat they already use."
      />

      <div
        style={{
          padding: "0.7rem 0.9rem",
          borderRadius: "0.5rem",
          fontSize: "0.8rem",
          background: ready ? "rgba(22, 163, 74, 0.16)" : "rgba(217, 119, 6, 0.16)",
          border: `1px solid ${ready ? "rgba(34, 197, 94, 0.4)" : "rgba(245, 158, 11, 0.4)"}`,
          color: "#f8fafc",
        }}
      >
        {loading
          ? "Checking the sender with Twilio…"
          : ready
            ? "Ready. Customers can call this agent from WhatsApp."
            : `Not ready yet — ${blocking.length} item${blocking.length === 1 ? "" : "s"} to finish: ${blocking.map((item) => item.title).join("; ") || "see the checklist"}.`}
      </div>

      {error && (
        <div
          style={{
            padding: "0.6rem 0.8rem",
            borderRadius: "0.5rem",
            background: "rgba(220, 38, 38, 0.15)",
            border: "1px solid rgba(248, 113, 113, 0.4)",
            color: "#fecaca",
            fontSize: "0.8rem",
          }}
        >
          {error}
        </div>
      )}
      {status && (
        <div
          style={{
            padding: "0.6rem 0.8rem",
            borderRadius: "0.5rem",
            background: "rgba(37, 99, 235, 0.15)",
            border: "1px solid rgba(96, 165, 250, 0.4)",
            color: "#bfdbfe",
            fontSize: "0.8rem",
          }}
        >
          {status}
        </div>
      )}

      <GlassCard>
        <SectionHeader title="The sender number" description="One WhatsApp sender per business." />
        <form
          onSubmit={handleSaveSender}
          style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: "0.75rem" }}
        >
          <label style={labelStyle}>
            Sender number (E.164)
            <input
              type="tel"
              placeholder="+8801700000000"
              value={e164}
              onChange={(event) => setE164(event.target.value)}
              style={inputStyle}
              required
            />
          </label>
          <label style={labelStyle}>
            Twilio Sender SID (XE…)
            <input
              type="text"
              placeholder="XE0000000000000000000000000000000"
              value={senderSid}
              onChange={(event) => setSenderSid(event.target.value)}
              style={inputStyle}
            />
          </label>
          <button type="submit" disabled={busy} style={buttonStyle(busy ? "#334155" : "#2563eb")}>
            {busy ? "Saving…" : "Save sender"}
          </button>
        </form>
        {setup?.sender && (
          <p style={mutedStyle}>
            Stored as a tenant number with the <code>whatsapp</code> capability:{" "}
            <strong>{setup.sender.whatsapp_address}</strong> · status {setup.sender.status}
          </p>
        )}
      </GlassCard>

      <GlassCard>
        <SectionHeader
          title="Voice endpoint"
          description={`Point the sender's Voice Configuration at ${setup?.voice_url ?? "/telephony/voice"}.`}
        />
        <form onSubmit={handleVoiceApplication} style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap" }}>
          <label style={{ ...labelStyle, flex: 1, minWidth: 260 }}>
            TwiML Application SID (AP…)
            <input
              type="text"
              placeholder="AP00000000000000000000000000000000"
              value={applicationSid}
              onChange={(event) => setApplicationSid(event.target.value)}
              style={inputStyle}
              required
            />
          </label>
          <button
            type="submit"
            disabled={busy || !setup?.sender?.sender_sid}
            style={buttonStyle(busy || !setup?.sender?.sender_sid ? "#334155" : "#0f766e")}
          >
            {busy ? "Applying…" : "Set on sender"}
          </button>
        </form>
        <p style={mutedStyle}>
          Twilio only saves this once the WhatsApp Business Account has a messaging limit of
          2,000 conversations. If it refuses, the message you see here is Twilio&apos;s own.
        </p>
      </GlassCard>

      <GlassCard>
        <SectionHeader
          title="Sender status"
          description="Measured from Twilio's Senders API each time this page loads."
        />
        {setup?.twilio_error && (
          <p style={{ ...mutedStyle, color: "#fca5a5" }}>
            {setup.twilio_error.message} ({setup.twilio_error.code})
          </p>
        )}
        {setup?.twilio ? (
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.78rem", color: "#e2e8f0" }}>
            <tbody>
              <Row label="Status" value={setup.twilio.status || "—"} />
              <Row label="Sender" value={setup.twilio.sender_id || "—"} />
              <Row
                label="Voice application"
                value={setup.twilio.voice_application_sid || "not set"}
              />
              <Row label="Messaging limit" value={setup.twilio.messaging_limit || "not reported"} />
              <Row label="Quality rating" value={setup.twilio.quality_rating || "—"} />
            </tbody>
          </table>
        ) : (
          <p style={mutedStyle}>
            {setup?.sender
              ? "Save a Sender SID (XE…) to read the live status from Twilio."
              : "No sender saved yet."}
          </p>
        )}
        <button
          type="button"
          onClick={() => void load(true)}
          disabled={loading}
          style={{ ...buttonStyle("#1e293b"), marginTop: "0.7rem" }}
        >
          {loading ? "Checking…" : "Run setup check"}
        </button>
      </GlassCard>

      <GlassCard>
        <SectionHeader
          title="What is still missing"
          description="Each line is either measured by the server or marked as a manual step."
        />
        <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "flex", flexDirection: "column", gap: "0.5rem" }}>
          {(setup?.checklist ?? []).map((item) => (
            <li
              key={item.key}
              style={{
                display: "flex",
                gap: "0.6rem",
                alignItems: "flex-start",
                fontSize: "0.78rem",
                color: "#e2e8f0",
              }}
            >
              <span aria-hidden style={{ fontSize: "0.95rem", lineHeight: "1.1" }}>
                {item.done ? "✅" : item.blocking ? "⛔" : "◻️"}
              </span>
              <span>
                <strong>{item.title}</strong>
                <br />
                <span style={{ color: "#94a3b8" }}>{item.detail}</span>
              </span>
            </li>
          ))}
        </ul>
      </GlassCard>

      <GlassCard>
        <SectionHeader
          title="Steps only you can do"
          description="None of these can be automated from this server — Meta and WhatsApp Manager own them."
        />
        <ol style={{ margin: 0, paddingLeft: "1.2rem", fontSize: "0.78rem", color: "#e2e8f0", lineHeight: 1.5 }}>
          {(setup?.manual_steps ?? []).map((step) => (
            <li key={step.key} style={{ marginBottom: "0.45rem" }}>
              <strong>{step.title}</strong>
              {step.actor === "both" ? " (paste the SID here afterwards)" : ""}
              <br />
              <span style={{ color: "#94a3b8" }}>{step.detail}</span>
            </li>
          ))}
        </ol>
      </GlassCard>

      <GlassCard>
        <SectionHeader
          title="Send the call button"
          description="Business-initiated calls need the customer's permission first."
        />
        <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap", alignItems: "flex-end" }}>
          <label style={{ ...labelStyle, flex: 1, minWidth: 220 }}>
            Customer&apos;s WhatsApp number
            <input
              type="tel"
              placeholder="+8801800000000"
              value={toNumber}
              onChange={(event) => setToNumber(event.target.value)}
              style={inputStyle}
            />
          </label>
          <button
            type="button"
            onClick={() => void handleSendButton()}
            disabled={busy || !ready || toNumber.trim().length < 8}
            style={buttonStyle(busy || !ready || toNumber.trim().length < 8 ? "#334155" : "#16a34a")}
          >
            Send &quot;Call now&quot;
          </button>
          <button
            type="button"
            onClick={() => void handleSendPermission()}
            disabled={busy || !setup?.sender || toNumber.trim().length < 8}
            style={buttonStyle(busy || !setup?.sender ? "#334155" : "#1d4ed8")}
          >
            Ask for call permission
          </button>
        </div>
        <p style={mutedStyle}>
          &quot;Call now&quot; is an approved content template with a <code>VOICE_CALL</code> action —
          WhatsApp has no free-form equivalent, so a missing template SID is an error, not a
          silently bodyless message.
        </p>
      </GlassCard>
    </main>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <tr>
      <td style={{ padding: "0.25rem 0.5rem 0.25rem 0", color: "#94a3b8", width: "38%" }}>{label}</td>
      <td style={{ padding: "0.25rem 0" }}>{value}</td>
    </tr>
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

const mutedStyle: React.CSSProperties = {
  marginTop: "0.7rem",
  fontSize: "0.74rem",
  color: "#94a3b8",
  lineHeight: 1.5,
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
