"use client";

import { FormEvent, Fragment, useCallback, useEffect, useRef, useState } from "react";

import { API_URL } from "../beds/_lib/api";

interface ChatMessage {
  id: number;
  direction: "in" | "out";
  text: string;
  kind: "text" | "token" | "queue" | "emergency";
  options: { value: string; label: string }[] | null;
  payload: Record<string, unknown> | null;
  at: string;
}

const KEY = "flowpilot.opd.chat";
const POLL_MS = 4000;

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(`${API_URL}/api/v1/opd${path}`, { ...init, cache: "no-store",
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) } });
  if (!r.ok) throw new Error(String(r.status));
  return r.json();
}

/** WhatsApp-style *bold* and line breaks, rendered without HTML injection. */
function Rich({ text }: { text: string }) {
  return (
    <>
      {text.split("\n").map((line, i) => (
        <Fragment key={i}>
          {i > 0 && <br />}
          {line.split(/(\*[^*]+\*)/g).map((part, j) =>
            part.startsWith("*") && part.endsWith("*") && part.length > 2
              ? <b key={j}>{part.slice(1, -1)}</b> : <Fragment key={j}>{part}</Fragment>)}
        </Fragment>
      ))}
    </>
  );
}

const time = (iso: string) => new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: true });

export default function OpdChatPage() {
  const [chatKey, setChatKey] = useState<string | null>(null);
  const [hospital, setHospital] = useState("Hospital OPD");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [offline, setOffline] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const lastId = useRef(0);

  const merge = useCallback((incoming: ChatMessage[]) => {
    if (!incoming.length) return;
    setMessages((prev) => {
      const seen = new Set(prev.map((m) => m.id));
      const fresh = incoming.filter((m) => !seen.has(m.id) && (seen.add(m.id), true));  // also de-dupe within the batch
      const next = [...prev, ...fresh].sort((a, b) => a.id - b.id);
      lastId.current = next.length ? next[next.length - 1].id : 0;
      return next;
    });
  }, []);

  const startNew = useCallback(async () => {
    const r = await call<{ chat_key: string; hospital: string; messages: ChatMessage[] }>("/chat", {
      method: "POST", body: JSON.stringify({}) });
    window.localStorage.setItem(KEY, r.chat_key);
    lastId.current = 0;
    setMessages([]);
    setChatKey(r.chat_key);
    setHospital(r.hospital);
    merge(r.messages);
  }, [merge]);

  useEffect(() => {
    const saved = window.localStorage.getItem(KEY);
    if (!saved) { startNew().catch(() => setOffline(true)); return; }
    call<{ hospital: string; messages: ChatMessage[] }>(`/chat/${saved}/messages`)
      .then((r) => { setChatKey(saved); setHospital(r.hospital); merge(r.messages); })
      .catch(() => startNew().catch(() => setOffline(true)));
  }, [merge, startNew]);

  useEffect(() => {
    if (!chatKey) return;
    const t = setInterval(() => {
      call<{ messages: ChatMessage[] }>(`/chat/${chatKey}/messages?after=${lastId.current}`)
        .then((r) => { setOffline(false); merge(r.messages); }).catch(() => setOffline(true));
    }, POLL_MS);
    return () => clearInterval(t);
  }, [chatKey, merge]);

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [messages.length, sending]);

  async function send(text: string) {
    const value = text.trim();
    if (!value || !chatKey || sending) return;
    setInput("");
    setSending(true);
    const optimistic: ChatMessage = { id: lastId.current + 0.5, direction: "in", text: value, kind: "text",
      options: null, payload: null, at: new Date().toISOString() };
    setMessages((m) => [...m, optimistic]);
    try {
      const r = await call<{ messages: ChatMessage[] }>(`/chat/${chatKey}/messages`, {
        method: "POST", body: JSON.stringify({ text: value }) });
      const fresh = await call<{ messages: ChatMessage[] }>(`/chat/${chatKey}/messages?after=${Math.floor(optimistic.id)}`);
      setMessages((m) => m.filter((x) => x !== optimistic));
      merge([...fresh.messages, ...r.messages]);
      setOffline(false);
    } catch {
      setOffline(true);
    } finally {
      setSending(false);
    }
  }

  function submit(e: FormEvent) { e.preventDefault(); void send(input); }

  const lastOut = [...messages].reverse().find((m) => m.direction === "out");
  const quick = lastOut && messages[messages.length - 1]?.id === lastOut.id ? lastOut.options : null;

  return (
    <main className="mx-auto flex h-[100dvh] max-w-md flex-col bg-[#efeae2] shadow-xl">
      <header className="flex items-center gap-3 bg-[#075e54] px-3 py-2.5 text-white">
        <div className="flex h-10 w-10 items-center justify-center rounded-full bg-white/90 font-bold text-[#075e54]">F</div>
        <div className="min-w-0 flex-1">
          <h1 className="truncate font-semibold leading-tight">{hospital}</h1>
          <p className="text-xs text-white/80">{offline ? "connecting…" : "OPD registration assistant · online"}</p>
        </div>
        <button type="button" onClick={() => startNew()} className="rounded-full px-2 py-1 text-xs text-white/90 hover:bg-white/10"
          aria-label="Start a new chat">New chat</button>
      </header>

      <div className="flex-1 space-y-1.5 overflow-y-auto px-3 py-3"
        style={{ backgroundImage: "radial-gradient(rgba(0,0,0,0.035) 1px, transparent 1px)", backgroundSize: "14px 14px" }}
        aria-live="polite">
        <p className="mx-auto mb-2 w-fit rounded-lg bg-[#fff5c4] px-3 py-1 text-center text-[11px] text-[#54656f] shadow-sm">
          🔒 Department suggestions are not medical advice. In an emergency go to Emergency or call 108.
        </p>
        {messages.map((m) => <Bubble key={m.id} m={m} />)}
        {sending && <div className="w-fit rounded-lg bg-white px-3 py-2 text-sm text-slate-400 shadow-sm">typing…</div>}
        <div ref={endRef} />
      </div>

      {quick && quick.length > 0 && (
        <div className="flex max-h-40 flex-wrap justify-center gap-2 overflow-y-auto px-3 pb-2">
          {quick.map((o) => (
            <button key={o.value} type="button" onClick={() => send(o.label)} disabled={sending}
              className="rounded-full border border-[#25d366]/40 bg-white px-3.5 py-1.5 text-sm font-medium text-[#075e54] shadow-sm active:bg-[#d9fdd3]">
              {o.label}
            </button>
          ))}
        </div>
      )}

      <form onSubmit={submit} className="flex items-center gap-2 bg-[#f0f2f5] px-2 py-2">
        <label htmlFor="msg" className="sr-only">Message</label>
        <input id="msg" value={input} onChange={(e) => setInput(e.target.value)} maxLength={500} autoComplete="off"
          placeholder="Message / संदेश लिखें" enterKeyHint="send"
          className="min-w-0 flex-1 rounded-full bg-white px-4 py-2.5 text-[15px] outline-none" />
        <button type="submit" disabled={!input.trim() || sending} aria-label="Send"
          className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-[#00a884] text-white disabled:opacity-50">
          <svg viewBox="0 0 24 24" className="h-5 w-5 fill-current" aria-hidden><path d="M2 21l21-9L2 3v7l15 2-15 2z" /></svg>
        </button>
      </form>
    </main>
  );
}

