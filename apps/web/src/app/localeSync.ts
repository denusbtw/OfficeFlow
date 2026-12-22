import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { get, patch } from "../api/client";
import type { Preferences } from "../api/types";
import { chosenLocale, useI18n } from "../i18n";

/**
 * Notifications and e-mails are written on the server, so it has to know the language
 * the person picked here. A language picked on another device applies when nothing has
 * been picked on this one.
 */
export function useLocaleSync() {
  const { locale, setDefaultLocale } = useI18n();
  const prefs = useQuery({
    queryKey: ["preferences"], queryFn: () => get<Preferences>("auth/me/preferences", undefined, { org: false }),
  });
  const known = prefs.data ? prefs.data.locale : undefined;
  const seen = useRef(locale);
  useEffect(() => {
    if (known === undefined) return;
    const chosen = chosenLocale();
    if (!chosen) {
      setDefaultLocale(known);
      return;
    }
    // Only a new choice overrides the server, or two devices would keep undoing each other.
    if (known !== null && seen.current === locale) return;
    seen.current = locale;
    if (chosen !== known) void patch("auth/me/preferences", { locale: chosen }, { org: false }).catch(() => undefined);
  }, [known, locale, setDefaultLocale]);
}
