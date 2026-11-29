"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { MODULES, PATIENT_LINK } from "./_auth/modules";
import { HospitalToday, RoleDashboard, useDashboard } from "./_dashboard/Dashboards";
import { InstallButton } from "./_pwa/InstallButton";
import { LoginCard } from "./beds/_components/LoginCard";
import { api, request, tokenStore } from "./beds/_lib/api";
import type { CurrentUser } from "./beds/_lib/types";

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

export default function Home() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Workspace onLogout={logout} />;
}

function Workspace({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [hospital, setHospital] = useState<string>("");

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    request<{ name: string }[]>("/hospitals").then((h) => setHospital((h[0]?.name ?? "").split(" [")[0])).catch(() => undefined);
  }, [onLogout]);

  const { data, error } = useDashboard();
  const mine = user ? MODULES.filter((m) => m.roles.includes(user.role)) : [];
  const frontDesk = user && ["nurse", "bed_manager", "medical_superintendent", "admin"].includes(user.role);

  return (
    <main className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/icons/icon-192.png" alt="" className="h-10 w-10 rounded-xl" />
            <div><p className="text-lg font-bold tracking-tight">FlowPilot</p><p className="text-xs text-slate-500">{hospital || "Hospital operations"}</p></div>
          </div>
          <div className="flex items-center gap-2 text-sm">
            <InstallButton />
            {!user?.quick_signin && <Link href="/account" className="rounded-lg border border-slate-200 px-3 py-1.5">My account</Link>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5">{user?.quick_signin ? "Switch role" : "Sign out"}</button>
          </div>
        </div>
      </header>
      <div className="mx-auto max-w-7xl px-6 py-8">
        {user && (
          <section className="mb-6">
            <h1 className="text-2xl font-bold tracking-tight">{greeting()}, {user.full_name.split(" (")[0]}</h1>
            <p className="text-sm text-slate-500">{user.role_label ?? user.role} · {user.email}</p>
          </section>
        )}
        {error && <p role="alert" className="mb-4 rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        {data && (
          <div className="mb-8 space-y-8">
            <HospitalToday data={data} />
            <RoleDashboard data={data} />
          </div>
        )}
        <h2 className="mb-3 text-lg font-semibold">Your tools</h2>
        <nav aria-label="Your modules" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {mine.map((m) => (
            <Link key={m.href} href={m.href} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm transition hover:border-teal">
              <p className="text-lg font-semibold">{m.title}</p>
              <p className="mt-1 text-sm text-slate-600">{m.text}</p>
            </Link>
          ))}
          {frontDesk && (
            <Link href={PATIENT_LINK.href} className="rounded-2xl border border-dashed border-teal/50 bg-white p-5 shadow-sm transition hover:border-teal">
              <p className="text-lg font-semibold">{PATIENT_LINK.title}</p>
              <p className="mt-1 text-sm text-slate-600">{PATIENT_LINK.text}</p>
            </Link>
          )}
        </nav>
        <p className="mt-10 text-xs text-slate-400">
          AI suggests and drafts; authorised staff approve every change. This installation runs on simulated patient data
          (not connected to a hospital information system).
        </p>
      </div>
    </main>
  );
}
