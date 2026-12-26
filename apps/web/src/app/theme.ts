/** Light/dark theme. "system" follows the OS, or the Telegram client inside the Mini App. */
export type Theme = "system" | "light" | "dark";

const KEY = "officeflow.theme";

export function getTheme(): Theme {
  const v = localStorage.getItem(KEY);
  return v === "light" || v === "dark" ? v : "system";
}

export function applyTheme(theme: Theme = getTheme()) {
  const tg = (window as { Telegram?: { WebApp?: { colorScheme?: string } } }).Telegram?.WebApp?.colorScheme;
  const resolved = theme !== "system" ? theme : tg === "dark" || tg === "light" ? tg : null;
  if (resolved) document.documentElement.dataset.theme = resolved;
  else delete document.documentElement.dataset.theme;
}

export function setTheme(theme: Theme) {
  if (theme === "system") localStorage.removeItem(KEY);
  else localStorage.setItem(KEY, theme);
  applyTheme(theme);
}
