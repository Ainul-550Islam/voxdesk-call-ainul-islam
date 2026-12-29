"use client";

// File: dashboard-next/app/c/[slug]/page.tsx — the public call page (P11)
//
// This is the only page in the product that a stranger opens with no login, from
// a link someone sent them on WhatsApp. Four decisions follow from that:
//
// 1. **Nothing here needs a credential.** `POST /api/public/call-links/{slug}/calls`
//    takes the slug and nothing else; the link's own public key stays on the
//    server. A page that shipped the key would hand it to every visitor.
// 2. **The microphone is asked for honestly.** If it is refused — which is what
//    an in-app browser (WhatsApp, Facebook, Instagram, Viber, imo, Line) does —
//    we do *not* show a broken Call button. We show "Open in Chrome/Safari" with
//    a copy button, because that is the only action that actually works there.
// 3. **The limits are the server's.** This page shows the recording notice and
//    the remaining minutes; it does not decide the call length.
// 4. **Bangla first when the link says so.** Copy is chosen from `language`, and
//    a caller can flip it with one tap.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useParams } from "next/navigation";
import { VoxDeskWebClient } from "@voxdesk/web-sdk/src";

const API_BASE = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/+$/, "");

interface CallLinkConfig {
  slug: string;
  enabled: boolean;
  label: string;
  business_name: string;
  agent_name: string;
  language: "auto" | "bn" | "en";
  max_call_seconds: number;
  recording_notice: boolean;
  notice_text: string;
  minutes_remaining: number;
  exhausted: boolean;
  origin_ok: boolean;
}

interface CallBootstrap {
  call_id: string;
  access_token: string;
  url: string;
  transport: "ws-protobuf" | "small-webrtc";
  sample_rate?: number;
  call_link?: { max_call_seconds: number; minutes_remaining_today: number };
}

type Phase =
  | "loading"
  | "ready"
  | "mic_denied"
  | "connecting"
  | "connected"
  | "ended"
  | "unavailable"
  | "not_found"
  | "exhausted"
  | "rate_limited"
  | "error";

const COPY = {
  en: {
    call: "Call now",
    calling: "Connecting…",
    hangup: "Hang up",
    ended: "The call has ended.",
    again: "Call again",
    micNeeded: "Your browser needs microphone permission to make this call.",
    micDenied:
      "The microphone is blocked. Chat apps such as WhatsApp, Facebook or Viber cannot make calls — open this link in Chrome or Safari.",
    openIn: "Open in Chrome or Safari",
    copyLink: "Copy link",
    copied: "Link copied",
    recording: "Recording notice",
    minutes: "minutes left today",
    exhausted: "This link has used up today's calling minutes.",
    notFound: "This call link does not exist, or the business removed it.",
    unavailable: "This link is switched off right now.",
    rateLimited: "Too many attempts. Please wait a minute and try again.",
    retry: "Try again",
    poweredBy: "Powered by VoxDesk",
    error: "Something went wrong. Please try again.",
  },
  bn: {
    call: "এখনই কল করুন",
    calling: "সংযোগ হচ্ছে…",
    hangup: "কল শেষ করুন",
    ended: "কলটি শেষ হয়েছে।",
    again: "আবার কল করুন",
    micNeeded: "কল করতে ব্রাউজারের মাইক্রোফোন অনুমতি দরকার।",
    micDenied:
      "মাইক্রোফোন বন্ধ আছে। WhatsApp, Facebook বা Viber-এর ভেতরের ব্রাউজার থেকে কল করা যায় না — লিংকটি Chrome বা Safari-তে খুলুন।",
    openIn: "Chrome বা Safari-তে খুলুন",
    copyLink: "লিংক কপি করুন",
    copied: "লিংক কপি হয়েছে",
    recording: "রেকর্ডিং নোটিশ",
    minutes: "মিনিট বাকি আছে আজ",
    exhausted: "এই লিংকের আজকের কলিং মিনিট শেষ হয়ে গেছে।",
    notFound: "এই কল লিংকটি নেই, অথবা ব্যবসা এটি সরিয়ে ফেলেছে।",
    unavailable: "এই লিংকটি এখন বন্ধ আছে।",
    rateLimited: "অনেকবার চেষ্টা হয়েছে। এক মিনিট পর আবার চেষ্টা করুন।",
    retry: "আবার চেষ্টা করুন",
    poweredBy: "VoxDesk দ্বারা পরিচালিত",
    error: "কিছু একটা সমস্যা হয়েছে। আবার চেষ্টা করুন।",
  },
} as const;

