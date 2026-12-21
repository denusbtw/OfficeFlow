import { ApiError } from "../api/client";
import { getLocale, hasKey, translate, type Locale } from "./core";

/** Label for a server enum or status value; unknown values are humanized. */
export function enumLabel(value: string, locale: Locale = getLocale()) {
  const key = `enum.${value.toUpperCase()}`;
  return hasKey(key) ? translate(locale, key) : value.replaceAll("_", " ").toLowerCase();
}

export function roleLabel(role: string, locale: Locale = getLocale()) {
  const key = `role.${role}`;
  return hasKey(key) ? translate(locale, key) : role.replaceAll("_", " ");
}

/**
 * User-facing text for any thrown value. English keeps the server's message (it is the most
 * specific); other languages translate the error code and fall back to the server's message.
 */
export function apiErrorMessage(e: unknown, locale: Locale = getLocale()): string {
  if (!(e instanceof ApiError)) return e instanceof Error ? e.message : String(e);
  const key = `error.${e.code}`;
  const base = locale !== "en" && hasKey(key) ? translate(locale, key) : e.message || translate(locale, "error.error");
  if (e.code === "validation_error" && Array.isArray(e.details)) {
    const first = e.details[0] as { loc?: unknown[]; msg?: string };
    return `${base}: ${first?.loc?.slice(1).join(".") ?? ""} ${first?.msg ?? ""}`.trim();
  }
  return base;
}
