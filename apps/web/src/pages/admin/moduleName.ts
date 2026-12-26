import { hasKey, translate, type Locale } from "../../i18n";

/** Display name of a module; custom modules without a translation show their id. */
export function moduleName(id: string, locale: Locale) {
  const key = `module.${id}`;
  return hasKey(key) ? translate(locale, key) : id;
}
