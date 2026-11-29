"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ChangePassword } from "../_auth/ChangePassword";
import { LoginCard } from "../beds/_components/LoginCard";
import { api, tokenStore } from "../beds/_lib/api";
import type { CurrentUser } from "../beds/_lib/types";

export default function AccountPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="My account" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Account onLogout={logout} />;
}

function Account({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [done, setDone] = useState(false);
  useEffect(() => { api.me().then(setUser).catch(onLogout); }, [onLogout]);
  const forced = !!user?.must_change_password;

  return (
    <main className="flex min-h-screen items-start justify-center bg-slate-50 p-6">
      <div className="mt-10 w-full max-w-md space-y-4">
        <div className="flex items-center justify-between">
          <Link href="/" className="text-sm text-teal underline">← Home</Link>
          <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm">Sign out</button>
        </div>
        {user && (
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
            <h1 className="text-lg font-bold">{user.full_name}</h1>
            <p className="text-sm text-slate-500">{user.role_label ?? user.role} · {user.email}</p>
          </section>
        )}
        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
          <h2 className="mb-3 font-semibold">Change password</h2>
          {done ? (
            <p className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">Password changed. <Link href="/" className="underline">Continue</Link></p>
          ) : (
            <ChangePassword required={forced} onDone={(t) => { tokenStore.set(t); setDone(true); api.me().then(setUser).catch(() => undefined); }} />
          )}
        </section>
      </div>
    </main>
  );
}
