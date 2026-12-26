/**
 * Fetch wrapper for the platform API and the AI service (same origin).
 *
 * - The session is an HttpOnly cookie; this code never sees it.
 * - Unsafe methods echo the readable CSRF cookie in X-CSRF-Token.
 * - The active organization travels in X-Organization-Id.
 * - Errors arrive as {"error": {code, message, details}} and become ApiError.
 */

import { apiErrorMessage } from "../i18n/labels";
import { ApiError } from "./error";

const CSRF_COOKIE = "of_csrf";
const ORG_KEY = "officeflow.org";
const SAFE = new Set(["GET", "HEAD", "OPTIONS"]);

export { ApiError };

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

/** Sends an authenticated request and returns the successful response; every failure becomes an ApiError. */
export async function request(method: string, path: string, opts: RequestOptions = {}): Promise<Response> {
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
  if (res.ok) return res;
  const err = ((await readBody(res)) as { error?: { code?: string; message?: string; details?: unknown } } | null)?.error;
  const e = new ApiError(res.status, err?.code ?? "error", err?.message ?? res.statusText, err?.details);
  if (res.status === 401) listeners.forEach((fn) => fn(e));
  throw e;
}

/** Parsed JSON, the plain text of any other body, or null for an empty one. */
async function readBody(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export async function api<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
  const res = await request(method, path, opts);
  return (res.status === 204 ? undefined : await readBody(res)) as T;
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

/** Saves an authenticated download (CSV, ICS) as a file. */
export async function downloadFile(path: string, filename: string, query?: RequestOptions["query"]): Promise<void> {
  const res = await request("GET", path, { query, headers: { Accept: "*/*" } });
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

/** Localized text for a thrown value (see i18n/labels). */
export function errorMessage(e: unknown): string {
  return apiErrorMessage(e);
}
