"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, api, liveUrl } from "./api";
import type {
  BedStatus,
  BoardResponse,
  EdWaitingResponse,
  ForecastResponse,
  LiveEvent,
  LiveMessage,
} from "./types";

export type LiveState = "connecting" | "live" | "reconnecting" | "offline";

const REFRESH_EVERY_MS = 3000; // at most one full refetch per 3 s while events stream in

export function useBedData(hospitalId: number | null, onUnauthorized: () => void) {
  const [board, setBoard] = useState<BoardResponse | null>(null);
  const [forecast, setForecast] = useState<ForecastResponse | null>(null);
  const [ed, setEd] = useState<EdWaitingResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [live, setLive] = useState<LiveState>("connecting");
  const [recent, setRecent] = useState<LiveEvent[]>([]);

  const lastRefresh = useRef(0);
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);
  const unauthorized = useRef(onUnauthorized);
  unauthorized.current = onUnauthorized;

  const refresh = useCallback(async () => {
    lastRefresh.current = Date.now();
    try {
      const [b, f, e] = await Promise.all([
        api.beds(hospitalId),
        api.forecast(hospitalId),
        api.edWaiting(hospitalId),
      ]);
      setBoard(b);
      setForecast(f);
      setEd(e);
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) unauthorized.current();
      else setError(err instanceof Error ? err.message : "Could not load bed data");
    }
  }, [hospitalId]);

  const scheduleRefresh = useCallback(() => {
    if (pending.current) return;
    const wait = Math.max(0, REFRESH_EVERY_MS - (Date.now() - lastRefresh.current));
    pending.current = setTimeout(() => {
      pending.current = null;
      void refresh();
    }, wait);
  }, [refresh]);

  // Apply bed colour changes immediately; everything else arrives with the refetch.
  const applyEvents = useCallback((events: LiveEvent[]) => {
    const changes = new Map<number, BedStatus>();
    for (const ev of events) {
      if (ev.type === "bed.status_changed" && typeof ev.payload.bed_id === "number") {
        changes.set(ev.payload.bed_id, ev.payload.new as BedStatus);
      }
    }
    if (changes.size) {
      setBoard((prev) =>
        prev && {
          ...prev,
          wards: prev.wards.map((w) => ({
            ...w,
            beds: w.beds.map((b) => (changes.has(b.id) ? { ...b, status: changes.get(b.id)! } : b)),
          })),
        },
      );
    }
    const interesting = events.filter((e) => e.type !== "sim.metrics_snapshot");
    if (interesting.length) setRecent((prev) => [...interesting.reverse(), ...prev].slice(0, 30));
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    let socket: WebSocket | null = null;
    let retry: ReturnType<typeof setTimeout> | null = null;
    let attempts = 0;
    let closed = false;

    const connect = () => {
      setLive(attempts === 0 ? "connecting" : "reconnecting");
      socket = new WebSocket(liveUrl(hospitalId));
      socket.onopen = () => {
        attempts = 0;
        setLive("live");
      };
      socket.onmessage = (msg) => {
        const data = JSON.parse(msg.data) as LiveMessage;
        if (data.type === "events") {
          applyEvents(data.events);
          scheduleRefresh();
        } else if (data.type === "resync") {
          void refresh();
        }
      };
      socket.onclose = (ev) => {
        if (closed) return;
        if (ev.code === 4401) {
          unauthorized.current();
          return;
        }
        attempts += 1;
        setLive(attempts > 5 ? "offline" : "reconnecting");
        retry = setTimeout(connect, Math.min(15000, 1000 * 2 ** Math.min(attempts, 4)));
      };
    };
    connect();
    return () => {
      closed = true;
      if (retry) clearTimeout(retry);
      if (pending.current) clearTimeout(pending.current);
      pending.current = null;
      socket?.close();
    };
  }, [hospitalId, applyEvents, scheduleRefresh, refresh]);

  return { board, forecast, ed, error, live, recent, refresh };
}
