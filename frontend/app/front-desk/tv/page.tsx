"use client";

import { useEffect, useRef, useState } from "react";

import { API_URL } from "../../beds/_lib/api";

interface Board {
  code: string;
  name: string;
  name_hi: string;
  now_serving: string | null;
  next: string[];
  waiting: number;
}

/** Public "now serving" board for the OPD waiting hall. Token numbers only. */
export default function TvDisplay() {
  const [boards, setBoards] = useState<Board[]>([]);
  const [hospital, setHospital] = useState("");
  const [clock, setClock] = useState("");
  const [flash, setFlash] = useState<Set<string>>(new Set());
  const previous = useRef<Record<string, string | null>>({});

  useEffect(() => {
    const load = () => fetch(`${API_URL}/api/v1/opd/display`, { cache: "no-store" }).then((r) => r.json())
      .then((d: { hospital: string; boards: Board[] }) => {
        const changed = new Set<string>();
        d.boards.forEach((b) => {
          if (previous.current[b.code] !== undefined && previous.current[b.code] !== b.now_serving) changed.add(b.code);
          previous.current[b.code] = b.now_serving;
        });
        setHospital(d.hospital);
        setBoards(d.boards);
        if (changed.size) {
          setFlash(changed);
          setTimeout(() => setFlash(new Set()), 4000);
        }
      }).catch(() => undefined);
    load();
    const t = setInterval(load, 5000);
    const c = setInterval(() => setClock(new Date().toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" })), 1000);
    return () => { clearInterval(t); clearInterval(c); };
  }, []);

  return (
    <main className="min-h-screen bg-slate-950 p-6 text-white">
      <header className="mb-6 flex items-end justify-between border-b border-white/10 pb-4">
        <div>
          <p className="text-sm uppercase tracking-[0.3em] text-emerald-300">Now serving · अभी बुलाया जा रहा है</p>
          <h1 className="text-3xl font-bold">{hospital || "OPD"}</h1>
        </div>
        <p className="text-5xl font-bold tabular-nums">{clock}</p>
      </header>
      {boards.length === 0 ? (
        <p className="mt-20 text-center text-2xl text-white/60">No tokens yet today · आज अभी कोई टोकन नहीं</p>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {boards.map((b) => (
            <section key={b.code} className={`rounded-2xl border p-5 transition ${flash.has(b.code)
              ? "animate-pulse border-amber-300 bg-amber-400/20" : "border-white/10 bg-white/5"}`}>
              <div className="flex items-baseline justify-between">
                <h2 className="text-xl font-semibold">{b.name}</h2>
                <span className="text-sm text-white/60">{b.waiting} waiting</span>
              </div>
              <p className="text-sm text-white/60">{b.name_hi}</p>
              <p className="mt-3 font-mono text-6xl font-extrabold tracking-wider text-emerald-300">{b.now_serving ?? "—"}</p>
              <p className="mt-3 text-sm text-white/70">
                Next / अगला: <span className="font-mono text-lg text-white">{b.next.join("  ·  ") || "—"}</span>
              </p>
            </section>
          ))}
        </div>
      )}
    </main>
  );
}
