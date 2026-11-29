import type {
  BedStatus,
  BoardResponse,
  CurrentUser,
  EdWaitingResponse,
  ForecastResponse,
  HospitalListItem,
} from "./types";

/** The API runs on port 8000 of the same machine that served this page, so the app works from
 *  this computer (localhost) and from phones/tablets on the hospital Wi-Fi (http://<server-ip>:3000).
 *  Set NEXT_PUBLIC_API_URL only when the API lives somewhere else. */
function resolveApiUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_URL;
  if (configured) return configured.replace(/\/$/, "");
  if (typeof window !== "undefined") {
    // Opened on :3000 (this computer or the hospital Wi-Fi): call the API on :8000 directly.
    // Opened anywhere else (e.g. a Cloudflare Tunnel https address): same origin, proxied by the web app.
    if (window.location.port === "3000") return `${window.location.protocol}//${window.location.hostname}:8000`;
    return window.location.origin;
  }
  return "http://localhost:8000";
}

export const API_URL = resolveApiUrl();
const TOKEN_KEY = "flowpilot.token";

export interface QuickRole { role: string; label: string; name: string; hint: string }
export interface DummyAccount extends QuickRole { email: string; password: string }

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export const tokenStore = {
  get: () => (typeof window === "undefined" ? null : window.sessionStorage.getItem(TOKEN_KEY)),
  set: (token: string) => window.sessionStorage.setItem(TOKEN_KEY, token),
  clear: () => window.sessionStorage.removeItem(TOKEN_KEY),
};

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = tokenStore.get();
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(`${API_URL}/api/v1${path}`, { ...init, headers, cache: "no-store" });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* keep status text */
    }
    if (response.status === 403 && detail === "Change your temporary password first" && typeof window !== "undefined"
        && window.location.pathname !== "/account") {
      window.location.href = "/account";
    }
    throw new ApiError(response.status, detail);
  }
  return response.json() as Promise<T>;
}

const withHospital = (path: string, hospitalId: number | null) =>
  hospitalId == null ? path : `${path}${path.includes("?") ? "&" : "?"}hospital_id=${hospitalId}`;

export const api = {
  async login(email: string, password: string): Promise<{ token: string; mustChange: boolean }> {
    const body = new URLSearchParams({ username: email, password });
    const r = await request<{ access_token: string; must_change_password: boolean }>("/auth/token", {
      method: "POST",
      body,
    });
    return { token: r.access_token, mustChange: r.must_change_password };
  },
  async changePassword(currentPassword: string, newPassword: string): Promise<string> {
    const r = await request<{ access_token: string }>("/auth/password", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    });
    return r.access_token;
  },
  me: () => request<CurrentUser>("/auth/me"),
  signInOptions: () => request<{ quick_signin: boolean; roles: QuickRole[]; dummy_accounts: DummyAccount[] }>("/auth/options"),
  async quickSignIn(role: string): Promise<string> {
    const r = await request<{ access_token: string }>("/auth/quick", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ role }),
    });
    return r.access_token;
  },
  hospitals: () => request<HospitalListItem[]>("/hospitals"),
  beds: (hospitalId: number | null) => request<BoardResponse>(withHospital("/beds", hospitalId)),
  forecast: (hospitalId: number | null) =>
    request<ForecastResponse>(withHospital("/beds/forecast", hospitalId)),
  edWaiting: (hospitalId: number | null) =>
    request<EdWaitingResponse>(withHospital("/beds/ed-waiting", hospitalId)),
  setStatus: (bedId: number, status: BedStatus, note?: string) =>
    request<{ bed: { id: number; status: BedStatus } }>(`/beds/${bedId}/status`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status, note }),
    }),
};

export function liveUrl(hospitalId: number | null): string {
  const token = tokenStore.get() ?? "";
  const base = API_URL.replace(/^http/, "ws");
  const params = new URLSearchParams({ token });
  if (hospitalId != null) params.set("hospital_id", String(hospitalId));
  return `${base}/api/v1/beds/live?${params}`;
}

export const UPDATE_ROLES = ["nurse", "bed_manager", "medical_superintendent", "admin"];

const IST = "Asia/Kolkata";
export function formatClock(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: IST });
}
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-IN", {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: IST,
  });
}
export function formatMinutes(minutes: number): string {
  if (minutes < 60) return `${minutes}m`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m ? `${h}h ${m}m` : `${h}h`;
}
