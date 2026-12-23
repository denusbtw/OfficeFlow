export interface TelegramWebApp {
  initData: string;
  initDataUnsafe?: { start_param?: string };
  ready: () => void;
  expand: () => void;
  onEvent?: (event: "themeChanged", handler: () => void) => void;
  BackButton?: { show: () => void; hide: () => void; onClick: (f: () => void) => void; offClick: (f: () => void) => void };
}

export function telegramWebApp(): TelegramWebApp | null {
  const tg = (window as unknown as { Telegram?: { WebApp?: TelegramWebApp } }).Telegram?.WebApp;
  return tg && tg.initData ? tg : null;
}

export function startParam(): string | null {
  const query = new URLSearchParams(window.location.search);
  return telegramWebApp()?.initDataUnsafe?.start_param ?? query.get("tgWebAppStartParam") ?? query.get("startapp");
}
