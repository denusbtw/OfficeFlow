import type { Module } from "../../api/types";
import { intlLocale, type Locale, type MessageKey } from "../../i18n";

export type Cap = "rsvp" | "booking" | "food" | "finance";

export const CAP_LABEL: Record<Cap, MessageKey> = {
  rsvp: "events.capRsvp", booking: "events.capBooking", food: "events.capFood", finance: "events.capFinance",
};

/** The organization's policy: every event needs approval, whatever its template says. */
export function approvalForAll(modules: Module[]): boolean {
  return modules.find((m) => m.id === "events")?.settings.require_approval_for_all === true;
}

/** Longest event or series occurrence the server accepts, in minutes. */
export const MAX_DURATION = 10080;

/** The server wants a full link for online and hybrid events. */
export const isWebLink = (url: string) => /^https?:\/\/[^\s/]+/i.test(url.trim());

/** Server numbering: 0 = Monday. */
export const WEEKDAYS = [0, 1, 2, 3, 4, 5, 6];

export function weekdayName(day: number, locale: Locale): string {
  // 2024-01-01 was a Monday.
  return new Intl.DateTimeFormat(intlLocale(locale), { weekday: "short", timeZone: "UTC" })
    .format(new Date(Date.UTC(2024, 0, 1 + day)));
}
