/**
 * Checks what the UI sent against the published API contracts: the path and method exist, and the
 * query and the JSON body hold only known fields with values the server accepts. A mock answers
 * anything, so without this check a test would pass on a request the server refuses.
 */
import { expect } from "vitest";
import aiText from "../../../../packages/api-contracts/ai-openapi.json?raw";
import platformText from "../../../../packages/api-contracts/openapi.json?raw";
import { mockServer, type Call, type MockServer } from "./server";

interface Schema {
  $ref?: string; anyOf?: Schema[]; oneOf?: Schema[]; allOf?: Schema[]; type?: string; format?: string; enum?: unknown[]; const?: unknown;
  properties?: Record<string, Schema>; required?: string[]; additionalProperties?: boolean | Schema; items?: Schema;
  pattern?: string; minLength?: number; maxLength?: number; minimum?: number; maximum?: number; minItems?: number; maxItems?: number;
}
interface Operation {
  parameters?: { name: string; in: string; required?: boolean; schema: Schema }[];
  requestBody?: { required?: boolean; content: Record<string, { schema: Schema }> };
}
interface Contract { paths: Record<string, Record<string, Operation>>; components: { schemas: Record<string, Schema> } }

const contracts = [JSON.parse(platformText), JSON.parse(aiText)] as Contract[];
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ZONED = /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)$/;
// A series starts at a wall time in its own time zone.
const LOCAL = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$/;
const DAY = /^\d{4}-\d\d-\d\d$/;
const FORMATS: Record<string, RegExp> = { uuid: UUID, "date-time": ZONED, date: DAY };

function typeOf(v: unknown): string {
  if (v === null) return "null";
  if (Array.isArray(v)) return "array";
  return Number.isInteger(v) ? "integer" : typeof v;
}

const outside = (n: number, min?: number, max?: number) => (min !== undefined && n < min) || (max !== undefined && n > max);

function textProblem(v: string, s: Schema): string | null {
  if (outside(v.length, s.minLength, s.maxLength)) return "length";
  if (s.pattern && !new RegExp(s.pattern).test(v)) return `pattern ${s.pattern}`;
  return s.format && FORMATS[s.format] && !FORMATS[s.format].test(v) ? s.format : null;
}

function problems(v: unknown, s: Schema, at: string, c: Contract): string[] {
  if (s.$ref) return problems(v, c.components.schemas[s.$ref.split("/").pop()!], at, c);
  if (s.allOf) return s.allOf.flatMap((x) => problems(v, x, at, c));
  const options = s.anyOf ?? s.oneOf;
  if (options) {
    const all = options.map((x) => problems(v, x, at, c));
    // Report the option of the right kind: "null is not a string" helps nobody.
    return all.find((x) => x.length === 0) ?? all.find((x) => !x[0].endsWith("is expected")) ?? all[0];
  }
  if (s.enum && !s.enum.includes(v)) return [`${at}: ${JSON.stringify(v)} is not one of ${s.enum.join(", ")}`];
  const type = typeOf(v);
  if (s.type && s.type !== type && !(s.type === "number" && type === "integer")) return [`${at}: ${s.type} is expected`];
  if (typeof v === "string") {
    const bad = at.endsWith(".start_local") && LOCAL.test(v) ? null : textProblem(v, s);
    return bad ? [`${at}: ${JSON.stringify(v)} breaks ${bad}`] : [];
  }
  if (typeof v === "number") return outside(v, s.minimum, s.maximum) ? [`${at}: ${v} is out of range`] : [];
  if (Array.isArray(v)) {
    const size = outside(v.length, s.minItems, s.maxItems) ? [`${at}: wrong number of items`] : [];
    return [...size, ...v.flatMap((x, i) => problems(x, s.items ?? {}, `${at}[${i}]`, c))];
  }
  return s.properties ? objectProblems(v as Record<string, unknown>, s, at, c) : [];
}

function objectProblems(v: Record<string, unknown>, s: Schema, at: string, c: Contract): string[] {
  const known = s.properties!;
  const missing = (s.required ?? []).filter((k) => v[k] === undefined).map((k) => `${at}.${k}: is required`);
  const rest = Object.entries(v).flatMap(([k, x]) => (known[k] ? problems(x, known[k], `${at}.${k}`, c)
    : s.additionalProperties ? [] : [`${at}.${k}: is unknown`]));
  return [...missing, ...rest];
}

function find(call: Call): { op: Operation; contract: Contract } | null {
  const parts = call.path.split("/");
  for (const contract of contracts) {
    // A fixed path such as /resources/availability wins over /resources/{resource_id}.
    const paths = Object.keys(contract.paths).sort((a, b) => a.split("{").length - b.split("{").length);
    for (const path of paths) {
      const own = path.replace(/^\/api\/v1/, "").split("/");
      const same = own.length === parts.length && own.every((x, i) => x.startsWith("{") || x === parts[i]);
      const op = contract.paths[path][call.method.toLowerCase()];
      if (same && op) return { op, contract };
    }
  }
  return null;
}

function queryProblems(call: Call, op: Operation, c: Contract): string[] {
  const known = (op.parameters ?? []).filter((p) => p.in === "query");
  const missing = known.filter((p) => p.required && !call.query.has(p.name)).map((p) => `?${p.name}: is required`);
  const given = [...call.query].flatMap(([name, text]) => {
    const p = known.find((x) => x.name === name);
    if (!p) return [`?${name}: is unknown`];
    const asText = problems(text, p.schema, `?${name}`, c);
    if (!asText.length) return [];
    try {
      return problems(JSON.parse(text), p.schema, `?${name}`, c).length ? asText : [];
    } catch {
      return p.schema.type === "array" ? [] : asText;
    }
  });
  return [...missing, ...given];
}

function bodyProblems(call: Call, op: Operation, c: Contract): string[] {
  const schema = op.requestBody?.content["application/json"]?.schema;
  if (call.body instanceof FormData) return op.requestBody?.content["multipart/form-data"] ? [] : ["body: a form is not expected"];
  if (call.body === undefined || call.body === null) return op.requestBody?.required ? ["body: is required"] : [];
  if (schema) return problems(call.body, schema, "body", c);
  return Object.keys(call.body).length ? ["body: is not expected"] : [];
}

export function contractProblems(call: Call): string[] {
  const found = find(call);
  if (!found) return [`${call.method} ${call.path}: no such operation`];
  return [...queryProblems(call, found.op, found.contract), ...bodyProblems(call, found.op, found.contract)]
    .map((x) => `${call.method} ${call.path} ${x}`);
}

const servers: MockServer[] = [];

/** A mock server whose requests `checkContract` compares with the contracts after the test. */
export function contractServer(): MockServer {
  const server = mockServer();
  servers.push(server);
  return server;
}

export function checkContract() {
  const calls = servers.splice(0).flatMap((s) => s.calls);
  expect([...new Set(calls.flatMap(contractProblems))]).toEqual([]);
}

/** A valid id for fixtures: the contracts want UUIDs. */
export const uuid = (n: number) => `10000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

export const page = <T>(items: T[], limit = 25, offset = 0) => ({ items, total: items.length, limit, offset });
