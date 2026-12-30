"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api";
import type { CallerBlockCheckResponse, CallerBlockRow } from "@/lib/api";

/**
 * F9 — the caller blocklist for this tenant.
 *
 * Three things this panel is careful about, because each one is easy to get
 * wrong in a UI that looks finished:
 *
 * 1. **`expired` is not `blocked`.** A lapsed block is no longer enforced — the
 *    server compares the expiry at read time — so the badge says "expired" and the
 *    row is rendered muted. Showing it as active would make an operator believe a
 *    caller is still refused when they are not.
 * 2. **A duplicate is a 409, not a silent success.** The server answers
 *    `CALLER_BLOCK_EXISTS`; the form shows that sentence instead of pretending the
 *    block was created.
 * 3. **The check box asks the server.** "Would this number be refused right now?"
 *    goes through the same function the call path uses, so this panel cannot
 *    disagree with what the phone system does.
 *
 * Nothing here is optimistic: every row you see came back from the API after the
 * write, and the list is re-read rather than patched by hand.
 */
export default function CallerBlocksPanel() {
  const [rows, setRows] = useState<CallerBlockRow[]>([]);
  const [includeReleased, setIncludeReleased] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const [phone, setPhone] = useState("");
  const [reason, setReason] = useState("");
  const [expiresInDays, setExpiresInDays] = useState("");

  const [checkPhone, setCheckPhone] = useState("");
  const [checkResult, setCheckResult] = useState<CallerBlockCheckResponse | null>(null);
  const [checking, setChecking] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.callerBlocks(includeReleased);
      setRows(Array.isArray(data.items) ? data.items : []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load blocked callers");
    } finally {
      setLoading(false);
    }
  }, [includeReleased]);

  useEffect(() => {
    void load();
  }, [load]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const days = Number(expiresInDays);
      const expiresAt =
        expiresInDays.trim() && Number.isFinite(days) && days > 0
          ? new Date(Date.now() + days * 86_400_000).toISOString()
          : null;
      const created = await api.createCallerBlock({
        phone: phone.trim(),
        reason: reason.trim(),
        expires_at: expiresAt,
      });
      setPhone("");
      setReason("");
      setExpiresInDays("");
      setNotice(
        created.created === false
          ? `${created.phone_e164} was blocked again (a released entry was reactivated).`
          : `${created.phone_e164} is now blocked.`,
      );
      await load();
    } catch (err) {
      if (err instanceof ApiError && err.code === "CALLER_BLOCK_EXISTS") {
        setError(err.message || "That number is already blocked.");
      } else {
        setError(err instanceof Error ? err.message : "Failed to block that number");
      }
    } finally {
      setSaving(false);
    }
  };

  const release = async (row: CallerBlockRow) => {
    setBusyId(row.id);
    setError(null);
    setNotice(null);
    try {
      await api.releaseCallerBlock(row.id);
      setNotice(`${row.phone_e164} can reach this business again.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to release that caller");
    } finally {
      setBusyId(null);
    }
  };

  const check = async (event: React.FormEvent) => {
    event.preventDefault();
    setChecking(true);
    setError(null);
    setCheckResult(null);
    try {
      setCheckResult(await api.checkCallerBlock(checkPhone.trim()));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to check that number");
    } finally {
      setChecking(false);
    }
  };

  return (
    <section className="bg-white border border-slate-200 rounded-lg shadow-sm">
      <div className="px-4 py-3 border-b border-slate-200 flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold tracking-tight text-slate-900">
            Blocked callers
          </h2>
          <p className="text-sm text-slate-600">
            A blocked caller is refused before any call is created, so it costs
            nothing and reaches no agent.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void load()}
          className="px-3 py-1.5 text-sm font-medium rounded-md border border-slate-300 bg-white hover:bg-slate-50"
        >
          Refresh
        </button>
      </div>

      <div className="p-4 space-y-4">
        {error && (
          <div className="rounded-md bg-red-50 border border-red-200 p-3 text-sm text-red-700">
            {error}
          </div>
        )}
        {notice && (
          <div className="rounded-md bg-emerald-50 border border-emerald-200 p-3 text-sm text-emerald-700">
            {notice}
          </div>
        )}

        <form onSubmit={submit} className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)_7rem_auto]">
          <input
            aria-label="Phone number to block"
            placeholder="+15550101234"
            value={phone}
            onChange={(e) => setPhone(e.target.value)}
            required
            pattern="^\+[1-9][0-9]{7,14}$"
            title="E.164 only, for example +15550101234. The server refuses to guess a country code."
            className="rounded border border-slate-300 px-2 py-1.5 text-sm font-mono"
          />
          <input
            aria-label="Reason for blocking this caller"
            placeholder="Reason (optional)"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            maxLength={255}
            className="rounded border border-slate-300 px-2 py-1.5 text-sm"
          />
          <input
            aria-label="Number of days until the block lapses"
            placeholder="Days (optional)"
            value={expiresInDays}
            onChange={(e) => setExpiresInDays(e.target.value)}
            inputMode="numeric"
            className="rounded border border-slate-300 px-2 py-1.5 text-sm"
          />
          <button
            type="submit"
            disabled={saving || phone.trim() === ""}
            className="px-3 py-1.5 rounded bg-slate-900 text-white text-sm font-medium hover:bg-slate-800 disabled:opacity-50"
          >
            {saving ? "Blocking..." : "Block caller"}
          </button>
        </form>

        <div className="overflow-hidden border border-slate-200 rounded-md">
          <table className="min-w-full divide-y divide-slate-200 text-sm">
            <thead className="bg-slate-50">
              <tr>
                <th className="px-4 py-2 text-left font-medium text-slate-700">Number</th>
                <th className="px-4 py-2 text-left font-medium text-slate-700">Reason</th>
                <th className="px-4 py-2 text-left font-medium text-slate-700">State</th>
                <th className="px-4 py-2 text-left font-medium text-slate-700">Expires</th>
                <th className="px-4 py-2 text-right font-medium text-slate-700">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200">
              {loading ? (
                <tr>
                  <td colSpan={5} className="px-4 py-6 text-center text-slate-500">
                    Loading blocked callers...
                  </td>
                </tr>
              ) : rows.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-6 text-center text-slate-500">
                    Nobody is blocked. Calls from every number reach this business.
                  </td>
                </tr>
              ) : (
                rows.map((row) => (
                  <tr key={row.id} className={row.effective ? "" : "text-slate-400"}>
                    <td className="px-4 py-2 font-mono text-slate-900">{row.phone_e164}</td>
                    <td className="px-4 py-2">{row.reason || <span className="text-slate-400">—</span>}</td>
                    <td className="px-4 py-2">
                      <StateBadge state={row.state} />
                    </td>
                    <td className="px-4 py-2 text-xs">
                      {row.expires_at ? new Date(row.expires_at).toLocaleString() : "never"}
                    </td>
                    <td className="px-4 py-2 text-right">
                      {row.state === "released" ? (
                        <span className="text-xs text-slate-400">released</span>
                      ) : (
                        <button
                          type="button"
                          disabled={busyId === row.id}
                          onClick={() => void release(row)}
                          className="px-3 py-1 rounded border border-slate-300 text-xs font-medium hover:bg-slate-50 disabled:opacity-50"
                        >
                          {busyId === row.id ? "Releasing..." : "Release"}
                        </button>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        <label className="flex items-center gap-2 text-xs text-slate-600">
          <input
            type="checkbox"
            checked={includeReleased}
            onChange={(e) => setIncludeReleased(e.target.checked)}
          />
          Show released entries (kept as history, no longer enforced)
        </label>

        <form onSubmit={check} className="flex flex-wrap items-center gap-2">
          <input
            aria-label="Phone number to look up"
            placeholder="+15550101234"
            value={checkPhone}
            onChange={(e) => setCheckPhone(e.target.value)}
            className="rounded border border-slate-300 px-2 py-1.5 text-sm font-mono"
          />
          <button
            type="submit"
            disabled={checking || checkPhone.trim() === ""}
            className="px-3 py-1.5 rounded border border-slate-300 text-sm font-medium hover:bg-slate-50 disabled:opacity-50"
          >
            {checking ? "Checking..." : "Would this caller be refused?"}
          </button>
          {checkResult && (
            <span className="text-sm text-slate-700">
              {checkResult.blocked
                ? `Blocked${checkResult.reason ? `: ${checkResult.reason}` : ""}.`
                : checkResult.expired
                  ? "Not blocked — an earlier block lapsed."
                  : "Not blocked."}
            </span>
          )}
        </form>
      </div>
    </section>
  );
}

function StateBadge({ state }: { state: CallerBlockRow["state"] }) {
  const styles: Record<CallerBlockRow["state"], string> = {
    active: "bg-red-50 text-red-700 border-red-200",
    expired: "bg-amber-50 text-amber-700 border-amber-200",
    released: "bg-slate-50 text-slate-600 border-slate-200",
  };
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium ${styles[state]}`}
    >
      {state}
    </span>
  );
}
