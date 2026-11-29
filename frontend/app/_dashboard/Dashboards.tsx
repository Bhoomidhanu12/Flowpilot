"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { formatClock, formatDateTime, request } from "../beds/_lib/api";

export interface Kpi { label: string; value: string | number; unit: string; note: string; link: string; status: "ok" | "warn" | "alert" }
interface Todo { text: string; count: number; link: string; severity: "high" | "medium" | "info" }
interface ListBlock { title: string; rows: { text: string; note: string; link: string }[] }
export interface DashboardData {
  common: { hospital: string; as_of: string | null; kpis: Kpi[]; alerts: { severity: string; text: string; link: string }[];
    notifications: { title: string; body: string; at: string }[]; empty?: string };
  role: { role: string; title: string; kpis: Kpi[]; todo: Todo[]; lists: ListBlock[] };
}

const STATUS = {
  ok: "border-slate-200",
  warn: "border-amber-300",
  alert: "border-red-300",
};
const VALUE = { ok: "", warn: "text-amber-700", alert: "text-red-700" };
const SEVERITY = { high: "bg-red-500", medium: "bg-amber-400", info: "bg-sky-400" };

function KpiCard({ k }: { k: Kpi }) {
  return (
    <Link href={k.link} className={`block rounded-2xl border bg-white p-4 shadow-sm transition hover:border-teal ${STATUS[k.status]}`}>
      <p className="text-xs font-medium text-slate-500">{k.label}</p>
      <p className={`mt-1 text-2xl font-bold tabular-nums ${VALUE[k.status]}`}>{k.value}<span className="text-base font-semibold">{k.unit}</span></p>
      {k.note && <p className="text-xs text-slate-500">{k.note}</p>}
    </Link>
  );
}

export function useDashboard() {
  const [data, setData] = useState<DashboardData | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const load = () => request<DashboardData>("/dashboard").then((d) => { setData(d); setError(null); })
      .catch(() => setError("Could not load the dashboard."));
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, []);
  return { data, error };
}

export function HospitalToday({ data }: { data: DashboardData }) {
  const c = data.common;
  if (c.empty) return <p className="rounded-2xl border border-slate-200 bg-white p-5 text-sm text-slate-600">{c.empty}</p>;
  return (
    <section aria-labelledby="today-h" className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="today-h" className="text-lg font-semibold">Hospital today</h2>
        {c.as_of && <p className="text-xs text-slate-500">Updated {formatClock(c.as_of)} · refreshes every 30 s</p>}
      </div>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">{c.kpis.map((k) => <KpiCard key={k.label} k={k} />)}</div>
      {c.alerts.length > 0 && (
        <ul className="grid gap-2 md:grid-cols-2" aria-label="Hospital alerts">
          {c.alerts.map((a, i) => (
            <li key={i}><Link href={a.link} className={`block rounded-xl border px-3 py-2 text-sm ${a.severity === "high" ? "border-red-300 bg-red-50 text-red-900" : a.severity === "medium" ? "border-amber-300 bg-amber-50 text-amber-900" : "border-sky-200 bg-sky-50 text-sky-900"}`}>{a.text}</Link></li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function RoleDashboard({ data }: { data: DashboardData }) {
  const r = data.role;
  const notes = data.common.notifications;
  if (!r.kpis.length) return null;
  return (
    <section aria-labelledby="role-h" className="space-y-3">
      <h2 id="role-h" className="text-lg font-semibold">{r.title}</h2>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">{r.kpis.map((k) => <KpiCard key={k.label} k={k} />)}</div>
      <div className="grid gap-4 lg:grid-cols-3">
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm lg:col-span-1">
          <h3 className="mb-2 text-sm font-semibold">To do</h3>
          {r.todo.length === 0 ? <p className="text-sm text-slate-500">Nothing waiting for you right now.</p> : (
            <ul className="space-y-1.5">
              {r.todo.map((t) => (
                <li key={t.text}>
                  <Link href={t.link} className="flex items-start gap-2 rounded-lg px-2 py-1.5 text-sm hover:bg-slate-50">
                    <span aria-hidden className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${SEVERITY[t.severity]}`} />
                    <span className="flex-1">{t.text}</span>
                    <span className="rounded-full bg-slate-100 px-2 text-xs font-semibold tabular-nums">{t.count}</span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </div>
        {r.lists.filter((l) => l.rows.length).slice(0, 1).map((l) => (
          <div key={l.title} className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            <h3 className="mb-2 text-sm font-semibold">{l.title}</h3>
            <ul className="divide-y divide-slate-100 text-sm">
              {l.rows.map((row, i) => (
                <li key={i}><Link href={row.link} className="flex justify-between gap-3 py-1.5 hover:text-teal">
                  <span className="min-w-0 truncate">{row.text}</span><span className="shrink-0 text-xs text-slate-500">{row.note}</span></Link></li>
              ))}
            </ul>
          </div>
        ))}
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
          <h3 className="mb-2 text-sm font-semibold">Notifications</h3>
          {notes.length === 0 ? <p className="text-sm text-slate-500">No notifications.</p> : (
            <ul className="space-y-2 text-sm">
              {notes.map((n, i) => (
                <li key={i}><p className="font-medium">{n.title}</p><p className="text-xs text-slate-500">{n.body}</p>
                  <p className="text-[11px] text-slate-400">{formatDateTime(n.at)}</p></li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}
