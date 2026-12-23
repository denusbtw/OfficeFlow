import type { Locale } from "../i18n/core";

/** Plugins ship their own labels; English is required, Ukrainian is optional. */
export function manifestLabel(item: { label: string; label_uk?: string | null }, locale: Locale): string {
  return locale === "uk" && item.label_uk ? item.label_uk : item.label;
}
