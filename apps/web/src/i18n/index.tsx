import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { getLocale, setActiveLocale, translate, translateCount, type Locale, type PluralKey, type Vars } from "./core";
import type { MessageKey } from "./en";

export * from "./core";
export * from "./format";
export * from "./labels";
export type { MessageKey } from "./en";

interface I18n {
  locale: Locale;
  setLocale: (l: Locale) => void;
  /** Applies an organization default; a language the person chose earlier always wins. */
  setDefaultLocale: (l: string | null | undefined) => void;
  t: (key: MessageKey, vars?: Vars) => string;
  /** Plural-aware: `plural("count.items", 3)`. */
  plural: (key: PluralKey, count: number, vars?: Vars) => string;
}

const Ctx = createContext<I18n | null>(null);
const KEY = "officeflow.locale";
const isLocale = (v: unknown): v is Locale => v === "en" || v === "uk";

/** The language the person picked in this browser, if any. */
export function chosenLocale(): Locale | null {
  const v = localStorage.getItem(KEY);
  return isLocale(v) ? v : null;
}

/** Stored choice, then the Telegram client's language, then the browser's. */
function detectLocale(): Locale {
  const tg = (window as { Telegram?: { WebApp?: { initDataUnsafe?: { user?: { language_code?: string } } } } })
    .Telegram?.WebApp?.initDataUnsafe?.user?.language_code;
  const hint = tg ?? navigator.language;
  return chosenLocale() ?? (hint?.toLowerCase().startsWith("uk") ? "uk" : "en");
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(() => {
    const l = detectLocale();
    setActiveLocale(l);
    return l;
  });
  // Non-React helpers (error messages) read the active locale.
  if (getLocale() !== locale) setActiveLocale(locale);
  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);
  const setLocale = useCallback((l: Locale) => {
    localStorage.setItem(KEY, l);
    setActiveLocale(l);
    setLocaleState(l);
  }, []);
  const setDefaultLocale = useCallback((l: string | null | undefined) => {
    if (isLocale(l) && !chosenLocale()) setLocaleState(l);
  }, []);
  const value = useMemo<I18n>(() => ({
    locale, setLocale, setDefaultLocale,
    t: (k, v) => translate(locale, k, v),
    plural: (k, n, v) => translateCount(locale, k, n, v),
  }), [locale, setLocale, setDefaultLocale]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useI18n(): I18n {
  const v = useContext(Ctx);
  if (!v) throw new Error("I18nProvider missing");
  return v;
}
