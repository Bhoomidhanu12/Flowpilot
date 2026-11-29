"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiError, api, tokenStore } from "../beds/_lib/api";
import type { CurrentUser } from "../beds/_lib/types";
import { LoginCard } from "../beds/_components/LoginCard";
import { ChatPanel } from "./_components/ChatPanel";
import { Dashboard } from "./_components/Dashboard";
import { PlanPanel } from "./_components/PlanPanel";
import { type Lang, type NotificationItem, type Plan, planApi } from "./_lib/api";

const MANAGER_ROLES = ["bed_manager", "medical_superintendent", "admin"];

export default function CommandPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="Command centre" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <CommandWorkspace onLogout={logout} />;
}

function CommandWorkspace({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [lang, setLang] = useState<Lang>("en");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [notifications, setNotifications] = useState<NotificationItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadNotifications = useCallback(() => {
    planApi.notifications().then(setNotifications).catch(() => undefined);
  }, []);

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    loadNotifications();
  }, [onLogout, loadNotifications]);

  async function generate() {
    setBusy(true);
    setError(null);
    try {
      setPlan(await planApi.propose(lang));
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onLogout();
      else setError(err instanceof ApiError ? err.message : "Could not generate a plan");
    } finally {
      setBusy(false);
    }
  }

  function updated(p: Plan) {
    setPlan(p);
    if (p.status !== "proposed") loadNotifications();
  }

  const hi = lang === "hi";
  const isManager = !!user && MANAGER_ROLES.includes(user.role);

  return (
    <main className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-[1500px] flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div>
              <h1 className="font-bold leading-tight">{hi ? "कमांड सेंटर" : "Command centre"}</h1>
              <p className="text-xs text-slate-500">{hi ? "योजना एजेंट और कोपायलट" : "Planning agent & copilot"}</p>
            </div>
            <nav className="ml-4 hidden gap-3 text-sm md:flex">
              {[["/beds", hi ? "बेड" : "Beds"], ["/staffing", hi ? "स्टाफ़" : "Staffing"], ["/discharge", hi ? "डिस्चार्ज" : "Discharges"],
                ["/reports", hi ? "रिपोर्ट" : "Reports"], ["/district", hi ? "ज़िला" : "District"], ["/impact", hi ? "प्रभाव" : "Impact"], ["/harness", hi ? "AI सुरक्षा" : "AI safety"]].map(([href, label]) => (
                <Link key={href} href={href} className="text-slate-600 hover:text-teal">{label}</Link>
              ))}
            </nav>
          </div>
          <div className="flex items-center gap-2 text-sm">
            <div role="group" aria-label="Language" className="flex rounded-lg bg-slate-100 p-0.5 text-xs">
              {(["en", "hi"] as Lang[]).map((l) => (
                <button key={l} type="button" aria-pressed={lang === l} onClick={() => setLang(l)}
                  className={`rounded-md px-2.5 py-1 font-medium ${lang === l ? "bg-white shadow-sm" : "text-slate-600"}`}>
                  {l === "en" ? "English" : "हिंदी"}
                </button>
              ))}
            </div>
            {user && <span className="hidden text-xs text-slate-500 md:inline">{user.full_name} · {user.role.replace("_", " ")}</span>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium hover:bg-slate-50">
              {hi ? "साइन आउट" : "Sign out"}
            </button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-[1500px] px-6 py-5">
        {user && !isManager && (
          <p className="mb-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
            {hi ? "कमांड सेंटर बेड मैनेजर और चिकित्सा अधीक्षक के लिए है।" : "The command centre is for bed managers and the medical superintendent."}
          </p>
        )}
        <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr),26rem]">
          <div className="min-w-0 space-y-5">
            <Dashboard lang={lang} refreshKey={plan?.status === "executed" ? plan.id : 0} />
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm text-slate-600">
                {hi ? "ऑप्टिमाइज़र मरीज़ों को बेड देता है और 2–3 विकल्पों की तुलना करता है। हर योजना मंज़ूरी के बाद ही लागू होती है।"
                    : "The optimiser assigns patients to beds and compares 2–3 options. Nothing changes until a manager approves."}
              </p>
              <button type="button" onClick={generate} disabled={busy || !isManager}
                className="rounded-lg bg-ink px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
                {busy ? "…" : hi ? "अभी योजना बनाएँ" : "Generate plan now"}
              </button>
            </div>
            {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
            {plan ? (
              <PlanPanel plan={plan} lang={lang} userRole={user?.role ?? null} onUpdate={updated} />
            ) : (
              <div className="rounded-2xl border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">
                {hi ? "कोपायलट से पूछें या योजना बनाएँ।" : "Ask the copilot a question or generate a plan to see options here."}
              </div>
            )}
            {notifications.length > 0 && (
              <section aria-labelledby="notif-title" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                <h2 id="notif-title" className="mb-2 text-sm font-semibold">{hi ? "सूचनाएँ" : "Notifications"}</h2>
                <ul className="max-h-56 space-y-1.5 overflow-y-auto text-sm">
                  {notifications.map((n) => (
                    <li key={n.id} className="border-l-2 border-teal pl-2">
                      <span className="text-xs text-slate-500">{n.role.replace("_", " ")}{n.plan_id ? ` · plan #${n.plan_id}` : ""}</span>
                      <p><b>{n.title}.</b> {n.body}</p>
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </div>
          <aside className="xl:sticky xl:top-4 xl:self-start" aria-label="Copilot">
            <ChatPanel lang={lang} onPlan={setPlan} />
          </aside>
        </div>
      </div>
    </main>
  );
}
