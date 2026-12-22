import { useRef } from "react";

/** Parses a user-typed amount ("1 250,50" or "1250.5") into minor units; null when invalid or not positive. */
export function parseAmount(text: string): number | null {
  const minor = parseNonNegative(text);
  return minor === null || minor === 0 ? null : minor;
}

export function parseNonNegative(text: string): number | null {
  const norm = text.replace(/\s/g, "").replace(",", ".");
  if (!/^\d+(\.\d{1,2})?$/.test(norm)) return null;
  const [whole, fraction = ""] = norm.split(".");
  const minor = Number(`${whole}${fraction.padEnd(2, "0")}`);
  return Number.isSafeInteger(minor) ? minor : null;
}

/** Like parseAmount, but keeps a leading minus sign; null when invalid or zero. */
export function parseSigned(text: string): number | null {
  const t = text.trim();
  const neg = t.startsWith("-");
  const v = parseNonNegative(neg ? t.slice(1) : t);
  return v === null || v === 0 ? null : neg ? -v : v;
}

export const toInput = (minor: number) => (minor / 100).toFixed(2);

/**
 * One Idempotency-Key per distinct request body: a retry of the same body reuses it,
 * an edited body gets a new one (the server rejects a reused key with another body).
 */
export function useIdempotencyKey(prefix: string) {
  const ref = useRef<{ body: string; key: string } | null>(null);
  return (body: unknown) => {
    const json = JSON.stringify(body);
    if (ref.current?.body !== json) ref.current = { body: json, key: `${prefix}-${crypto.randomUUID()}` };
    return ref.current.key;
  };
}
