"use client";

import { useEffect } from "react";

/** Registers the app-shell service worker (production builds; secure origins such as localhost or HTTPS). */
export function ServiceWorker() {
  useEffect(() => {
    if (process.env.NODE_ENV !== "production" || !("serviceWorker" in navigator) || !window.isSecureContext) return;
    navigator.serviceWorker.register("/sw.js").catch(() => undefined);
  }, []);
  return null;
}
