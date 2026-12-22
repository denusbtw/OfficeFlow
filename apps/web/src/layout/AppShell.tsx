import { useEffect, useRef, useState, type ReactNode } from "react";
import { NavLink, useLocation } from "react-router";
import { manifestLabel } from "../app/manifestLabel";
import { navRoutes } from "../app/routes";
import { useLocaleSync } from "../app/localeSync";
import { useSession } from "../app/session";
import { useI18n } from "../i18n";
import { LanguageSelect, ThemeSelect } from "../ui/ui";

export function useNavItems() {
  const s = useSession();
  return navRoutes(s.modules.filter((m) => m.enabled).map((m) => m.id))
    .filter((r) => r.nav!.visible?.(s) ?? true)
    .map((r) => ({ to: r.path, label: r.nav!.label }));
}

export function usePluginNavItems() {
  const s = useSession();
  const { locale } = useI18n();
  return (s.manifest?.modules ?? [])
    .filter((m) => !m.builtin && m.enabled)
    .flatMap((m) =>
      (m.frontend_routes ?? []).map((r) => ({
        to: r.path.startsWith("/") ? r.path : `/${r.path}`,
        label: manifestLabel(r, locale),
      })),
    );
}

export function AppShell({ children }: { children: ReactNode }) {
  const s = useSession();
  const { t, setDefaultLocale } = useI18n();
  const { pathname } = useLocation();
  const [open, setOpen] = useState(false);
  const main = useRef<HTMLElement>(null);
  const sidebar = useRef<HTMLElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const previousPath = useRef(pathname);

  useLocaleSync();
  useEffect(() => setDefaultLocale(s.organization?.locale), [s.organization?.locale, setDefaultLocale]);

  // Move focus to the new page's content, so keyboard and screen-reader users follow.
  useEffect(() => {
    if (previousPath.current === pathname) return;
    previousPath.current = pathname;
    main.current?.focus();
  }, [pathname]);

  // The mobile drawer takes focus, closes on Escape and gives focus back.
  useEffect(() => {
    if (!open) return;
    sidebar.current?.querySelector<HTMLElement>("a")?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setOpen(false);
      toggle.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const items = useNavItems();
  const pluginItems = usePluginNavItems();
  return (
    <>
      <a className="skip" href="#main">{t("nav.skip")}</a>
      <div className="topbar">
        <strong>{t("app.name")}</strong>
        <button ref={toggle} type="button" className="btn btn-ghost" aria-expanded={open} aria-controls="sidebar"
          onClick={() => setOpen((o) => !o)}>☰ {t("nav.menu")}</button>
      </div>
      <div className="shell">
        {open ? <button type="button" className="backdrop" aria-label={t("nav.closeMenu")} onClick={() => setOpen(false)} /> : null}
        <aside ref={sidebar} id="sidebar" className={`sidebar ${open ? "open" : ""}`}>
          <div className="brand">
            <span className="brand-mark" aria-hidden="true">OF</span>
            <span>{t("app.name")}</span>
          </div>
          {s.me.memberships.length > 1 ? (
            <label className="small">
              {t("nav.organization")}
              <select value={s.orgId ?? ""} onChange={(e) => s.switchOrg(e.target.value)}>
                {s.me.memberships.map((m) => (
                  <option key={m.organization_id} value={m.organization_id}>{m.organization_name}</option>
                ))}
              </select>
            </label>
          ) : <div className="small muted">{s.organization?.name}</div>}
          <nav aria-label={t("nav.main")} onClick={() => setOpen(false)}>
            {items.map((i) => (
              <NavLink key={i.to} to={i.to} end={i.to === "/"}>{t(i.label)}</NavLink>
            ))}
            {pluginItems.length ? (
              <>
                <div className="nav-section">{t("nav.extensions")}</div>
                {pluginItems.map((p) => (
                  <NavLink key={p.to} to={p.to}>{p.label}</NavLink>
                ))}
              </>
            ) : null}
          </nav>
          <div className="grow" />
          <nav aria-label={t("nav.accountSection")} onClick={() => setOpen(false)}>
            <NavLink to="/account">{t("nav.account")}</NavLink>
          </nav>
          <div className="small">{s.me.user.full_name}<br /><span className="muted">{s.me.user.email}</span></div>
          <LanguageSelect />
          <ThemeSelect />
          <button type="button" className="btn" onClick={() => void s.signOut()}>{t("nav.signout")}</button>
        </aside>
        <main ref={main} id="main" className="main" tabIndex={-1} inert={open}>{children}</main>
      </div>
    </>
  );
}
