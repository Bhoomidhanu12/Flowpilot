"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { request } from "../../beds/_lib/api";
import { BarChart, ColumnChart } from "../../_charts/Charts";
import type { Lang } from "../_lib/api";

interface Overview {
  hospital: { name: string; is_simulation: boolean; as_of: string };
  kpis: {
    opd_wait_median_minutes: number | null; opd_waiting_now: number; ed_door_to_doctor_median_minutes: number | null;
    ed_in_department: number; ed_waiting_for_doctor: number; ed_waiting_for_bed: number; ed_longest_bed_wait_minutes: number;
    occupancy_pct: number | null; free_beds: number; beds_freeing_next_4h: number; staff_absent_now: number;
    wards_over_nurse_ratio: number; pending_approvals: number; pending_breakdown: { plans: number; reports: number; handovers: number };
    ed_arrivals_today: number; ed_lwbs_today: number;
  };
  alerts: { severity: "high" | "medium" | "info"; text: string; link: string }[];
  charts: {
    occupancy_by_ward: { ward: string; pct: number; beds: number }[];
    ed_arrivals_by_hour: { hour: number; count: number }[];
    opd_by_department: { department: string; waiting: number; seen: number }[];
  };
}

const ALERT_STYLE = { high: "border-red-300 bg-red-50 text-red-900", medium: "border-amber-300 bg-amber-50 text-amber-900", info: "border-sky-200 bg-sky-50 text-sky-900" };

export function Dashboard({ lang, refreshKey }: { lang: Lang; refreshKey: number }) {
  const [data, setData] = useState<Overview | null>(null);
  useEffect(() => {
    const load = () => request<Overview>("/command/overview").then(setData).catch(() => undefined);
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, [refreshKey]);
  if (!data) return <p className="text-sm text-slate-500">Loading command centre…</p>;
  const k = data.kpis;
  const hi = lang === "hi";
  const cards = [
    { label: hi ? "OPD इंतज़ार (मध्य)" : "OPD wait (median)", value: k.opd_wait_median_minutes != null ? `${k.opd_wait_median_minutes} min` : "—", note: `${k.opd_waiting_now} ${hi ? "इंतज़ार में" : "waiting"}` },
    { label: hi ? "ED: डॉक्टर तक" : "ED door-to-doctor", value: k.ed_door_to_doctor_median_minutes != null ? `${k.ed_door_to_doctor_median_minutes} min` : "—", note: `${k.ed_in_department} ${hi ? "ED में" : "in ED"} · ${k.ed_waiting_for_bed} ${hi ? "बेड का इंतज़ार" : "need a bed"}`, warn: k.ed_waiting_for_bed > 5 },
    { label: hi ? "बेड भराव" : "Occupancy", value: `${k.occupancy_pct ?? "—"}%`, note: `${k.free_beds} ${hi ? "खाली" : "free"}`, warn: (k.occupancy_pct ?? 0) >= 92 },
    { label: hi ? "4 घंटे में खाली" : "Beds freeing in 4 h", value: `~${Math.round(k.beds_freeing_next_4h)}`, note: hi ? "बेड एजेंट पूर्वानुमान" : "bed agent forecast" },
    { label: hi ? "स्टाफ़ कमी" : "Staff gaps", value: `${k.staff_absent_now}`, note: `${k.wards_over_nurse_ratio} ${hi ? "वार्ड अनुपात से ऊपर" : "wards over ratio"}`, warn: k.wards_over_nurse_ratio > 0, link: "/staffing" },
    { label: hi ? "मंज़ूरी बाकी" : "Pending approvals", value: `${k.pending_approvals}`, note: `${k.pending_breakdown.plans} plans · ${k.pending_breakdown.reports} reports · ${k.pending_breakdown.handovers} handovers`, link: "/reports" },
  ];
  return (
    <section aria-label="Command centre" className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 2xl:grid-cols-6">
        {cards.map((c) => {
          const body = (
            <div className={`h-full rounded-2xl border bg-white p-3 shadow-sm ${c.warn ? "border-red-300" : "border-slate-200"}`}>
              <p className="text-[11px] font-medium text-slate-500">{c.label}</p>
              <p className={`mt-1 text-2xl font-bold tabular-nums ${c.warn ? "text-red-700" : ""}`}>{c.value}</p>
              <p className="text-[11px] text-slate-500">{c.note}</p>
            </div>
          );
          return c.link ? <Link key={c.label} href={c.link}>{body}</Link> : <div key={c.label}>{body}</div>;
        })}
      </div>
      {data.alerts.length > 0 && (
        <ul className="grid gap-2 md:grid-cols-2" aria-label="Alerts">
          {data.alerts.slice(0, 6).map((a, i) => (
            <li key={i}><Link href={a.link} className={`block rounded-xl border px-3 py-2 text-sm ${ALERT_STYLE[a.severity]}`}>{a.severity === "high" ? "⚠ " : ""}{a.text}</Link></li>
          ))}
        </ul>
      )}
      <div className="grid gap-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm lg:grid-cols-3">
        <BarChart title={hi ? "वार्ड अनुसार भराव %" : "Occupancy by ward (%)"} unit="%" max={100} threshold={92}
          data={data.charts.occupancy_by_ward.map((w) => ({ label: w.ward.replace(" Ward", ""), value: w.pct }))} />
        <ColumnChart title={hi ? "आज ED आगमन (घंटेवार)" : "ED arrivals today by hour"}
          data={data.charts.ed_arrivals_by_hour.map((h) => ({ label: String(h.hour), value: h.count }))} />
        <BarChart title={hi ? "OPD: इंतज़ार / कुल" : "OPD: waiting / total"} color="#f59e0b"
          data={data.charts.opd_by_department.slice(0, 8).map((d) => ({ label: d.department, value: d.waiting, secondary: d.seen }))} />
      </div>
    </section>
  );
}
