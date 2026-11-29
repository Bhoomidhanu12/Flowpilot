"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useState } from "react";

import { ApiError, formatDateTime, request } from "../beds/_lib/api";

interface Status {
  abdm: { mode: string; gateway_url: string; client_id_set: boolean; client_secret_set: boolean; abha_verification: string };
  ihip: { mode: string };
  district: { source: string; facilities: number; fresh: number; stale_or_missing: number };
}
interface Key { id: number; name: string; purpose: string; purpose_label: string; prefix: string; created_at: string | null; last_used_at: string | null; revoked: boolean }
const json = (body: unknown): RequestInit => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function Pill({ ok, children }: { ok: boolean | "warn"; children: React.ReactNode }) {
  const cls = ok === true ? "bg-emerald-50 text-emerald-800" : ok === "warn" ? "bg-amber-50 text-amber-800" : "bg-slate-100 text-slate-600";
  return <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${cls}`}>{children}</span>;
}

export function Integrations() {
  const [s, setS] = useState<Status | null>(null);
  const [keys, setKeys] = useState<Key[]>([]);
  const [form, setForm] = useState({ name: "", purpose: "108" });
  const [secret, setSecret] = useState<{ name: string; value: string } | null>(null);
  const [check, setCheck] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    request<Status>("/admin/integrations").then(setS).catch(() => undefined);
    request<{ keys: Key[] }>("/admin/api-keys").then((r) => setKeys(r.keys)).catch(() => undefined);
  }, []);
  useEffect(load, [load]);

  async function create(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const r = await request<{ key: Key; secret: string }>("/admin/api-keys", json(form));
      setSecret({ name: r.key.name, value: r.secret }); setForm({ ...form, name: "" }); load();
    } catch (err) { setError(err instanceof ApiError ? err.message : "Could not create the key"); }
  }

  async function revoke(k: Key) {
    if (!window.confirm(`Revoke the key for ${k.name}? That system stops working until it gets a new key.`)) return;
    await request(`/admin/api-keys/${k.id}/revoke`, { method: "POST" }).catch(() => undefined);
    load();
  }

  async function testAbdm() {
    setCheck("Checking…");
    const r = await request<{ ok: boolean; message: string }>("/admin/integrations/abdm/check", { method: "POST" })
      .catch((e) => ({ ok: false, message: e instanceof ApiError ? e.message : "Check failed" }));
    setCheck(r.message);
  }

  const apiBase = typeof window !== "undefined" ? (window.location.port === "3000" ? `${window.location.protocol}//${window.location.hostname}:8000` : window.location.origin) : "";
  return (
    <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <h2 className="font-semibold">Integrations</h2>
      {s && (
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          <div className="rounded-xl bg-slate-50 p-3 text-sm">
            <p className="font-medium">District facility data <Pill ok={s.district.source === "register" ? true : "warn"}>{s.district.source === "register" ? "real register" : "examples only"}</Pill></p>
            <p className="text-xs text-slate-600">{s.district.facilities} facilities · {s.district.fresh} up to date · {s.district.stale_or_missing} stale or missing</p>
            <Link href="/district/facilities" className="text-xs text-teal underline">Manage facilities and update links</Link>
          </div>
          <div className="rounded-xl bg-slate-50 p-3 text-sm">
            <p className="font-medium">IHIP reporting <Pill ok={s.ihip.mode === "manual" ? true : "warn"}>{s.ihip.mode === "manual" ? "portal upload" : "mock"}</Pill></p>
            <p className="text-xs text-slate-600">{s.ihip.mode === "manual" ? "Reports: download the IHIP sheet, upload it on the IHIP portal, record the acknowledgement number." : "Mock references only (IHIP_MODE=mock)."}</p>
          </div>
          <div className="rounded-xl bg-slate-50 p-3 text-sm">
            <p className="font-medium">ABHA (ABDM) <Pill ok={s.abdm.mode === "sandbox" ? (s.abdm.client_id_set && s.abdm.client_secret_set ? true : "warn") : false}>{s.abdm.mode}</Pill></p>
            <p className="text-xs text-slate-600">Gateway {s.abdm.gateway_url} · client ID {s.abdm.client_id_set ? "set" : "not set"} · secret {s.abdm.client_secret_set ? "set" : "not set"}</p>
            <p className="text-xs text-slate-600">ABHA verification: {s.abdm.abha_verification}</p>
            <button type="button" onClick={testAbdm} className="mt-1 rounded border border-slate-300 bg-white px-2 py-1 text-xs">Test ABDM connection</button>
            {check && <p className="mt-1 text-xs">{check}</p>}
          </div>
          <div className="rounded-xl bg-slate-50 p-3 text-sm">
            <p className="font-medium">108 ambulance API <Pill ok={keys.some((k) => k.purpose === "108" && !k.revoked) ? true : "warn"}>{keys.some((k) => k.purpose === "108" && !k.revoked) ? "key issued" : "no key yet"}</Pill></p>
            <p className="break-all text-xs text-slate-600">GET <code>{apiBase}/api/v1/integrations/108/nearest?lat=…&amp;lon=…&amp;need=icu</code> with header <code>X-API-Key</code>. Recommends; never dispatches.</p>
          </div>
        </div>
      )}

      <h3 className="mt-5 text-sm font-semibold">API keys for outside systems</h3>
      {error && <p role="alert" className="mt-2 rounded-lg bg-red-50 p-2 text-sm text-red-800">{error}</p>}
      {secret && (
        <div role="alert" className="mt-2 rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm">
          <p className="font-semibold">Key for {secret.name}</p>
          <p className="mt-1 break-all"><code className="rounded bg-white px-2 py-0.5">{secret.value}</code>
            <button type="button" onClick={() => navigator.clipboard?.writeText(secret.value).catch(() => undefined)} className="ml-2 rounded border border-amber-300 bg-white px-2 py-0.5 text-xs">Copy</button></p>
          <p className="mt-1 text-amber-900">Give it to the other system&apos;s team securely. It is shown only now; FlowPilot stores only a fingerprint.</p>
          <button type="button" onClick={() => setSecret(null)} className="mt-1 text-xs underline">Done, hide it</button>
        </div>
      )}
      <form onSubmit={create} className="mt-2 flex flex-wrap gap-2">
        <input aria-label="Key name" required placeholder="Who uses it, e.g. 108 MP control room" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })}
          className="min-w-[16rem] flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        <select aria-label="Purpose" value={form.purpose} onChange={(e) => setForm({ ...form, purpose: e.target.value })} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">
          <option value="108">108 ambulance operator</option><option value="facility_feed">Facility capacity feed</option>
        </select>
        <button type="submit" className="rounded-lg bg-teal px-4 py-2 text-sm font-semibold text-white">Create key</button>
      </form>
      {keys.length > 0 && (
        <table className="mt-3 w-full text-sm">
          <thead className="text-left text-xs text-slate-500"><tr><th className="py-1 font-medium">Name</th><th className="font-medium">Purpose</th><th className="font-medium">Last used</th><th /></tr></thead>
          <tbody className="divide-y divide-slate-100">
            {keys.map((k) => (
              <tr key={k.id} className={k.revoked ? "text-slate-400" : ""}>
                <td className="py-1.5">{k.name} <span className="font-mono text-xs text-slate-400">{k.prefix}…</span></td>
                <td>{k.purpose_label}</td>
                <td className="text-xs">{k.revoked ? "revoked" : k.last_used_at ? formatDateTime(k.last_used_at) : "never"}</td>
                <td className="text-right">{!k.revoked && <button type="button" onClick={() => revoke(k)} className="rounded border border-slate-200 px-2 py-1 text-xs">Revoke</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
