"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useState } from "react";

import { LoginCard } from "../beds/_components/LoginCard";
import { ApiError, api, formatDateTime, request, tokenStore } from "../beds/_lib/api";
import type { CurrentUser } from "../beds/_lib/types";
import { Integrations } from "./Integrations";

interface Account { id: number; email: string; full_name: string; role: string; role_label: string; is_active: boolean;
  must_change_password: boolean; locked: boolean; last_login_at: string | null }
interface Role { id: string; label: string }
const json = (method: string, body: unknown): RequestInit => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export default function AdminPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="Administration" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Admin onLogout={logout} />;
}

function Admin({ onLogout }: { onLogout: () => void }) {
  const [me, setMe] = useState<CurrentUser | null>(null);
  const [users, setUsers] = useState<Account[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);
  const [hospital, setHospital] = useState("");
  const [savedName, setSavedName] = useState("");
  const [form, setForm] = useState({ full_name: "", email: "", role: "nurse" });
  const [secret, setSecret] = useState<{ who: string; email: string; password: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [filter, setFilter] = useState("");

  const load = useCallback(() => {
    request<{ users: Account[]; roles: Role[] }>("/admin/users").then((r) => { setUsers(r.users); setRoles(r.roles); })
      .catch((e) => setError(e instanceof ApiError && e.status === 403 ? "Administration is for the hospital administrator." : "Could not load accounts."));
  }, []);
  useEffect(() => {
    api.me().then(setMe).catch(onLogout);
    load();
    request<{ name: string }>("/admin/hospital").then((h) => { setHospital(h.name); setSavedName(h.name); }).catch(() => undefined);
  }, [load, onLogout]);

  async function act<T>(fn: () => Promise<T>): Promise<T | undefined> {
    setError(null); setNote(null);
    try { return await fn(); } catch (e) { setError(e instanceof ApiError ? e.message : "Action failed"); return undefined; }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    const r = await act(() => request<{ user: Account; temporary_password: string }>("/admin/users", json("POST", form)));
    if (r) { setSecret({ who: r.user.full_name, email: r.user.email, password: r.temporary_password }); setForm({ full_name: "", email: "", role: form.role }); load(); }
  }

  async function reset(u: Account) {
    if (!window.confirm(`Reset the password for ${u.full_name}? They will get a new temporary password.`)) return;
    const r = await act(() => request<{ temporary_password: string }>(`/admin/users/${u.id}/reset-password`, { method: "POST" }));
    if (r) { setSecret({ who: u.full_name, email: u.email, password: r.temporary_password }); load(); }
  }

  async function toggle(u: Account) {
    if (u.is_active && !window.confirm(`Deactivate ${u.full_name}? They will not be able to sign in.`)) return;
    if (await act(() => request(`/admin/users/${u.id}/active`, json("POST", { active: !u.is_active })))) load();
  }

  async function rename(e: FormEvent) {
    e.preventDefault();
    const r = await act(() => request<{ name: string }>("/admin/hospital", json("PUT", { name: hospital })));
    if (r) { setSavedName(r.name); setNote("Hospital name saved."); }
  }

  const shown = users.filter((u) => !filter || `${u.full_name} ${u.email} ${u.role_label}`.toLowerCase().includes(filter.toLowerCase()));
  const input = "rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-teal focus:outline-none focus:ring-2 focus:ring-teal/30";

  return (
    <main className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" aria-label="Home">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src="/icons/icon-192.png" alt="" className="h-9 w-9 rounded-xl" />
            </Link>
            <div><h1 className="font-bold leading-tight">Administration</h1><p className="text-xs text-slate-500">{savedName}</p></div>
          </div>
          <div className="flex items-center gap-2 text-sm">
            {me && <span className="hidden text-slate-500 md:inline">{me.full_name}</span>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5">Sign out</button>
          </div>
        </div>
      </header>
      <div className="mx-auto max-w-6xl space-y-6 px-6 py-6">
        {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        {note && <p className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{note}</p>}
        {secret && (
          <section role="alert" className="rounded-2xl border border-amber-300 bg-amber-50 p-4 text-sm">
            <p className="font-semibold">Temporary password for {secret.who}</p>
            <p className="mt-1">Email <b>{secret.email}</b> · password <code className="rounded bg-white px-2 py-0.5 text-base">{secret.password}</code>
              <button type="button" onClick={() => navigator.clipboard?.writeText(secret.password)} className="ml-2 rounded border border-amber-300 bg-white px-2 py-0.5 text-xs">Copy</button></p>
            <p className="mt-1 text-amber-900">Give it to them in person. It is shown only now; they must choose their own password at first sign-in.</p>
            <button type="button" onClick={() => setSecret(null)} className="mt-2 text-xs underline">Done, hide it</button>
          </section>
        )}

        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <h2 className="font-semibold">Add staff</h2>
          <form onSubmit={add} className="mt-3 grid gap-3 md:grid-cols-[1fr,1fr,14rem,auto]">
            <input aria-label="Full name" placeholder="Full name, e.g. Sister Asha Mehta" required value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} className={input} />
            <input aria-label="Email" type="email" placeholder="Email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} className={input} />
            <select aria-label="Role" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} className={input}>
              {roles.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
            </select>
            <button type="submit" className="rounded-lg bg-teal px-4 py-2 text-sm font-semibold text-white">Create account</button>
          </form>
        </section>

        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">Staff accounts <span className="text-sm font-normal text-slate-500">({users.filter((u) => u.is_active).length} active)</span></h2>
            <input aria-label="Search accounts" placeholder="Search" value={filter} onChange={(e) => setFilter(e.target.value)} className={`${input} w-56`} />
          </div>
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-slate-500"><tr><th className="py-1 font-medium">Name</th><th className="font-medium">Role</th><th className="font-medium">Status</th><th className="font-medium">Last sign-in</th><th /></tr></thead>
              <tbody className="divide-y divide-slate-100">
                {shown.map((u) => (
                  <tr key={u.id} className={u.is_active ? "" : "text-slate-400"}>
                    <td className="py-2 pr-2"><p className="font-medium">{u.full_name}</p><p className="text-xs text-slate-500">{u.email}</p></td>
                    <td className="pr-2">{u.role_label}</td>
                    <td className="pr-2 text-xs">
                      {!u.is_active ? <span className="rounded bg-slate-100 px-1.5 py-0.5">Deactivated</span>
                        : u.locked ? <span className="rounded bg-red-50 px-1.5 py-0.5 text-red-800">Locked (wrong passwords)</span>
                        : u.must_change_password ? <span className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-800">Waiting for first sign-in</span>
                        : <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-800">Active</span>}
                    </td>
                    <td className="pr-2 text-xs">{u.last_login_at ? formatDateTime(u.last_login_at) : "—"}</td>
                    <td className="whitespace-nowrap text-right text-xs">
                      {u.is_active && <button type="button" onClick={() => reset(u)} className="rounded border border-slate-200 px-2 py-1">Reset password</button>}
                      {u.id !== me?.id && <button type="button" onClick={() => toggle(u)} className="ml-1 rounded border border-slate-200 px-2 py-1">{u.is_active ? "Deactivate" : "Reactivate"}</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <Integrations />

        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <h2 className="font-semibold">Hospital</h2>
          <form onSubmit={rename} className="mt-3 flex flex-wrap gap-2">
            <input aria-label="Hospital name" value={hospital} onChange={(e) => setHospital(e.target.value)} className={`${input} min-w-[20rem] flex-1`} />
            <button type="submit" disabled={hospital === savedName} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold disabled:opacity-40">Save name</button>
          </form>
          <p className="mt-2 text-xs text-slate-500">Patient data in this installation is simulated. Connecting a hospital information system is a separate project.</p>
        </section>
      </div>
    </main>
  );
}
