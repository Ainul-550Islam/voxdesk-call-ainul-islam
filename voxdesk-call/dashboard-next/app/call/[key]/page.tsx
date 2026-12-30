/**
 * F3: the shareable call page, `/call/<vdcl_...>`.
 *
 * A visitor opens a link somebody shared. There is no account, no session and
 * no cookie in play: the key in the URL *is* the credential, and everything this
 * page may know comes from two anonymous endpoints —
 *
 *   GET  /api/public/call-links/{key}          metadata (label, limits)
 *   POST /api/public/call-links/{key}/session  creates the web call, spends one
 *                                              call from today's allowance
 *
 * Three decisions worth stating, because the obvious alternative is wrong:
 *
 * 1. It never imports `@/lib/api`. That client attaches the operator's bearer
 *    token and redirects to `/login` on 401 — for a visitor there is no login to
 *    return to, so a shared link would dead-end on a login form they cannot use.
 *    These fetches are plain `fetch` with `credentials: "omit"`.
 * 2. The microphone is requested on the tap, not on mount. A permission prompt
 *    that appears from nowhere gets denied, and once denied it is denied for the
 *    origin. The page asks, then releases the stream and lets the SDK take its
 *    own — the SDK's capture is the one that keeps the call alive.
 * 3. The countdown is a client-side courtesy, not the limit. The server already
 *    capped `ttl_seconds`; this timer only stops the call politely before the
 *    server hangs up.
 */

"use client";

import { VoxDeskWebClient } from "@voxdesk/web-sdk";
import type { TranscriptEventPayload } from "@voxdesk/web-sdk";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

type Phase = "loading" | "ready" | "connecting" | "live" | "ended" | "error";

interface LinkMetadata {
  label: string;
  agent_id: string;
  max_call_seconds: number;
  daily_remaining: number;
  expires_at: string | null;
  status: string;
}

interface SessionResponse {
  call_id: string;
  access_token: string;
  url?: string;
  transport?: string;
  max_call_seconds?: number;
  daily_remaining?: number;
}

interface Line {
  id: number;
  role: "user" | "assistant";
  text: string;
}

/** The API answers `{detail: {code, message}}`; anything else is a surprise. */
function readError(status: number, body: unknown): string {
  const code =
    body && typeof body === "object" && "detail" in body
      ? (body as { detail?: { code?: string } }).detail?.code
      : undefined;
  switch (code) {
    case "CALL_LINK_NOT_FOUND":
      return "This call link does not exist. Check the address, or ask for a new link.";
    case "CALL_LINK_REVOKED":
      return "This call link has been turned off by the person who shared it.";
    case "CALL_LINK_EXPIRED":
      return "This call link has expired.";
    case "CALL_LINK_DAILY_CAP_REACHED":
      return "This link has reached its call limit for today. Please try again tomorrow.";
    case "RATE_LIMITED":
      return "Too many attempts from this connection. Please wait a minute and try again.";
    default:
      break;
  }
  if (status === 404) return "This call link does not exist.";
  if (status === 410) return "This call link is no longer available.";
  if (status === 429) return "Please wait a moment and try again.";
  if (status >= 500) return "The voice service is unavailable right now. Please try again shortly.";
  return "Something went wrong. Please try again.";
}

/** Speech errors deserve their own words — a blocked mic is not "an error". */
function readMicrophoneError(err: unknown): string {
  const name = err instanceof Error ? err.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") {
    return "Your browser blocked the microphone. Allow microphone access for this site, then tap again.";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "No microphone was found. Connect one, or open this link on a device that has one.";
  }
  if (name === "NotReadableError") {
    return "Your microphone is busy in another app. Close it and tap again.";
  }
  return "The microphone could not be opened. Please try again.";
}

function formatClock(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const minutes = Math.floor(safe / 60);
  const seconds = safe % 60;
  return `${minutes}:${seconds.toString().padStart(2, "0")}`;
}

