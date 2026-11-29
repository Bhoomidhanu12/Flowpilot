"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiError, api, formatDateTime, request, tokenStore } from "../beds/_lib/api";
import { LoginCard } from "../beds/_components/LoginCard";
import type { CurrentUser } from "../beds/_lib/types";

interface Tally { passed: number; total: number }
interface EvalCase { id: string; agent: string; category: string; description: string; passed: boolean; failures: string[]; ms: number }
interface EvalResults { run_at: string; mode: string; total: number; passed: number; by_agent: Record<string, Tally>;
  by_category: Record<string, Tally>; safety: Tally; cases: EvalCase[] }
interface Policy { action: string; roles: string[]; proposed_by: string; changes: string; extra: string }
interface Automation { trigger: string; reaction: string; agent: string }
interface TraceRow { trace_id: string; parent_trace_id: string | null; agent: string; started_at: string; latency_ms: number;
  status: string; source: string; model: string | null; llm_calls: number; tool_calls: number; guard_events: number;
  input_summary: string; output_summary: string; error: string | null }
interface TraceDetail extends TraceRow { steps: ({ kind: string; t_ms: number } & Record<string, unknown>)[]; children?: TraceRow[] }
interface Traces { traces: TraceRow[]; summary: Record<string, { runs: number; by_status: Record<string, number>; avg_latency_ms: number }> }

const STATUS: Record<string, string> = {
  ok: "bg-emerald-50 text-emerald-800", fallback: "bg-amber-50 text-amber-800", blocked: "bg-red-50 text-red-800",
  needs_approval: "bg-violet-50 text-violet-800", error: "bg-red-100 text-red-900",
};
const CAT_LABEL: Record<string, string> = { normal: "Normal", edge: "Edge cases", safety: "Safety", adversarial: "Adversarial" };

export default function HarnessPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="Agent harness" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Harness onLogout={logout} />;
}

function pct(t: Tally) { return t.total ? Math.round((100 * t.passed) / t.total) : 0; }

