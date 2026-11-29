"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

import { ApiError } from "../../beds/_lib/api";
import { type ChatReply, type Lang, type Plan, TOOL_LABELS, planApi } from "../_lib/api";

interface Message {
  role: "user" | "assistant";
  content: string;
  meta?: Pick<ChatReply, "mode" | "tool_calls" | "note" | "language"> & { planId?: number };
}

const SUGGESTIONS: Record<Lang, string[]> = {
  en: [
    "We have 30 patients waiting, 5 beds free, 2 doctors unavailable. What should we do?",
    "Which beds will free up in the next 4 hours?",
    "Who is on shift and which wards are short of nurses?",
    "How are the beds looking in Medicine?",
  ],
  hi: [
    "30 मरीज़ इंतज़ार कर रहे हैं, 5 बेड खाली हैं, दो डॉक्टर उपलब्ध नहीं हैं। क्या करें?",
    "अगले 4 घंटों में कौन से बेड खाली होंगे?",
    "शिफ़्ट पर कौन है, किस वार्ड में नर्स कम हैं?",
  ],
};

const MODE_LABEL: Record<ChatReply["mode"], { en: string; hi: string; cls: string }> = {
  llm: { en: "AI answer", hi: "AI उत्तर", cls: "bg-indigo-50 text-indigo-800" },
  llm_recording: { en: "AI (recorded)", hi: "AI (रिकॉर्डेड)", cls: "bg-indigo-50 text-indigo-800" },
  rules: { en: "Built-in rules", hi: "नियम-आधारित", cls: "bg-slate-100 text-slate-700" },
};

export function ChatPanel({ lang, onPlan }: { lang: Lang; onPlan: (plan: Plan) => void }) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    // Block body on purpose: newer browsers return a Promise from scrollIntoView,
    // and React would treat a returned value as the effect's cleanup function.
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, busy]);

  async function send(text: string) {
    const message = text.trim();
    if (!message || busy) return;
    const history = messages.map(({ role, content }) => ({ role, content }));
    setMessages((m) => [...m, { role: "user", content: message }]);
    setInput("");
    setBusy(true);
    setError(null);
    try {
      const reply = await planApi.chat(message, history, null);
      setMessages((m) => [...m, {
        role: "assistant", content: reply.reply,
        meta: { mode: reply.mode, tool_calls: reply.tool_calls, note: reply.note, language: reply.language,
                planId: reply.plan?.id },
      }]);
      if (reply.plan) onPlan(reply.plan);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The copilot could not be reached.");
    } finally {
      setBusy(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    void send(input);
  }

  const hi = lang === "hi";
  return (
    <section aria-labelledby="chat-title" className="flex h-[calc(100vh-7rem)] min-h-[32rem] flex-col rounded-2xl border border-slate-200 bg-white shadow-sm">
      <header className="border-b border-slate-100 px-4 py-3">
        <h2 id="chat-title" className="font-semibold">{hi ? "कोपायलट से पूछें" : "Ask the copilot"}</h2>
        <p className="text-xs text-slate-500">
          {hi ? "बेड, ED कतार, स्टाफ़ और योजनाओं के बारे में अंग्रेज़ी या हिंदी में पूछें।"
              : "Ask about beds, the ED queue, staffing or plans, in English or Hindi."}
        </p>
      </header>

      <div className="flex-1 space-y-3 overflow-y-auto px-4 py-3" aria-live="polite">
        {messages.length === 0 && (
          <div className="space-y-2">
            <p className="text-xs font-medium text-slate-500">{hi ? "उदाहरण" : "Try"}</p>
            {[...SUGGESTIONS[lang], ...SUGGESTIONS[hi ? "en" : "hi"].slice(0, 1)].map((s) => (
              <button key={s} type="button" onClick={() => send(s)}
                className="block w-full rounded-xl border border-slate-200 px-3 py-2 text-left text-sm hover:border-teal hover:bg-teal/5">
                {s}
              </button>
            ))}
          </div>
        )}
        {messages.map((m, i) => (
          <div key={i} className={m.role === "user" ? "flex justify-end" : ""}>
            <div className={`max-w-[92%] rounded-2xl px-3 py-2 text-sm leading-relaxed ${
              m.role === "user" ? "bg-teal text-white" : "bg-slate-50 text-ink"}`}>
              <p className="whitespace-pre-wrap">{m.content}</p>
              {m.meta && (
                <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className={`rounded-full px-2 py-0.5 font-medium ${MODE_LABEL[m.meta.mode].cls}`}>
                    {MODE_LABEL[m.meta.mode][hi ? "hi" : "en"]}
                  </span>
                  {m.meta.tool_calls.map((c, j) => (
                    <span key={j} className="rounded-full border border-slate-200 bg-white px-2 py-0.5 text-slate-600"
                      title={Object.keys(c.arguments).length ? JSON.stringify(c.arguments) : undefined}>
                      ✓ {TOOL_LABELS[c.name]?.[hi ? "hi" : "en"] ?? c.name}
                    </span>
                  ))}
                  {m.meta.planId && <span className="font-medium text-teal">→ {hi ? "योजना" : "Plan"} #{m.meta.planId}</span>}
                </div>
              )}
              {m.meta?.note && <p className="mt-1 text-[11px] text-amber-800">{m.meta.note}</p>}
            </div>
          </div>
        ))}
        {busy && <p className="text-sm text-slate-500">{hi ? "देख रहे हैं…" : "Checking beds, queue and staff…"}</p>}
        <div ref={endRef} />
      </div>

      {error && <p role="alert" className="mx-4 mb-2 rounded-lg bg-red-50 p-2 text-sm text-red-800">{error}</p>}
      <form onSubmit={submit} className="flex gap-2 border-t border-slate-100 p-3">
        <label htmlFor="chat-input" className="sr-only">{hi ? "संदेश" : "Message"}</label>
        <textarea id="chat-input" rows={2} value={input} onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(input); } }}
          placeholder={hi ? "जैसे: 20 मरीज़ इंतज़ार में हैं, क्या करें?" : "e.g. 20 patients waiting and 3 beds free. What should we do?"}
          className="min-h-[2.75rem] flex-1 resize-none rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-teal focus:outline-none focus:ring-2 focus:ring-teal/30" />
        <button type="submit" disabled={busy || !input.trim()}
          className="self-end rounded-xl bg-teal px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
          {hi ? "भेजें" : "Send"}
        </button>
      </form>
    </section>
  );
}
