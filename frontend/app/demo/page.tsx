"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, request, tokenStore } from "../beds/_lib/api";
import { LoginCard } from "../beds/_components/LoginCard";

interface Scene { key: string; title: string; seconds: number; link: string }
interface ScenesResponse { enabled: boolean; scenes: Scene[] }
interface SceneResult extends Scene { lines: string[]; chat?: { from: string; text: string }[]; tool_calls?: string[] }
type Status = "idle" | "running" | "done" | "error";

export default function DemoPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="Demo mode (medical superintendent)" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Demo onLogout={logout} />;
}

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

function Demo({ onLogout }: { onLogout: () => void }) {
  const [scenes, setScenes] = useState<Scene[]>([]);
  const [results, setResults] = useState<Record<string, SceneResult | string>>({});
  const [current, setCurrent] = useState<number>(-1);
  const [status, setStatus] = useState<Status>("idle");
  const [elapsed, setElapsed] = useState(0);
  const stop = useRef(false);
  const total = scenes.reduce((a, s) => a + s.seconds, 0);

  useEffect(() => {
    request<ScenesResponse>("/demo/scenes").then((r) => r.enabled ? setScenes(r.scenes)
      : setResults({ _: "The presentation tour is turned off. An administrator can enable it with DEMO_MODE_ENABLED=true in .env." }))
      .catch((e) => setResults({ _: e instanceof ApiError && e.status === 403 ? "Demo mode is for the medical superintendent." : "Could not load the demo." }));
  }, []);

  useEffect(() => {
    if (status !== "running") return;
    const t = setInterval(() => setElapsed((e) => e + 1), 1000);
    return () => clearInterval(t);
  }, [status]);

  async function play() {
    stop.current = false;
    setResults({}); setElapsed(0); setStatus("running");
    for (let i = 0; i < scenes.length; i++) {
      if (stop.current) break;
      const s = scenes[i];
      setCurrent(i);
      const started = Date.now();
      try {
        const r = await request<SceneResult>(`/demo/scenes/${s.key}`, { method: "POST" });
        setResults((m) => ({ ...m, [s.key]: r }));
      } catch (e) {
        setResults((m) => ({ ...m, [s.key]: e instanceof ApiError ? e.message : "Scene failed" }));
      }
      const left = s.seconds * 1000 - (Date.now() - started);
      for (let t = 0; t < left && !stop.current; t += 250) await wait(250);
    }
    setStatus(stop.current ? "idle" : "done");
  }

  const scene = current >= 0 ? scenes[current] : null;
  const result = scene ? results[scene.key] : undefined;

  return (
    <main className="flex min-h-screen flex-col bg-slate-950 text-white">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-white/10 px-6 py-3">
        <div className="flex items-center gap-3">
          <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold" aria-label="FlowPilot home">F</Link>
          <div><h1 className="font-bold leading-tight">FlowPilot demo</h1><p className="text-xs text-slate-400">Scripted 3-minute scenario · real services · synthetic data</p></div>
        </div>
        <div className="flex items-center gap-2 text-sm">
          {status === "running"
            ? <button type="button" onClick={() => { stop.current = true; }} className="rounded-lg border border-white/20 px-4 py-2">Stop</button>
            : <button type="button" disabled={!scenes.length} onClick={play} className="rounded-lg bg-emerald-500 px-5 py-2 font-semibold text-slate-950 disabled:opacity-40">
                ▶ {status === "done" ? "Play again" : "Play demo"}</button>}
          <Link href="/impact" className="rounded-lg border border-white/20 px-3 py-2">Impact</Link>
          <button type="button" onClick={onLogout} className="rounded-lg border border-white/20 px-3 py-2">Sign out</button>
        </div>
      </header>
      <div className="h-1 bg-white/10" aria-hidden><div className="h-full bg-emerald-400 transition-all" style={{ width: `${total ? Math.min(100, (elapsed / total) * 100) : 0}%` }} /></div>
      <div className="grid flex-1 gap-6 p-6 lg:grid-cols-[18rem,minmax(0,1fr)]">
        <ol className="space-y-1 text-sm" aria-label="Scenes">
          {scenes.map((s, i) => {
            const r = results[s.key];
            return (
              <li key={s.key} className={`rounded-lg px-3 py-2 ${i === current ? "bg-white/10 font-semibold" : "text-slate-400"}`}>
                {typeof r === "string" ? "⚠ " : r ? "✓ " : ""}{s.title}<span className="ml-1 text-xs text-slate-500">{s.seconds}s</span>
              </li>
            );
          })}
          {total > 0 && <li className="px-3 pt-2 text-xs text-slate-500">{Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, "0")} / {Math.floor(total / 60)}:{String(total % 60).padStart(2, "0")}</li>}
        </ol>
        <section aria-live="polite" className="rounded-2xl bg-white/5 p-8">
          {typeof results._ === "string" && <p className="text-red-300">{results._}</p>}
          {!scene && !results._ && (
            <div className="max-w-2xl space-y-3 text-slate-300">
              <p className="text-2xl font-bold text-white">One button, seven moments of a hospital day.</p>
              <p>Each scene calls the real FlowPilot services as demo staff: a WhatsApp registration in Hindi, the AI scribe, an ED crisis plan, your approval, the discharge event chain, auto-reports and the district 108 view.</p>
              <p className="text-sm text-slate-400">Pressing Play means you, the signed-in medical superintendent, approve the plan in scene 4. Everything is written to the audit log and uses synthetic data.</p>
            </div>
          )}
          {scene && (
            <div className="space-y-5">
              <h2 className="text-3xl font-bold">{scene.title}</h2>
              {result === undefined && <p className="text-slate-400">Working…</p>}
              {typeof result === "string" && <p className="text-red-300">{result}</p>}
              {result && typeof result !== "string" && (
                <>
                  {result.chat && (
                    <div className="max-h-[26rem] max-w-xl space-y-2 overflow-y-auto rounded-2xl bg-[#0b141a] p-4">
                      {result.chat.map((m, i) => (
                        <p key={i} className={`w-fit max-w-[85%] whitespace-pre-wrap rounded-xl px-3 py-2 text-sm ${m.from === "patient" ? "ml-auto bg-[#005c4b]" : "bg-[#202c33]"}`}>
                          {m.text.split(/\*([^*]+)\*/).map((part, j) => j % 2 ? <b key={j}>{part}</b> : part)}</p>
                      ))}
                    </div>
                  )}
                  <ul className="max-w-4xl space-y-2 text-lg leading-relaxed">
                    {result.lines.map((l, i) => <li key={i} className={l.startsWith("•") ? "pl-4 text-base text-slate-300" : ""}>{l}</li>)}
                  </ul>
                  {result.tool_calls && result.tool_calls.length > 0 && (
                    <p className="text-xs text-slate-400">Copilot tools used: {result.tool_calls.join(", ")}</p>
                  )}
                  <Link href={result.link} target="_blank" className="inline-block text-sm text-emerald-300 underline">Open this screen ↗</Link>
                </>
              )}
            </div>
          )}
        </section>
      </div>
    </main>
  );
}
