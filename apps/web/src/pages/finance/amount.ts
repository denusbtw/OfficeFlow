import { useRef } from "react";
import { minorDigits } from "../../i18n";

/** Parses a user-typed amount ("1 250,50" or "1250.5") into minor units; null when invalid or not positive. */
export function parseAmount(text: string, currency: string): number | null {
  const minor = parseNonNegative(text, currency);
  return minor === null || minor === 0 ? null : minor;
}

export function parseNonNegative(text: string, currency: string): number | null {
  const match = /^(\d+)(?:\.(\d+))?$/.exec(text.replace(/\s/g, "").replace(",", "."));
  const digits = minorDigits(currency);
  const [, whole, fraction = ""] = match ?? [];
  if (!whole || fraction.length > digits) return null;
  const minor = Number(`${whole}${fraction.padEnd(digits, "0")}`);
  return Number.isSafeInteger(minor) ? minor : null;
}

/** Like parseAmount, but keeps a leading minus sign; null when invalid or zero. */
export function parseSigned(text: string, currency: string): number | null {
  const t = text.trim();
  const neg = t.startsWith("-");
  const v = parseNonNegative(neg ? t.slice(1) : t, currency);
  return v === null || v === 0 ? null : neg ? -v : v;
}

export function toInput(minor: number, currency: string): string {
  const digits = minorDigits(currency);
  return (minor / 10 ** digits).toFixed(digits);
}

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
