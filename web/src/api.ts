// Thin client for the qa-agents REST API. The token is kept in sessionStorage (cleared with the tab), never in the URL.
export type Json = any; // eslint-disable-line @typescript-eslint/no-explicit-any

const KEY = "qa-agents-token";
export const getToken = () => sessionStorage.getItem(KEY) || "";
export const setToken = (t: string) => (t ? sessionStorage.setItem(KEY, t) : sessionStorage.removeItem(KEY));

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function api<T = Json>(path: string, init: RequestInit = {}): Promise<T> {
  const r = await fetch(`/api/v1${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}`, ...(init.headers || {}) },
  });
  const text = await r.text();
  const body = text ? (r.headers.get("content-type")?.includes("json") ? JSON.parse(text) : text) : null;
  if (!r.ok) throw new ApiError(r.status, (body && (body.detail || body)) || r.statusText);
  return body as T;
}

export const post = <T = Json>(path: string, body: unknown) => api<T>(path, { method: "POST", body: JSON.stringify(body) });

// Poll a background job until it finishes; returns the final record.
export async function waitJob(id: string, onUpdate?: (j: Json) => void): Promise<Json> {
  for (;;) {
    const j = await api(`/jobs/${id}`);
    onUpdate?.(j);
    if (!["queued", "running"].includes(j.status)) return j;
    await new Promise((res) => setTimeout(res, 1500));
  }
}
