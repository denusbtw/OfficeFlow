import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { en, type MessageKey } from "./en";
import { uk } from "./uk";

export type Locale = "en" | "uk";
const DICTS: Record<Locale, Record<MessageKey, string>> = { en, uk };
const KEY = "officeflow.locale";

interface I18n {
  locale: Locale;
  setLocale: (l: Locale) => void;
  t: (key: MessageKey, vars?: Record<string, string | number>) => string;
}

const Ctx = createContext<I18n | null>(null);

export function translate(locale: Locale, key: MessageKey, vars?: Record<string, string | number>) {
  let s = DICTS[locale][key] ?? en[key] ?? key;
  for (const [k, v] of Object.entries(vars ?? {})) s = s.replaceAll(`{${k}}`, String(v));
  return s;
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(
    () => (localStorage.getItem(KEY) as Locale | null) ?? "en",
  );
  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);
  const setLocale = useCallback((l: Locale) => {
    localStorage.setItem(KEY, l);
    document.documentElement.lang = l;
    setLocaleState(l);
  }, []);
  const t = useCallback<I18n["t"]>((k, v) => translate(locale, k, v), [locale]);
  const value = useMemo(() => ({ locale, setLocale, t }), [locale, setLocale, t]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useI18n(): I18n {
  const v = useContext(Ctx);
  if (!v) throw new Error("I18nProvider missing");
  return v;
}

const intlLocale = (l: Locale) => (l === "uk" ? "uk-UA" : "en-GB");

/** Dates are shown in the organization's time zone, not the browser's. */
export function formatDateTime(iso: string | null | undefined, tz: string, locale: Locale) {
  if (!iso) return "—";
  return new Intl.DateTimeFormat(intlLocale(locale), {
    timeZone: tz, dateStyle: "medium", timeStyle: "short",
  }).format(new Date(iso));
}

export function formatDate(iso: string | null | undefined, tz: string, locale: Locale) {
  if (!iso) return "—";
  return new Intl.DateTimeFormat(intlLocale(locale), { timeZone: tz, dateStyle: "medium" }).format(
    new Date(iso.length === 10 ? `${iso}T12:00:00Z` : iso),
  );
}

export function formatTime(iso: string, tz: string, locale: Locale) {
  return new Intl.DateTimeFormat(intlLocale(locale), { timeZone: tz, timeStyle: "short" }).format(
    new Date(iso),
  );
}

export function formatMoney(minor: number | null | undefined, currency: string, locale: Locale) {
  if (minor === null || minor === undefined) return "—";
  return new Intl.NumberFormat(intlLocale(locale), { style: "currency", currency }).format(minor / 100);
}
