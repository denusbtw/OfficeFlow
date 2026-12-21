/**
 * Fetch wrapper for the platform API and the AI service (same origin).
 *
 * - The session is an HttpOnly cookie; this code never sees it.
 * - Unsafe methods echo the readable CSRF cookie in X-CSRF-Token.
 * - The active organization travels in X-Organization-Id.
 * - Errors arrive as {"error": {code, message, details}} and become ApiError.
 */

export const CSRF_COOKIE = "of_csrf";
const ORG_KEY = "officeflow.org";
const SAFE = new Set(["GET", "HEAD", "OPTIONS"]);

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
  ) {
    super(message);
  }
}

let currentOrg: string | null = typeof localStorage !== "undefined" ? localStorage.getItem(ORG_KEY) : null;
const listeners = new Set<(e: ApiError) => void>();

export function setOrganization(id: string | null) {
  currentOrg = id;
  if (id) localStorage.setItem(ORG_KEY, id);
  else localStorage.removeItem(ORG_KEY);
}

export function getOrganization() {
  return currentOrg;
}

/** Called for every 401, so the app can show the session-expired state. */
export function onUnauthenticated(fn: (e: ApiError) => void) {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

function readCookie(name: string): string | null {
  const m = document.cookie.split("; ").find((c) => c.startsWith(`${name}=`));
  return m ? decodeURIComponent(m.slice(name.length + 1)) : null;
}

export interface RequestOptions {
  body?: unknown;
  form?: FormData;
  query?: Record<string, string | number | boolean | null | undefined>;
  headers?: Record<string, string>;
  org?: boolean;
  signal?: AbortSignal;
}

export async function api<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
  const url = new URL(`/api/v1/${path.replace(/^\//, "")}`, window.location.origin);
  for (const [k, v] of Object.entries(opts.query ?? {})) {
    if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  }
  const headers: Record<string, string> = { Accept: "application/json", ...opts.headers };
  if (!SAFE.has(method)) {
    const csrf = readCookie(CSRF_COOKIE);
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }
  if (opts.org !== false && currentOrg) headers["X-Organization-Id"] = currentOrg;
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  let res: Response;
  try {
    res = await fetch(url, { method, headers, body, credentials: "same-origin", signal: opts.signal });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "network_error", "Network error: the server could not be reached.");
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string; details?: unknown } })?.error;
    const e = new ApiError(res.status, err?.code ?? "error", err?.message ?? res.statusText, err?.details);
    if (res.status === 401) listeners.forEach((fn) => fn(e));
    throw e;
  }
  return data as T;
}

export const get = <T>(path: string, query?: RequestOptions["query"], opts?: RequestOptions) =>
  api<T>("GET", path, { ...opts, query });
export const post = <T>(path: string, body?: unknown, opts?: RequestOptions) =>
  api<T>("POST", path, { ...opts, body });
export const patch = <T>(path: string, body?: unknown, opts?: RequestOptions) =>
  api<T>("PATCH", path, { ...opts, body });
export const put = <T>(path: string, body?: unknown, opts?: RequestOptions) =>
  api<T>("PUT", path, { ...opts, body });
export const del = <T>(path: string, opts?: RequestOptions) => api<T>("DELETE", path, opts);

/** Authenticated blob download (CSV, ICS, etc.) using session cookies and X-Organization-Id. */
export async function downloadFile(path: string, filename: string, query?: RequestOptions["query"]): Promise<void> {
  const url = new URL(`/api/v1/${path.replace(/^\//, "")}`, window.location.origin);
  for (const [k, v] of Object.entries(query ?? {})) {
    if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  }
  const headers: Record<string, string> = {};
  if (currentOrg) headers["X-Organization-Id"] = currentOrg;
  let res: Response;
  try {
    res = await fetch(url, { method: "GET", headers, credentials: "same-origin" });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "network_error", "Network error: the server could not be reached.");
  }
  if (!res.ok) {
    const text = await res.text();
    let err: { code?: string; message?: string; details?: unknown } | undefined;
    try {
      err = (JSON.parse(text) as { error?: { code?: string; message?: string; details?: unknown } })?.error;
    } catch {
      err = undefined;
    }
    const e = new ApiError(res.status, err?.code ?? "error", err?.message ?? res.statusText, err?.details);
    if (res.status === 401) listeners.forEach((fn) => fn(e));
    throw e;
  }
  const blob = await res.blob();
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = objUrl;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(objUrl);
}

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === "validation_error" && Array.isArray(e.details)) {
      const first = e.details[0] as { loc?: unknown[]; msg?: string };
      return `${e.message}: ${first?.loc?.slice(1).join(".") ?? ""} ${first?.msg ?? ""}`.trim();
    }
    return e.message;
  }
  return e instanceof Error ? e.message : String(e);
}
