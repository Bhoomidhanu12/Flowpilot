"use client";

import { useEffect, useState } from "react";

interface InstallPrompt extends Event { prompt: () => Promise<void>; userChoice: Promise<{ outcome: string }> }

/** "Install app" when the browser allows it; otherwise a short how-to for phones and tablets. */
export function InstallButton() {
  const [prompt, setPrompt] = useState<InstallPrompt | null>(null);
  const [installed, setInstalled] = useState(false);
  const [help, setHelp] = useState(false);

  useEffect(() => {
    setInstalled(window.matchMedia("(display-mode: standalone)").matches);
    const onPrompt = (e: Event) => { e.preventDefault(); setPrompt(e as InstallPrompt); };
    const onInstalled = () => { setInstalled(true); setPrompt(null); };
    window.addEventListener("beforeinstallprompt", onPrompt);
    window.addEventListener("appinstalled", onInstalled);
    return () => { window.removeEventListener("beforeinstallprompt", onPrompt); window.removeEventListener("appinstalled", onInstalled); };
  }, []);

  if (installed) return <span className="rounded-full bg-emerald-50 px-3 py-1.5 text-sm font-medium text-emerald-800">Installed app</span>;
  return (
    <div className="relative">
      <button type="button" className="rounded-lg bg-teal px-3 py-1.5 text-sm font-semibold text-white"
        onClick={async () => { if (prompt) { await prompt.prompt(); setPrompt(null); } else setHelp((h) => !h); }}>
        Install app
      </button>
      {help && (
        <div role="dialog" aria-label="How to install" className="absolute right-0 z-10 mt-2 w-72 rounded-xl border border-slate-200 bg-white p-3 text-sm shadow-lg">
          <p className="font-semibold">Install FlowPilot</p>
          <ul className="mt-1 list-disc space-y-1 pl-4 text-slate-600">
            <li>Chrome / Edge on a computer: the install icon at the right of the address bar.</li>
            <li>Android: browser menu ⋮ → <i>Add to Home screen</i>.</li>
            <li>iPhone / iPad (Safari): Share → <i>Add to Home Screen</i>.</li>
          </ul>
        </div>
      )}
    </div>
  );
}