const IN_APP_BROWSER = /FBAN|FBAV|Instagram|Line\/|Viber|MicroMessenger|musical_ly|TikTok|imo\b/i;

export default function PublicCallPage() {
  const params = useParams<{ slug: string }>();
  const slug = typeof params?.slug === "string" ? params.slug : "";
  const clientRef = useRef<VoxDeskWebClient | null>(null);

  const [config, setConfig] = useState<CallLinkConfig | null>(null);
  const [phase, setPhase] = useState<Phase>("loading");
  const [lang, setLang] = useState<"bn" | "en">("en");
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const [noticeOpen, setNoticeOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const [detail, setDetail] = useState<string>("");
  const [inAppBrowser, setInAppBrowser] = useState(false);

  const copy = COPY[lang];

  // ---- load the link -------------------------------------------------------
  useEffect(() => {
    if (!slug) return;
    let cancelled = false;
    (async () => {
      try {
        const resp = await fetch(
          `${API_BASE}/api/public/call-links/${encodeURIComponent(slug)}`,
          { headers: { Accept: "application/json" }, credentials: "omit" },
        );
        if (resp.status === 404) {
          if (!cancelled) setPhase("not_found");
          return;
        }
        const body = (await resp.json()) as CallLinkConfig & {
          detail?: { code?: string; message?: string };
        };
        if (!resp.ok) {
          if (!cancelled) {
            setDetail(body?.detail?.message ?? "");
            setPhase("unavailable");
          }
          return;
        }
        if (cancelled) return;
        setConfig(body);
        setLang(
          body.language === "bn"
            ? "bn"
            : body.language === "en"
              ? "en"
              : navigator.language.toLowerCase().startsWith("bn")
                ? "bn"
                : "en",
        );
        setPhase(body.exhausted ? "exhausted" : body.enabled ? "ready" : "unavailable");
      } catch {
        if (!cancelled) setPhase("error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [slug]);

  useEffect(() => {
    if (typeof navigator !== "undefined" && IN_APP_BROWSER.test(navigator.userAgent)) {
      setInAppBrowser(true);
    }
  }, []);

  // ---- the SDK ------------------------------------------------------------
  useEffect(() => {
    const client = new VoxDeskWebClient();
    clientRef.current = client;
    client.on("call_started", () => setPhase("connected"));
    client.on("call_ended", () => {
      setPhase("ended");
      setSecondsLeft(null);
    });
    client.on("error", (err) => {
      setDetail(err?.message ?? "");
      setPhase("error");
    });
    return () => {
      void client.stopCall();
    };
  }, []);

  // ---- the visible countdown (the server still enforces the limit) --------
  useEffect(() => {
    if (phase !== "connected" || secondsLeft === null) return;
    if (secondsLeft <= 0) {
      void clientRef.current?.stopCall();
      setPhase("ended");
      return;
    }
    const timer = window.setTimeout(() => setSecondsLeft((s) => (s === null ? null : s - 1)), 1000);
    return () => window.clearTimeout(timer);
  }, [phase, secondsLeft]);

  const copyLink = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }, []);

  const startCall = useCallback(async () => {
    if (!config) return;
    setDetail("");

    // Ask for the microphone *before* spending a call token: a token that is
    // minted and never used still counts against the link's rate limit.
    try {
      if (!navigator?.mediaDevices?.getUserMedia) throw new Error("no_media_devices");
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      for (const track of stream.getTracks()) track.stop();
    } catch {
      setPhase("mic_denied");
      return;
    }

    setPhase("connecting");
    try {
      const resp = await fetch(
        `${API_BASE}/api/public/call-links/${encodeURIComponent(slug)}/calls`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          credentials: "omit",
          body: JSON.stringify({ language: lang }),
        },
      );
      const body = (await resp.json().catch(() => ({}))) as Partial<CallBootstrap> & {
        detail?: { code?: string; message?: string };
      };
      if (!resp.ok) {
        const code = body?.detail?.code ?? "";
        setDetail(body?.detail?.message ?? "");
        if (resp.status === 410) setPhase("unavailable");
        else if (resp.status === 429) setPhase(code === "CALL_LINK_DAILY_CAP_REACHED" ? "exhausted" : "rate_limited");
        else if (resp.status === 404) setPhase("not_found");
        else setPhase("error");
        return;
      }

      setSecondsLeft(body.call_link?.max_call_seconds ?? config.max_call_seconds);
      await clientRef.current?.startCall({
        accessToken: String(body.access_token),
        url: String(body.url),
        transport: body.transport === "small-webrtc" ? "small-webrtc" : "ws-protobuf",
        sampleRate: body.sample_rate ?? 16000,
      });
      setPhase("connected");
    } catch (err) {
      setDetail(err instanceof Error ? err.message : String(err));
      setPhase("error");
    }
  }, [config, lang, slug]);

  const hangUp = useCallback(async () => {
    await clientRef.current?.stopCall();
    setPhase("ended");
  }, []);

  const minutesLabel = useMemo(() => {
    if (!config) return "";
    return `${Math.max(0, Math.round(config.minutes_remaining))} ${copy.minutes}`;
  }, [config, copy.minutes]);

  const body = (() => {
    switch (phase) {
      case "loading":
        return <p style={styles.muted}>…</p>;
      case "not_found":
        return <p style={styles.message}>{copy.notFound}</p>;
      case "unavailable":
        return (
          <p style={styles.message}>
            {copy.unavailable}
            {detail ? ` (${detail})` : ""}
          </p>
        );
      case "exhausted":
        return <p style={styles.message}>{copy.exhausted}</p>;
      case "rate_limited":
        return <p style={styles.message}>{copy.rateLimited}</p>;
      case "mic_denied":
        return (
          <div>
            <p style={styles.message}>{copy.micDenied}</p>
            <button type="button" style={styles.primary} onClick={copyLink}>
              {copied ? copy.copied : copy.copyLink}
            </button>
          </div>
        );
      case "ended":
        return (
          <div>
            <p style={styles.message}>{copy.ended}</p>
            <button type="button" style={styles.primary} onClick={startCall}>
              {copy.again}
            </button>
          </div>
        );
      case "error":
        return (
          <div>
            <p style={styles.message}>
              {copy.error}
              {detail ? ` (${detail})` : ""}
            </p>
            <button type="button" style={styles.primary} onClick={startCall}>
              {copy.retry}
            </button>
          </div>
        );
      case "connecting":
        return (
          <button type="button" style={styles.busy} disabled>
            {copy.calling}
          </button>
        );
      case "connected":
        return (
          <div>
            {secondsLeft !== null ? (
              <p style={styles.muted}>
                {Math.floor(secondsLeft / 60)}:{String(secondsLeft % 60).padStart(2, "0")}
              </p>
            ) : null}
            <button type="button" style={styles.danger} onClick={hangUp}>
              {copy.hangup}
            </button>
          </div>
        );
      case "ready":
      default:
        return (
          <button type="button" style={styles.primary} onClick={startCall}>
            {copy.call}
          </button>
        );
    }
  })();

  return (
    <main style={styles.page}>
      <div style={styles.card}>
        <div style={styles.header}>
          <h1 style={styles.business}>{config?.business_name || config?.label || "VoxDesk"}</h1>
          {config?.agent_name ? <p style={styles.muted}>{config.agent_name}</p> : null}
          <button
            type="button"
            style={styles.langToggle}
            onClick={() => setLang((current) => (current === "bn" ? "en" : "bn"))}
            aria-label="Change language"
          >
            {lang === "bn" ? "EN" : "বাংলা"}
          </button>
        </div>

        {inAppBrowser ? (
          <div style={styles.warning}>
            <strong>{copy.micNeeded}</strong>
            <p style={{ margin: "6px 0" }}>{copy.micDenied}</p>
            <button type="button" style={styles.secondary} onClick={copyLink}>
              {copied ? copy.copied : copy.copyLink}
            </button>
          </div>
        ) : null}

        <div style={styles.body}>{body}</div>

        {config?.recording_notice ? (
          <div style={styles.notice}>
            <button
              type="button"
              style={styles.linkButton}
              onClick={() => setNoticeOpen((open) => !open)}
            >
              {copy.recording} ⓘ
            </button>
            {noticeOpen || phase === "ready" ? (
              <p style={styles.noticeText}>{config.notice_text}</p>
            ) : null}
          </div>
        ) : null}

        {config ? <p style={styles.muted}>{minutesLabel}</p> : null}
        <footer style={styles.footer}>{copy.poweredBy}</footer>
      </div>
    </main>
  );
}

// Inline styles, deliberately: this page is opened from a chat app's browser on a
// phone that may not have loaded the dashboard's stylesheet, and it must look
// finished on first paint rather than after a CSS round trip.
const styles: Record<string, React.CSSProperties> = {
  page: {
    minHeight: "100vh",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    padding: "24px",
    background: "#0b1120",
    color: "#e5e7eb",
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Noto Sans Bengali', sans-serif",
  },
  card: {
    width: "100%",
    maxWidth: "420px",
    background: "#111827",
    borderRadius: "16px",
    padding: "24px",
    boxShadow: "0 20px 60px rgba(0,0,0,0.45)",
    border: "1px solid #1f2937",
  },
  header: { position: "relative", marginBottom: "18px" },
  business: { margin: 0, fontSize: "22px", lineHeight: 1.3 },
  langToggle: {
    position: "absolute",
    top: 0,
    right: 0,
    background: "transparent",
    color: "#93c5fd",
    border: "1px solid #1f2937",
    borderRadius: "999px",
    padding: "4px 10px",
    fontSize: "12px",
    cursor: "pointer",
  },
  body: { margin: "18px 0" },
  message: { lineHeight: 1.6, margin: "0 0 12px" },
  muted: { color: "#9ca3af", fontSize: "14px", margin: "4px 0" },
  primary: {
    width: "100%",
    padding: "14px 18px",
    fontSize: "17px",
    fontWeight: 600,
    borderRadius: "12px",
    border: "none",
    background: "#22c55e",
    color: "#06210f",
    cursor: "pointer",
  },
  busy: {
    width: "100%",
    padding: "14px 18px",
    fontSize: "17px",
    borderRadius: "12px",
    border: "none",
    background: "#1f2937",
    color: "#9ca3af",
  },
  danger: {
    width: "100%",
    padding: "14px 18px",
    fontSize: "17px",
    fontWeight: 600,
    borderRadius: "12px",
    border: "1px solid #7f1d1d",
    background: "#111827",
    color: "#fca5a5",
    cursor: "pointer",
  },
  secondary: {
    padding: "10px 14px",
    borderRadius: "10px",
    border: "1px solid #1f2937",
    background: "#0f172a",
    color: "#e5e7eb",
    cursor: "pointer",
  },
  warning: {
    border: "1px solid #78350f",
    background: "#1c1305",
    color: "#fcd34d",
    borderRadius: "12px",
    padding: "12px 14px",
    fontSize: "14px",
    marginBottom: "14px",
  },
  notice: { borderTop: "1px solid #1f2937", paddingTop: "12px", marginTop: "12px" },
  linkButton: {
    background: "transparent",
    border: "none",
    color: "#93c5fd",
    padding: 0,
    fontSize: "13px",
    cursor: "pointer",
  },
  noticeText: { color: "#9ca3af", fontSize: "13px", lineHeight: 1.5, margin: "6px 0 0" },
  footer: { marginTop: "18px", color: "#4b5563", fontSize: "11px", textAlign: "center" },
};
