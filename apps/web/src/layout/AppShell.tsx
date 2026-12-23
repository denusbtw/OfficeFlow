import { useEffect, useRef, useState, type ReactNode } from "react";
import { NavLink, useLocation } from "react-router";
import { manifestLabel } from "../app/manifestLabel";
import { navRoutes } from "../app/routes";
import { useLocaleSync } from "../app/localeSync";
import { useSession } from "../app/session";
import { useI18n } from "../i18n";
import { LanguageSelect, ThemeSelect } from "../ui/ui";

const ICONS: Record<string, ReactNode> = {
  "/": <><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></>,
  "/events": <><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18M8 15h3M15 15h2"/></>,
  "/resources": <><rect x="3" y="3" width="18" height="13" rx="2"/><path d="M12 16v5M8 21h8M3 12h18"/></>,
  "/resources/floor-plans": <><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 10h11V3M14 10v11M7 15h7"/></>,
  "/resources/calendars": <><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4M16 3v4M3 10h18M7 14h4M15 14h2M7 18h4"/></>,
  "/food": <><path d="M4 3v7a3 3 0 0 0 6 0V3M7 3v18M18 3c-2 3-3 6-3 9h4M19 3v18"/></>,
  "/finance": <><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 9h18M7 15h4M15 15h2"/></>,
  "/assistant": <><path d="M12 3 14 9l6 3-6 2-2 7-2-7-6-2 6-3 2-6ZM19 3v4M17 5h4"/></>,
  "/activity": <><path d="M18 8a6 6 0 0 0-12 0c0 7-3 8-3 8h18s-3-1-3-8M10 20h4"/></>,
  "/admin": <><path d="m12 3 8 4v5c0 4-3 7-8 9-5-2-8-5-8-9V7l8-4Z"/><path d="m9 12 2 2 4-4"/></>,
  "/integrations": <><path d="M9 7V3M15 7V3M6 7h12v4a6 6 0 0 1-6 6v4M8 11h8"/></>,
  "/account": <><circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/></>,
  menu: <path d="M4 6h16M4 12h16M4 18h16"/>,
  close: <path d="m6 6 12 12M18 6 6 18"/>,
  signout: <><path d="M10 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h4M14 8l4 4-4 4M9 12h9"/></>,
};
function NavIcon({ name }: { name: string }) {
  return (
    <svg className="nav-icon" aria-hidden="true" viewBox="0 0 24 24" width="18" height="18" fill="none"
      stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
      {ICONS[name] ?? <><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M9 12h6M12 9v6"/></>}
    </svg>
  );
}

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

  // Do not keep the contents inert if a device rotates or a window is resized.
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const media = window.matchMedia("(min-width: 901px)");
    const closeDesktopDrawer = () => {
      if (media.matches) setOpen(false);
    };
    media.addEventListener?.("change", closeDesktopDrawer);
    return () => media.removeEventListener?.("change", closeDesktopDrawer);
  }, []);

  // The mobile drawer takes focus, traps tab navigation, closes on Escape and restores focus.
  useEffect(() => {
    if (!open) return;
    sidebar.current?.querySelector<HTMLElement>("a")?.focus();
    const oldOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setOpen(false);
        toggle.current?.focus();
      } else if (e.key === "Tab") {
        const focusable = Array.from(sidebar.current?.querySelectorAll<HTMLElement>("a[href],button:not([disabled]),select:not([disabled])") ?? [])
          .filter((element) => element.getClientRects().length > 0);
        const first = focusable[0], last = focusable.at(-1);
        if (e.shiftKey && document.activeElement === first && last) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last && first) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = oldOverflow;
    };
  }, [open]);

  const closeDrawer = () => {
    setOpen(false);
    toggle.current?.focus();
  };
  const items = useNavItems();
  const pluginItems = usePluginNavItems();
  const initials = s.me.user.full_name.split(/\s+/).filter(Boolean).slice(0, 2).map((n) => n[0]).join("").toUpperCase();
  const mainItems = items.filter((i) => i.to !== "/admin" && i.to !== "/integrations");
  const managementItems = items.filter((i) => i.to === "/admin" || i.to === "/integrations");
  const navItem = (i: typeof items[number]) => (
    <NavLink key={i.to} to={i.to} end={i.to === "/" || i.to === "/resources"}>
      <NavIcon name={i.to}/><span>{t(i.label)}</span>
    </NavLink>
  );

  return (
    <>
      <a className="skip" href="#main">{t("nav.skip")}</a>
      <div className="topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">OF</span>
          <strong>{t("app.name")}</strong>
        </div>
        <button ref={toggle} type="button" className="btn btn-ghost" aria-expanded={open} aria-controls="sidebar" aria-label={`${t("nav.menu")}: ${t(open ? "nav.closeMenu" : "nav.openMenu")}`}
          onClick={() => open ? closeDrawer() : setOpen(true)}><NavIcon name={open ? "close" : "menu"}/>{t("nav.menu")}</button>
      </div>
      <div className="shell">
        {open ? <button type="button" className="backdrop" tabIndex={-1} aria-label={t("nav.closeMenu")} onClick={closeDrawer} /> : null}
        <aside ref={sidebar} id="sidebar" className={`sidebar ${open ? "open" : ""}`}>
          <div className="brand">
            <span className="brand-mark" aria-hidden="true">OF</span>
            <span>{t("app.name")}</span>
            <button type="button" className="btn btn-ghost sidebar-close" aria-label={t("nav.closeMenu")} onClick={closeDrawer}><NavIcon name="close"/></button>
          </div>
          <div className="workspace-switch">
            {s.me.memberships.length > 1 ? (
              <label className="small">
                {t("nav.organization")}
                <select value={s.orgId ?? ""} onChange={(e) => s.switchOrg(e.target.value)}>
                  {s.me.memberships.map((m) => (
                    <option key={m.organization_id} value={m.organization_id}>{m.organization_name}</option>
                  ))}
                </select>
              </label>
            ) : <><span className="workspace-caption">{t("nav.organization")}</span><div className="workspace-name">{s.organization?.name}</div></>}
          </div>
          <nav className="primary-nav" aria-label={t("nav.main")} onClick={() => setOpen(false)}>
            <div className="nav-section-label">{t("nav.main")}</div>
            {mainItems.map(navItem)}
            {pluginItems.length ? (
              <>
                <div className="nav-section-label">{t("nav.extensions")}</div>
                {pluginItems.map((p) => (
                  <NavLink key={p.to} to={p.to}><NavIcon name={p.to}/><span>{p.label}</span></NavLink>
                ))}
              </>
            ) : null}
            {managementItems.length ? <div className="nav-separator" aria-hidden="true"/> : null}
            {managementItems.map(navItem)}
          </nav>
          <div className="grow" />
          <div className="sidebar-footer">
            <nav aria-label={t("nav.accountSection")} onClick={() => setOpen(false)}>
              <NavLink to="/account"><NavIcon name="/account"/><span>{t("nav.account")}</span></NavLink>
            </nav>
            <div className="user-card">
              <span className="avatar" aria-hidden="true">{initials || "OF"}</span>
              <div className="user-text"><strong>{s.me.user.full_name}</strong><span className="muted">{s.me.user.email}</span></div>
            </div>
            <div className="sidebar-preferences"><LanguageSelect /><ThemeSelect /></div>
            <button type="button" className="btn signout" onClick={() => void s.signOut()}><NavIcon name="signout"/>{t("nav.signout")}</button>
          </div>
        </aside>
        <main ref={main} id="main" className="main" tabIndex={-1} inert={open}>{children}</main>
      </div>
    </>
  );
}
