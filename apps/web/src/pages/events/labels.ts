import { intlLocale, type Locale, type MessageKey } from "../../i18n";

export type Cap = "rsvp" | "booking" | "food" | "finance";

export const CAP_LABEL: Record<Cap, MessageKey> = {
  rsvp: "events.capRsvp", booking: "events.capBooking", food: "events.capFood", finance: "events.capFinance",
};

/** Server numbering: 0 = Monday. */
export const WEEKDAYS = [0, 1, 2, 3, 4, 5, 6];

export function weekdayName(day: number, locale: Locale): string {
  // 2024-01-01 was a Monday.
  return new Intl.DateTimeFormat(intlLocale(locale), { weekday: "short", timeZone: "UTC" })
    .format(new Date(Date.UTC(2024, 0, 1 + day)));
}
