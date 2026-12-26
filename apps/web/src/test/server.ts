/**
 * A tiny fetch mock: routes are "METHOD /path" with :params, answers are JSON bodies or
 * { status, body }. Every request is recorded so tests can assert what the UI sent.
 */
import { vi } from "vitest";

export interface Call { method: string; path: string; query: URLSearchParams; headers: Record<string, string>; body: unknown }
type Answer = unknown | { status: number; body?: unknown };
type Handler = (call: Call, params: Record<string, string>) => Answer;

export interface MockServer {
  calls: Call[];
  on: (route: string, answer: Answer | Handler) => MockServer;
  called: (method: string, path: string | RegExp) => Call[];
}

function isStatus(a: unknown): a is { status: number; body?: unknown } {
  return typeof a === "object" && a !== null && "status" in a && typeof (a as { status: unknown }).status === "number"
    && Object.keys(a).every((k) => k === "status" || k === "body");
}

export function error(status: number, code: string, message = code) {
  return { status, body: { error: { code, message, details: null, correlation_id: "test" } } };
}

export function mockServer(): MockServer {
  const routes: { method: string; re: RegExp; keys: string[]; answer: Answer | Handler }[] = [];
  const calls: Call[] = [];
  const server: MockServer = {
    calls,
    on(route, answer) {
      const [method, path] = route.split(" ");
      const keys: string[] = [];
      const re = new RegExp(`^${path.replace(/:([a-z_]+)/g, (_, k) => { keys.push(k); return "([^/]+)"; })}$`);
      routes.unshift({ method, re, keys, answer }); // later registrations win
      return server;
    },
    called: (method, path) => calls.filter((c) => c.method === method && (typeof path === "string" ? c.path === path : path.test(c.path))),
  };
  vi.stubGlobal("fetch", vi.fn(async (input: URL | string, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://localhost");
    const method = (init.method ?? "GET").toUpperCase();
    const path = url.pathname.replace(/^\/api\/v1/, "");
    let body: unknown = init.body;
    if (typeof init.body === "string") body = JSON.parse(init.body);
    const call: Call = { method, path, query: url.searchParams, headers: (init.headers ?? {}) as Record<string, string>, body };
    calls.push(call);
    for (const r of routes) {
      const m = r.method === method ? r.re.exec(path) : null;
      if (!m) continue;
      const params = Object.fromEntries(r.keys.map((k, i) => [k, m[i + 1]]));
      const a = await (typeof r.answer === "function" ? (r.answer as Handler)(call, params) : r.answer);
      if (a instanceof Response) return a; // a stream
      const { status, body: out } = isStatus(a) ? a : { status: 200, body: a };
      return new Response(out === undefined ? null : JSON.stringify(out), { status, headers: { "Content-Type": "application/json" } });
    }
    return new Response(JSON.stringify({ error: { code: "not_found", message: `No mock for ${method} ${path}` } }), { status: 404 });
  }));
  return server;
}