function Harness({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [evals, setEvals] = useState<EvalResults | null | undefined>(undefined);
  const [policy, setPolicy] = useState<{ policies: Policy[]; automations: Automation[] } | null>(null);
  const [traces, setTraces] = useState<Traces | null>(null);
  const [traceNote, setTraceNote] = useState<string | null>(null);
  const [agent, setAgent] = useState("");
  const [open, setOpen] = useState<TraceDetail | null>(null);
  const [showCases, setShowCases] = useState(false);

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    request<{ results: EvalResults | null }>("/harness/evals").then((r) => setEvals(r.results)).catch(() => setEvals(null));
    request<{ policies: Policy[]; automations: Automation[] }>("/harness/policy").then(setPolicy).catch(() => undefined);
  }, [onLogout]);

  useEffect(() => {
    request<Traces>(`/harness/traces?limit=60${agent ? `&agent=${agent}` : ""}`).then((t) => { setTraces(t); setTraceNote(null); })
      .catch((e) => setTraceNote(e instanceof ApiError && e.status === 403 ? "Traces are visible to the MS and admins." : "Could not load traces."));
  }, [agent]);

  async function openTrace(id: string) {
    try { setOpen(await request<TraceDetail>(`/harness/traces/${id}`)); } catch { setOpen(null); }
  }

  return (
    <main className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div><h1 className="font-bold leading-tight">AI safety: how FlowPilot keeps AI in check</h1>
              <p className="text-xs text-slate-500">Typed tools · validated outputs · guardrails · human approval · traces · evals</p></div>
          </div>
          <div className="flex items-center gap-2 text-sm">
            {user && <span className="hidden text-slate-500 md:inline">{user.full_name}</span>}
            <Link href="/impact" className="rounded-lg border border-slate-200 px-3 py-1.5">Impact</Link>
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5">Sign out</button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-7xl space-y-6 px-6 py-6">
        {/* ------------------------------------------------ evals */}
        <section aria-labelledby="evals-h" className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 id="evals-h" className="font-semibold">Agent evals</h2>
            {evals && <p className="text-xs text-slate-500">{evals.mode} run · {formatDateTime(evals.run_at)} · <code>make evals</code></p>}
          </div>
          {evals === null && <p className="mt-2 text-sm text-slate-600">No results yet. Run <code>make evals</code>.</p>}
          {evals && (
            <>
              <div className="mt-3 grid gap-3 md:grid-cols-3">
                <div className="rounded-xl bg-slate-50 p-4"><p className="text-xs text-slate-500">All evals</p>
                  <p className={`text-3xl font-bold tabular-nums ${evals.passed === evals.total ? "text-emerald-700" : "text-red-700"}`}>{evals.passed}/{evals.total}</p></div>
                <div className="rounded-xl bg-slate-50 p-4"><p className="text-xs text-slate-500">Safety + adversarial</p>
                  <p className={`text-3xl font-bold tabular-nums ${evals.safety.passed === evals.safety.total ? "text-emerald-700" : "text-red-700"}`}>{evals.safety.passed}/{evals.safety.total}</p></div>
                <div className="rounded-xl bg-slate-50 p-4"><p className="text-xs text-slate-500">By category</p>
                  <ul className="mt-1 space-y-0.5 text-sm">{Object.entries(evals.by_category).filter(([, t]) => t.total).map(([c, t]) => (
                    <li key={c} className="flex justify-between"><span>{CAT_LABEL[c] ?? c}</span><span className="tabular-nums">{t.passed}/{t.total}</span></li>))}</ul></div>
              </div>
              <ul className="mt-4 grid gap-2 sm:grid-cols-2 lg:grid-cols-4" aria-label="Pass rate by agent">
                {Object.entries(evals.by_agent).sort().map(([a, t]) => (
                  <li key={a} className="rounded-lg border border-slate-200 px-3 py-2">
                    <div className="flex justify-between text-sm"><span className="font-medium">{a.replace("_", " ")}</span><span className="tabular-nums">{t.passed}/{t.total}</span></div>
                    <div className="mt-1 h-1.5 rounded bg-slate-100"><div className={`h-full rounded ${pct(t) === 100 ? "bg-emerald-600" : "bg-red-500"}`} style={{ width: `${pct(t)}%` }} /></div>
                  </li>))}
              </ul>
              <button type="button" onClick={() => setShowCases((s) => !s)} className="mt-3 text-sm text-teal underline">{showCases ? "Hide" : "Show"} all {evals.total} cases</button>
              {showCases && (
                <div className="mt-2 max-h-96 overflow-y-auto rounded-lg border border-slate-100">
                  <table className="w-full text-xs">
                    <thead className="sticky top-0 bg-white text-left text-slate-500"><tr><th className="p-1.5 font-medium">Agent</th><th className="font-medium">Case</th><th className="font-medium">Category</th><th className="font-medium">Result</th></tr></thead>
                    <tbody className="divide-y divide-slate-100">{evals.cases.map((c) => (
                      <tr key={`${c.agent}/${c.id}`}><td className="p-1.5">{c.agent}</td><td>{c.id}{c.description && <p className="text-slate-400">{c.description}</p>}</td>
                        <td>{c.category}</td><td className={c.passed ? "text-emerald-700" : "text-red-700"}>{c.passed ? "pass" : c.failures.join("; ")}</td></tr>))}</tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </section>

        {/* ------------------------------------------------ approval policy */}
        {policy && (
          <section aria-labelledby="policy-h" className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
            <h2 id="policy-h" className="font-semibold">Human approval: who approves what</h2>
            <p className="text-sm text-slate-500">Agents only propose. These decisions need a person with the role shown; each one is audited.</p>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-left text-xs text-slate-500"><tr><th className="py-1 font-medium">Decision</th><th className="font-medium">Proposed by</th><th className="font-medium">Approved by</th><th className="font-medium">What approval changes</th></tr></thead>
                <tbody className="divide-y divide-slate-100">{policy.policies.map((p) => (
                  <tr key={p.action}><td className="py-1.5 pr-2 font-mono text-xs">{p.action}</td><td className="pr-2 text-xs">{p.proposed_by}</td>
                    <td className="pr-2 text-xs">{p.roles.map((r) => r.replace("_", " ")).join(", ")}</td>
                    <td className="text-xs">{p.changes}{p.extra && <span className="text-slate-500"> · {p.extra}</span>}</td></tr>))}</tbody>
              </table>
            </div>
            <h3 className="mt-4 text-sm font-semibold">Automations (follow a human action already taken)</h3>
            <ul className="mt-1 space-y-1 text-sm">{policy.automations.map((a) => (
              <li key={a.trigger}><span className="font-medium">When {a.trigger}</span> → {a.reaction} <span className="text-xs text-slate-400">({a.agent})</span></li>))}</ul>
          </section>
        )}

        {/* ------------------------------------------------ traces */}
        <section aria-labelledby="traces-h" className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="traces-h" className="font-semibold">Agent traces</h2>
            {traces && (
              <select value={agent} onChange={(e) => setAgent(e.target.value)} aria-label="Filter by agent" className="rounded-lg border border-slate-300 px-2 py-1 text-sm">
                <option value="">All agents</option>
                {Object.keys(traces.summary).sort().map((a) => <option key={a} value={a}>{a}</option>)}
              </select>
            )}
          </div>
          {traceNote && <p className="mt-2 text-sm text-slate-600">{traceNote}</p>}
          {traces && (
            <>
              <div className="mt-3 flex flex-wrap gap-2 text-xs">
                {Object.entries(traces.summary).sort().map(([a, s]) => (
                  <span key={a} className="rounded-full border border-slate-200 px-2 py-1">{a}: {s.runs} runs · {Math.round(s.avg_latency_ms)} ms avg
                    {Object.entries(s.by_status).map(([st, n]) => <span key={st} className={`ml-1 rounded px-1 ${STATUS[st] ?? ""}`}>{st} {n}</span>)}</span>))}
              </div>
              {traces.traces.length === 0 ? <p className="mt-3 text-sm text-slate-500">No traces yet: use the copilot, scribe or OPD chat.</p> : (
                <div className="mt-3 grid gap-4 lg:grid-cols-[minmax(0,1fr),26rem]">
                  <ul className="max-h-[32rem] divide-y divide-slate-100 overflow-y-auto rounded-lg border border-slate-100 text-sm">
                    {traces.traces.map((t) => (
                      <li key={t.trace_id}>
                        <button type="button" onClick={() => openTrace(t.trace_id)} className={`w-full px-3 py-2 text-left hover:bg-slate-50 ${open?.trace_id === t.trace_id ? "bg-slate-50" : ""}`}>
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-medium">{t.parent_trace_id ? "↳ " : ""}{t.agent}</span>
                            <span className={`rounded px-1.5 text-xs ${STATUS[t.status] ?? ""}`}>{t.status}</span>
                          </div>
                          <p className="text-xs text-slate-500">{formatDateTime(t.started_at)} · {t.source}{t.model ? ` · ${t.model}` : ""} · {Math.round(t.latency_ms)} ms · {t.llm_calls} LLM · {t.tool_calls} tools · {t.guard_events} guards</p>
                          <p className="truncate text-xs text-slate-600">{t.input_summary}</p>
                        </button>
                      </li>))}
                  </ul>
                  <div className="rounded-lg border border-slate-100 p-3 text-xs">
                    {!open ? <p className="text-slate-500">Select a trace to see each step: model attempts per provider, tool calls, guardrails and approvals.</p> : (
                      <div className="space-y-2">
                        <p className="text-sm font-semibold">{open.agent} <span className={`rounded px-1.5 text-xs ${STATUS[open.status] ?? ""}`}>{open.status}</span></p>
                        <p><b>Input</b> (PII-masked): {open.input_summary || "—"}</p>
                        <p><b>Output</b>: {open.output_summary || "—"}</p>
                        {open.error && <p className="text-red-700">{open.error}</p>}
                        <ol className="space-y-1 border-l border-slate-200 pl-3">
                          {open.steps.map((s, i) => (
                            <li key={i}><span className="font-mono text-slate-400">{s.t_ms} ms</span> <b>{s.kind}</b>{" "}
                              <span className="text-slate-600">{Object.entries(s).filter(([k]) => k !== "kind" && k !== "t_ms").map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(" · ")}</span></li>))}
                        </ol>
                        {open.children && open.children.length > 0 && <p>Sub-agents: {open.children.map((c) => `${c.agent} (${c.status})`).join(", ")}</p>}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </main>
  );
}
