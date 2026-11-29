"use client";

import { FormEvent, useState } from "react";

import { ApiError, api } from "../beds/_lib/api";

/** Change password. With `required`, it is the first sign-in with a temporary password. */
export function ChangePassword({ currentPassword = "", required = false, onDone }: {
  currentPassword?: string; required?: boolean; onDone: (token: string) => void;
}) {
  const [current, setCurrent] = useState(currentPassword);
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (next !== again) { setError("The two new passwords are different."); return; }
    setBusy(true);
    try { onDone(await api.changePassword(current, next)); }
    catch (err) { setError(err instanceof ApiError ? err.message : "Could not change the password."); }
    finally { setBusy(false); }
  }

  const input = "mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-teal focus:outline-none focus:ring-2 focus:ring-teal/30";
  return (
    <form onSubmit={submit} className="space-y-3">
      {required && (
        <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
          You signed in with a temporary password. Choose your own password to continue.
        </p>
      )}
      {!currentPassword && (
        <div><label className="block text-sm font-medium" htmlFor="cur-pw">Current password</label>
          <input id="cur-pw" type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} className={input} /></div>
      )}
      <div><label className="block text-sm font-medium" htmlFor="new-pw">New password</label>
        <input id="new-pw" type="password" autoComplete="new-password" required minLength={12} value={next} onChange={(e) => setNext(e.target.value)} className={input} />
        <p className="mt-1 text-[11px] text-slate-500">At least 12 characters. A short sentence works well, e.g. “ward-7 monsoon tea”.</p></div>
      <div><label className="block text-sm font-medium" htmlFor="new-pw2">New password again</label>
        <input id="new-pw2" type="password" autoComplete="new-password" required value={again} onChange={(e) => setAgain(e.target.value)} className={input} /></div>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      <button type="submit" disabled={busy} className="w-full rounded-lg bg-teal px-3 py-2 text-sm font-semibold text-white disabled:opacity-60">
        {busy ? "Saving…" : "Save new password"}
      </button>
    </form>
  );
}
