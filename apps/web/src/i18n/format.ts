import { intlLocale, type Locale } from "./core";

const valid = (iso: string) => !Number.isNaN(new Date(iso).getTime());

/** Dates are shown in the organization's time zone, not the browser's. */
export function formatDateTime(iso: string | null | undefined, tz: string, locale: Locale) {
  if (!iso || !valid(iso)) return "—";
  return new Intl.DateTimeFormat(intlLocale(locale), { timeZone: tz, dateStyle: "medium", timeStyle: "short" })
    .format(new Date(iso));
}

export function formatDate(iso: string | null | undefined, tz: string, locale: Locale) {
  if (!iso) return "—";
  const full = iso.length === 10 ? `${iso}T12:00:00Z` : iso;
  if (!valid(full)) return "—";
  return new Intl.DateTimeFormat(intlLocale(locale), { timeZone: tz, dateStyle: "medium" }).format(new Date(full));
}

export function formatTime(iso: string, tz: string, locale: Locale) {
  if (!valid(iso)) return "—";
  return new Intl.DateTimeFormat(intlLocale(locale), { timeZone: tz, timeStyle: "short" }).format(new Date(iso));
}

export function formatMoney(minor: number | null | undefined, currency: string, locale: Locale) {
  if (minor === null || minor === undefined) return "—";
  return new Intl.NumberFormat(intlLocale(locale), { style: "currency", currency }).format(minor / 100);
}