export default function PublicCallPage() {
  const params = useParams<{ key: string }>();
  const publicKey = typeof params?.key === "string" ? params.key : "";

  const [phase, setPhase] = useState<Phase>("loading");
  const [meta, setMeta] = useState<LinkMetadata | null>(null);
  const [message, setMessage] = useState<string>("");
  const [lines, setLines] = useState<Line[]>([]);
  const [agentTalking, setAgentTalking] = useState(false);
  const [muted, setMuted] = useState(false);
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const [remainingToday, setRemainingToday] = useState<number | null>(null);

  const clientRef = useRef<VoxDeskWebClient | null>(null);
  const startingRef = useRef(false);
  const lineIdRef = useRef(0);
  const transcriptRef = useRef<HTMLDivElement | null>(null);

  // ---- metadata -----------------------------------------------------------
  useEffect(() => {
    if (!publicKey) {
      setPhase("error");
      setMessage("This call link is incomplete.");
      return;
    }
    const controller = new AbortController();
    let cancelled = false;

    (async () => {
      try {
        const resp = await fetch(`/api/public/call-links/${encodeURIComponent(publicKey)}`, {
          method: "GET",
          credentials: "omit",
          headers: { Accept: "application/json" },
          signal: controller.signal,
        });
        const body: unknown = await resp.json().catch(() => null);
        if (cancelled) return;
        if (!resp.ok) {
          setPhase("error");
          setMessage(readError(resp.status, body));
          return;
        }
        const data = body as LinkMetadata;
        setMeta(data);
        setRemainingToday(data.daily_remaining);
        if (data.status === "revoked" || data.status === "expired") {
          setPhase("error");
          setMessage(
            data.status === "revoked"
              ? "This call link has been turned off by the person who shared it."
              : "This call link has expired."
          );
          return;
        }
        if (data.daily_remaining <= 0) {
          setPhase("error");
          setMessage("This link has reached its call limit for today. Please try again tomorrow.");
          return;
        }
        setPhase("ready");
      } catch (err) {
        if (cancelled || (err instanceof Error && err.name === "AbortError")) return;
        setPhase("error");
        setMessage("Could not reach the voice service. Check your connection and reload.");
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [publicKey]);

  // ---- teardown -----------------------------------------------------------
  const endCall = useCallback(() => {
    const client = clientRef.current;
    if (client) {
      void client.stopCall().catch(() => undefined);
    }
    setAgentTalking(false);
    setSecondsLeft(null);
  }, []);

  useEffect(() => {
    return () => {
      const client = clientRef.current;
      if (client) void client.stopCall().catch(() => undefined);
      clientRef.current = null;
    };
  }, []);

  // ---- countdown ----------------------------------------------------------
  useEffect(() => {
    if (phase !== "live" || secondsLeft === null) return;
    if (secondsLeft <= 0) {
      endCall();
      setPhase("ended");
      setMessage("The call reached its time limit.");
      return;
    }
    const timer = window.setTimeout(() => setSecondsLeft((value) => (value === null ? null : value - 1)), 1000);
    return () => window.clearTimeout(timer);
  }, [phase, secondsLeft, endCall]);

  // ---- transcript scroll --------------------------------------------------
  useEffect(() => {
    const node = transcriptRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [lines]);

  // ---- start --------------------------------------------------------------
  const start = useCallback(async () => {
    if (startingRef.current || !publicKey) return;
    startingRef.current = true;
    setMessage("");
    setLines([]);
    lineIdRef.current = 0;
    setPhase("connecting");

    try {
      // Ask for the microphone inside the tap so the prompt is expected.
      if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
        setPhase("error");
        setMessage("This browser cannot use the microphone. Try a recent Chrome, Safari, Firefox or Edge.");
        return;
      }
      let probe: MediaStream;
      try {
        probe = await navigator.mediaDevices.getUserMedia({ audio: true });
      } catch (err) {
        setPhase("error");
        setMessage(readMicrophoneError(err));
        return;
      }
      // Release it at once: the SDK opens its own capture with the right
      // sample rate and constraints, and two open captures fight over the device.
      for (const track of probe.getTracks()) track.stop();

      const resp = await fetch(
        `/api/public/call-links/${encodeURIComponent(publicKey)}/session`,
        {
          method: "POST",
          credentials: "omit",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ transport: "websocket" }),
        }
      );
      const body: unknown = await resp.json().catch(() => null);
      if (!resp.ok || !body || typeof body !== "object") {
        setPhase("error");
        setMessage(readError(resp.status, body));
        return;
      }

      const session = body as SessionResponse;
      if (!session.access_token) {
        setPhase("error");
        setMessage("The voice service did not hand out a call token. Please try again.");
        return;
      }

      const client = new VoxDeskWebClient();
      clientRef.current = client;

      client.on("call_started", () => {
        setPhase("live");
        setSecondsLeft(session.max_call_seconds ?? meta?.max_call_seconds ?? null);
        if (typeof session.daily_remaining === "number") setRemainingToday(session.daily_remaining);
      });
      client.on("call_ended", () => {
        setAgentTalking(false);
        setSecondsLeft(null);
        setPhase((current) => (current === "error" ? current : "ended"));
      });
      client.on("agent_start_talking", () => setAgentTalking(true));
      client.on("agent_stop_talking", () => setAgentTalking(false));
      client.on("transcript", (payload: TranscriptEventPayload) => {
        const text = (payload.text ?? "").trim();
        if (!text) return;
        setLines((current) => {
          const id = lineIdRef.current++;
          // Interim results replace the last line of the same speaker instead of
          // piling up — otherwise a single sentence becomes a wall of partials.
          if (payload.final === false && current.length > 0) {
            const last = current[current.length - 1];
            if (last.role === payload.role) {
              return [...current.slice(0, -1), { ...last, text }];
            }
          }
          return [...current, { id, role: payload.role, text }];
        });
      });
      client.on("error", () => {
        setAgentTalking(false);
        setPhase((current) => (current === "live" || current === "connecting" ? "error" : current));
        setMessage((current) => current || "The voice connection dropped. Reload to try again.");
      });

      await client.startCall({ accessToken: session.access_token, url: session.url });
      setPhase((current) => (current === "connecting" ? "live" : current));
    } catch (err) {
      setPhase("error");
      setMessage(readMicrophoneError(err));
    } finally {
      startingRef.current = false;
    }
  }, [meta, publicKey]);

  const hangUp = useCallback(() => {
    endCall();
    setPhase("ended");
    setMessage("Call ended.");
  }, [endCall]);

  const toggleMute = useCallback(() => {
    const client = clientRef.current;
    if (!client) return;
    if (muted) {
      client.unmute();
    } else {
      client.mute();
    }
    setMuted((value) => !value);
  }, [muted]);

  const heading = useMemo(() => meta?.label || "Voice call", [meta]);
  const busy = phase === "connecting";
  const live = phase === "live";

  return (
    <main
      style={{
        minHeight: "100vh",
        margin: 0,
        padding: "32px 16px",
        display: "flex",
        justifyContent: "center",
        alignItems: "flex-start",
        background: "#0b1120",
        color: "#e2e8f0",
        fontFamily:
          "ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif",
      }}
    >
      <div style={{ width: "100%", maxWidth: 520 }}>
        <h1 style={{ fontSize: 24, lineHeight: 1.3, margin: "0 0 4px" }}>{heading}</h1>
        <p style={{ margin: "0 0 24px", color: "#94a3b8", fontSize: 14 }}>
          {meta
            ? `Up to ${formatClock(meta.max_call_seconds)} per call${
                remainingToday !== null ? ` · ${remainingToday} call${remainingToday === 1 ? "" : "s"} left today` : ""
              }`
            : "Loading this call link…"}
        </p>

        {phase === "error" || (phase === "ended" && message) ? (
          <div
            role="alert"
            style={{
              background: phase === "error" ? "#3f1d1d" : "#132a3f",
              border: `1px solid ${phase === "error" ? "#7f1d1d" : "#1e3a5f"}`,
              borderRadius: 12,
              padding: "14px 16px",
              fontSize: 15,
              marginBottom: 20,
            }}
          >
            {message}
          </div>
        ) : null}

        <div
          style={{
            background: "#111a2e",
            border: "1px solid #1e293b",
            borderRadius: 16,
            padding: 20,
            marginBottom: 20,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 16 }}>
            <span
              aria-hidden="true"
              style={{
                width: 12,
                height: 12,
                borderRadius: "50%",
                background: live ? (agentTalking ? "#22c55e" : "#eab308") : "#475569",
                boxShadow: live && agentTalking ? "0 0 0 4px rgba(34,197,94,0.25)" : "none",
              }}
            />
            <span style={{ fontSize: 14, color: "#cbd5f5" }}>
              {phase === "loading" && "Loading…"}
              {phase === "ready" && "Ready when you are"}
              {phase === "connecting" && "Connecting…"}
              {phase === "live" && (agentTalking ? "Assistant is speaking" : "Listening")}
              {phase === "ended" && "Call ended"}
              {phase === "error" && "Not available"}
            </span>
            {live && secondsLeft !== null ? (
              <span style={{ marginLeft: "auto", fontVariantNumeric: "tabular-nums", color: "#94a3b8", fontSize: 14 }}>
                {formatClock(secondsLeft)}
              </span>
            ) : null}
          </div>

          {phase === "ready" || phase === "error" ? (
            <button
              type="button"
              onClick={() => void start()}
              disabled={phase === "error" && !meta}
              style={{
                width: "100%",
                padding: "14px 18px",
                fontSize: 16,
                fontWeight: 600,
                color: "#04121f",
                background: "#38bdf8",
                border: "none",
                borderRadius: 12,
                cursor: phase === "error" && !meta ? "not-allowed" : "pointer",
                opacity: phase === "error" && !meta ? 0.5 : 1,
              }}
            >
              {phase === "error" ? "Try again" : "Start talking"}
            </button>
          ) : null}

          {busy ? (
            <p style={{ margin: 0, fontSize: 14, color: "#94a3b8" }}>
              Opening the microphone and the voice channel…
            </p>
          ) : null}

          {live ? (
            <div style={{ display: "flex", gap: 12 }}>
              <button
                type="button"
                onClick={toggleMute}
                aria-pressed={muted}
                style={{
                  flex: 1,
                  padding: "12px 16px",
                  fontSize: 15,
                  fontWeight: 600,
                  color: "#e2e8f0",
                  background: muted ? "#7c2d12" : "#1e293b",
                  border: "1px solid #334155",
                  borderRadius: 12,
                  cursor: "pointer",
                }}
              >
                {muted ? "Unmute" : "Mute"}
              </button>
              <button
                type="button"
                onClick={hangUp}
                style={{
                  flex: 1,
                  padding: "12px 16px",
                  fontSize: 15,
                  fontWeight: 600,
                  color: "#fee2e2",
                  background: "#b91c1c",
                  border: "1px solid #7f1d1d",
                  borderRadius: 12,
                  cursor: "pointer",
                }}
              >
                End call
              </button>
            </div>
          ) : null}
        </div>

        <div
          ref={transcriptRef}
          aria-live="polite"
          style={{
            background: "#0f172a",
            border: "1px solid #1e293b",
            borderRadius: 16,
            padding: lines.length ? 16 : 0,
            minHeight: lines.length ? 120 : 0,
            maxHeight: 320,
            overflowY: "auto",
          }}
        >
          {lines.map((line) => (
            <div
              key={line.id}
              style={{
                display: "flex",
                justifyContent: line.role === "user" ? "flex-end" : "flex-start",
                marginBottom: 8,
              }}
            >
              <span
                style={{
                  maxWidth: "85%",
                  padding: "10px 12px",
                  borderRadius: 12,
                  fontSize: 15,
                  lineHeight: 1.45,
                  background: line.role === "user" ? "#1d4ed8" : "#1e293b",
                  color: "#f1f5f9",
                }}
              >
                {line.text}
              </span>
            </div>
          ))}
        </div>

        <p style={{ marginTop: 24, fontSize: 12, color: "#64748b", lineHeight: 1.6 }}>
          Your browser will ask for microphone access. Audio is used only for this call.
          {meta?.expires_at ? ` This link expires on ${new Date(meta.expires_at).toLocaleDateString()}.` : ""}
        </p>
      </div>
    </main>
  );
}
