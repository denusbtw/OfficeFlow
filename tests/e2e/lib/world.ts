import { type APIRequestContext, type Browser, type BrowserContext, type Page, expect, request } from "@playwright/test";

const BASE = process.env.E2E_BASE_URL ?? "http://localhost:5173";
const API = `${BASE}/api/v1`;
export const PASSWORD = "e2e correct horse battery staple";

let seq = 0;
export const uid = () => `${Date.now().toString(36)}${(seq++).toString(36)}${Math.random().toString(36).slice(2, 6)}`;

/** A time `days` from now at a fixed UTC hour (always in the future for days >= 1). */
export function daysFromNow(days: number, hhUtc: number, mm = 0): Date {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() + days);
  d.setUTCHours(hhUtc, mm, 0, 0);
  return d;
}
export const iso = (d: Date) => d.toISOString();

/** One user with an API session (cookie + CSRF) bound to an organization. */
export class Actor {
  csrf = "";
  userId = "";
  org = "";
  constructor(public api: APIRequestContext, public email: string, public name: string) {}

  static async signUp(name: string, tag = name.split(" ")[0].toLowerCase()): Promise<Actor> {
    const email = `${tag}-${uid()}@e2e.example.com`;
    const api = await request.newContext({ baseURL: `${API}/` });
    const s = await api.post("auth/signup", { data: { email, password: PASSWORD, full_name: name } });
    expect(s.status(), await s.text()).toBe(201);
    const a = new Actor(api, email, name);
    await a.login();
    return a;
  }

  async login() {
    const r = await this.api.post("auth/login", { data: { email: this.email, password: PASSWORD } });
    expect(r.status(), await r.text()).toBe(200);
    const body = await r.json();
    this.csrf = body.csrf_token;
    this.userId = body.user.id;
  }

  headers(org = true): Record<string, string> {
    const h: Record<string, string> = { "X-CSRF-Token": this.csrf };
    if (org && this.org) h["X-Organization-Id"] = this.org;
    return h;
  }

  /** Raw call; returns status and parsed body. */
  async call(method: string, path: string, data?: unknown, opts: { org?: boolean; params?: Record<string, string> } = {}) {
    const r = await this.api.fetch(path, { method, data, headers: this.headers(opts.org ?? true), params: opts.params });
    const text = await r.text();
    let body: any = null;
    try { body = text ? JSON.parse(text) : null; } catch { body = text; }
    return { status: r.status(), body };
  }

  /** Call that must succeed (2xx). */
  async ok(method: string, path: string, data?: unknown, opts: { org?: boolean; params?: Record<string, string> } = {}) {
    const r = await this.call(method, path, data, opts);
    expect(r.status, `${method} ${path} as ${this.name}: ${JSON.stringify(r.body).slice(0, 400)}`).toBeLessThan(300);
    return r.body;
  }
  get = (p: string, params?: Record<string, string>) => this.ok("GET", p, undefined, { params });
  post = (p: string, data?: unknown) => this.ok("POST", p, data);
}

export type Role = { role: string; department_id?: string | null };

/** A fresh organization with an owner and helpers to add people with roles. */
export class Org {
  people: Record<string, Actor> = {};
  departments: Record<string, string> = {};
  constructor(public owner: Actor, public id: string, public slug: string) {}

  static async create(label = "E2E"): Promise<Org> {
    const owner = await Actor.signUp("Olena Owner");
    const slug = `e2e-${uid()}`;
    const org = await owner.ok("POST", "organizations", { name: `${label} ${slug}`, slug, timezone: "Europe/Kyiv", currency: "UAH" }, { org: false });
    owner.org = org.id;
    const o = new Org(owner, org.id, slug);
    o.people.owner = owner;
    return o;
  }

  async department(name: string): Promise<string> {
    const d = await this.owner.post("departments", { name });
    this.departments[name] = d.id;
    return d.id;
  }

  async add(key: string, name: string, roles: Role[], department?: string): Promise<Actor> {
    const a = await Actor.signUp(name);
    const inv = await this.owner.post("organizations/current/invitations", {
      email: a.email,
      roles: roles.some((r) => r.role === "employee") ? roles : [...roles, { role: "employee" }],
      department_id: department ? this.departments[department] : null,
    });
    await a.ok("POST", "invitations/accept", { token: inv.token }, { org: false });
    a.org = this.id;
    this.people[key] = a;
    return a;
  }
}

/** Browser context signed in as `who`, with the organization preselected. */
export async function browserAs(browser: Browser, who: Actor): Promise<{ context: BrowserContext; page: Page }> {
  const context = await browser.newContext({ baseURL: BASE });
  const r = await context.request.post(`${API}/auth/login`, { data: { email: who.email, password: PASSWORD } });
  expect(r.status()).toBe(200);
  await context.addInitScript((org) => window.localStorage.setItem("officeflow.org", org), who.org);
  const page = await context.newPage();
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  (page as Page & { errors: string[] }).errors = errors;
  return { context, page };
}

/** Uncaught page errors collected by browserAs (console noise from expected 4xx is not included). */
export const pageErrors = (page: Page) => (page as Page & { errors?: string[] }).errors ?? [];

/** Poll an API read until the predicate holds (no fixed sleeps). */
export async function eventually<T>(read: () => Promise<T>, ok: (v: T) => boolean, timeoutMs = 60_000, what = "condition"): Promise<T> {
  const until = Date.now() + timeoutMs;
  let last: T = await read();
  while (!ok(last)) {
    if (Date.now() > until) throw new Error(`timed out waiting for ${what}; last value: ${JSON.stringify(last).slice(0, 500)}`);
    await new Promise((r) => setTimeout(r, 1000));
    last = await read();
  }
  return last;
}

/** Items of a list endpoint, whether it returns a page ({items}) or a plain array. */
export const items = (body: any): any[] => (Array.isArray(body) ? body : body.items);
