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

// ISO 4217, the same lists as the server's app/core/money.py.
const NO_MINOR_UNIT = new Set("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF".split(" "));
const THOUSANDTHS = new Set("BHD IQD JOD KWD LYD OMR TND".split(" "));

/** Digits after the decimal point: 2 for UAH, 0 for JPY, 3 for KWD. */
export function minorDigits(currency: string): number {
  if (NO_MINOR_UNIT.has(currency)) return 0;
  return THOUSANDTHS.has(currency) ? 3 : 2;
}

export function formatMoney(minor: number | null | undefined, currency: string, locale: Locale) {
  if (minor === null || minor === undefined) return "—";
  const digits = minorDigits(currency);
  return new Intl.NumberFormat(intlLocale(locale), { style: "currency", currency, minimumFractionDigits: digits, maximumFractionDigits: digits })
    .format(minor / 10 ** digits);
}