function Bubble({ m }: { m: ChatMessage }) {
  const mine = m.direction === "in"; // the patient's own message
  if (m.kind === "token" && m.payload) {
    const p = m.payload as { token_number: string; ahead: number; wait_low: number; wait_high: number };
    return (
      <div className="max-w-[85%] overflow-hidden rounded-lg bg-white shadow-sm">
        <div className="bg-[#00a884] px-3 py-3 text-center text-white">
          <p className="text-[11px] uppercase tracking-widest opacity-80">Token / टोकन</p>
          <p className="text-3xl font-extrabold tracking-wide">{p.token_number}</p>
        </div>
        <p className="px-3 py-2 text-[14.5px] leading-snug text-[#111b21]"><Rich text={m.text} /></p>
        <p className="px-3 pb-1.5 text-right text-[10px] text-[#667781]">{time(m.at)}</p>
      </div>
    );
  }
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <div className={`relative max-w-[85%] rounded-lg px-2.5 pb-1 pt-1.5 text-[14.5px] leading-snug text-[#111b21] shadow-sm ${
        mine ? "rounded-tr-none bg-[#d9fdd3]" : "rounded-tl-none bg-white"} ${m.kind === "emergency" ? "border-l-4 border-red-600 bg-red-50" : ""}`}>
        <p className="whitespace-pre-wrap break-words"><Rich text={m.text} /></p>
        {m.options && !mine && (
          <ul className="mt-1 text-[13px] text-[#54656f]">
            {m.options.map((o) => <li key={o.value}>{/^\d+$/.test(o.value) ? `${o.value}. ` : "• "}{o.label}</li>)}
          </ul>
        )}
        <p className="mt-0.5 text-right text-[10px] text-[#667781]">{time(m.at)}{mine && " ✓✓"}</p>
      </div>
    </div>
  );
}
