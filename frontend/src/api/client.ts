import type { RunDetail, RunInput, RunList } from "../types";
import { load, save } from "../lib/storage";

// Empty in dev (Vite proxies /api). On Vercel set VITE_API_BASE=https://<service>.onrender.com
const BASE = ((import.meta.env.VITE_API_BASE as string | undefined) ?? "").replace(/\/+$/, "");
const TOKEN_KEY = "signaltrace.accessToken";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message);
  }
}

export const token = {
  get: () => load(TOKEN_KEY),
  set: (t: string) => save(TOKEN_KEY, t),
};

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const t = token.get();
  if (t) headers["X-Access-Token"] = t;
  const res = await fetch(`${BASE}${path}`, { ...init, headers: { ...headers, ...(init?.headers as Record<string, string>) } });
  if (!res.ok) {
    let code = "HTTP_ERROR";
    let detail = res.statusText;
    try {
      const j = await res.json();
      code = j.code ?? code;
      detail = typeof j.detail === "string" ? j.detail : j.detail?.map?.((d: { msg: string; loc: string[] }) => `${d.loc.slice(-1)[0]}: ${d.msg}`).join("; ") ?? detail;
    } catch {
      /* non-JSON */
    }
    throw new ApiError(res.status, code, detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  createRun: (body: RunInput) => req<{ run_id: string; status: string; stream_url: string }>("/api/runs", { method: "POST", body: JSON.stringify(body) }),
  listRuns: (limit = 50) => req<RunList>(`/api/runs?limit=${limit}`),
  getRun: (id: string) => req<RunDetail>(`/api/runs/${id}`),
  resolve: (id: string, candidate_id: string) => req<{ status: string }>(`/api/runs/${id}/resolve`, { method: "POST", body: JSON.stringify({ candidate_id }) }),
  retry: (id: string) => req<{ status: string; resume_at: string }>(`/api/runs/${id}/retry`, { method: "POST" }),
  streamUrl: (id: string, afterSeq: number) => {
    const t = token.get();
    return `${BASE}/api/runs/${id}/stream?after_seq=${afterSeq}${t ? `&token=${encodeURIComponent(t)}` : ""}`;
  },
};
