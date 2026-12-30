"use client";

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { getToken } from "@/lib/auth";
import type { DigestChannel, DigestPreference } from "@/lib/types";

const CHANNEL_LABELS: Record<DigestChannel, string> = {
  sms: "SMS",
  whatsapp: "WhatsApp",
  email: "Email",
};

export default function DigestPage() {
  const [prefs, setPrefs] = useState<DigestPreference[] | null>(null);
  const [channel, setChannel] = useState<DigestChannel>("sms");
  const [destination, setDestination] = useState("");
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setPrefs(await api.digestPreferences());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load your digest settings");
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
      const added = await api.addDigestPreference(channel, destination.trim());
      setDestination("");
      setPendingId(added.verified ? null : added.id);
      setNotice(
        added.code_sent
          ? "A 6-digit code was sent. Enter it below to verify this destination."
          : "The code could not be sent. Check the destination and try again.",
      );
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not add the destination");
    } finally {
      setBusy(false);
    }
  }

  async function verify(event: React.FormEvent) {
    event.preventDefault();
    if (!pendingId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.verifyDigestPreference(pendingId, code.trim());
      setCode("");
      setPendingId(null);
      setNotice("Verified. Summaries will go to this destination after each call.");
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The code did not match");
    } finally {
      setBusy(false);
    }
  }

  async function toggle(pref: DigestPreference) {
    setError(null);
    try {
      await api.setDigestEnabled(pref.id, !pref.enabled);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not change this setting");
    }
  }

  async function remove(pref: DigestPreference) {
    setError(null);
    try {
      await api.deleteDigestPreference(pref.id);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not remove this destination");
    }
  }

  if (error && !prefs) return <div className="error-banner">{error}</div>;
  if (!prefs) return <div className="loading">Loading…</div>;

  return (
    <>
      <header className="page-head">
        <h1>Call summaries</h1>
        <p>
          After each call, a short summary is sent to every verified destination below. A verified
          SMS or WhatsApp number can also text questions such as &quot;who called today?&quot;. Only
          numbers you verify here can ask.
        </p>
      </header>

      {error && <div className="error-banner">{error}</div>}
      {notice && <div className="notice-banner">{notice}</div>}

      <section className="card">
        <h2>Add a destination</h2>
        <form onSubmit={add} className="inline-form">
          <select aria-label="Channel" value={channel} onChange={(e) => setChannel(e.target.value as DigestChannel)}>
            {(Object.keys(CHANNEL_LABELS) as DigestChannel[]).map((c) => (
              <option key={c} value={c}>{CHANNEL_LABELS[c]}</option>
            ))}
          </select>
          <input
            aria-label="Destination"
            placeholder={channel === "email" ? "you@example.com" : "+8801XXXXXXXXX"}
            value={destination}
            maxLength={320}
            onChange={(e) => setDestination(e.target.value)}
          />
          <button type="submit" disabled={busy || destination.trim().length < 3}>Send code</button>
        </form>
      </section>

      {pendingId && (
        <section className="card">
          <h2>Enter the code</h2>
          <form onSubmit={verify} className="inline-form">
            <input
              aria-label="Verification code"
              inputMode="numeric"
              placeholder="6-digit code"
              value={code}
              maxLength={6}
              onChange={(e) => setCode(e.target.value)}
            />
            <button type="submit" disabled={busy || !/^\d{6}$/.test(code.trim())}>Verify</button>
          </form>
        </section>
      )}

      <section className="card">
        <h2>Destinations</h2>
        {prefs.length === 0 ? (
          <p>No destinations yet.</p>
        ) : (
          <table>
            <thead>
              <tr><th>Channel</th><th>Destination</th><th>Status</th><th /></tr>
            </thead>
            <tbody>
              {prefs.map((p) => (
                <tr key={p.id}>
                  <td>{CHANNEL_LABELS[p.channel]}</td>
                  <td>{p.destination}</td>
                  <td>
                    {!p.verified ? "Not verified" : p.enabled ? "On" : "Off"}
                  </td>
                  <td>
                    {p.verified && (
                      <button type="button" onClick={() => toggle(p)}>
                        {p.enabled ? "Turn off" : "Turn on"}
                      </button>
                    )}{" "}
                    <button type="button" onClick={() => remove(p)}>Remove</button>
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
