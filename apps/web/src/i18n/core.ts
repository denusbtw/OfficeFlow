import { en, type MessageKey } from "./en";
import { uk } from "./uk";

export type Locale = "en" | "uk";
export type Vars = Record<string, string | number>;
/** Keys that have `.one`, `.few`, `.many` and `.other` forms. */
export type PluralKey = { [K in MessageKey]: K extends `${infer Base}.other` ? Base : never }[MessageKey];

const DICTS: Record<Locale, Record<MessageKey, string>> = { en, uk };
export const intlLocale = (l: Locale) => (l === "uk" ? "uk-UA" : "en-GB");

let active: Locale = "en";
export const getLocale = () => active;
export const setActiveLocale = (l: Locale) => {
  active = l;
};

export function translate(locale: Locale, key: MessageKey, vars?: Vars) {
  let s: string = DICTS[locale][key] ?? en[key] ?? key;
  for (const [k, v] of Object.entries(vars ?? {})) s = s.replaceAll(`{${k}}`, String(v));
  return s;
}

export function translateCount(locale: Locale, key: PluralKey, count: number, vars?: Vars) {
  const form = new Intl.PluralRules(intlLocale(locale)).select(count);
  const suffix = form === "one" || form === "few" || form === "many" ? form : "other";
  return translate(locale, `${key}.${suffix}` as MessageKey, { count: formatNumber(count, locale), ...vars });
}

export function formatNumber(n: number | null | undefined, locale: Locale, options?: Intl.NumberFormatOptions) {
  if (n === null || n === undefined) return "—";
  return new Intl.NumberFormat(intlLocale(locale), options).format(n);
}

export const hasKey = (key: string): key is MessageKey => key in en;
