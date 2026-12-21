import { useEffect, useState, type ReactNode } from "react";
import { NavLink } from "react-router";
import { useSession } from "../app/session";
import { useI18n, type Locale } from "../i18n";
import type { MessageKey } from "../i18n/en";

interface NavItem { to: string; label: MessageKey; show: boolean }

export function useNavItems(): NavItem[] {
  const s = useSession();
  const admin = ["organization.manage", "users.invite", "users.assign_roles", "modules.configure"].some(s.can);
  const integrations = ["integrations.manage_webhooks", "integrations.manage_api_tokens",
    "integrations.manage_calendars", "integrations.manage_telegram", "outbox.operate"].some(s.can);
  return [
    { to: "/", label: "nav.dashboard", show: true },
    { to: "/events", label: "nav.events", show: s.moduleOn("events") },
    { to: "/resources", label: "nav.resources", show: s.moduleOn("booking") },
    { to: "/food", label: "nav.food", show: s.moduleOn("food") },
    { to: "/finance", label: "nav.finance", show: s.moduleOn("finance") },
    { to: "/assistant", label: "nav.ai", show: true },
    { to: "/activity", label: "nav.activity", show: true },
    { to: "/admin", label: "nav.admin", show: admin },
    { to: "/integrations", label: "nav.integrations", show: integrations },
  ];
}

export function AppShell({ children }: { children: ReactNode }) {
  const s = useSession();
  const { t, locale, setLocale } = useI18n();
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  const items = useNavItems().filter((i) => i.show);
  return (
    <>
      <a className="skip" href="#main">{t("nav.skip")}</a>
      <div className="topbar">
        <strong>{t("app.name")}</strong>
        <button type="button" className="btn btn-ghost" aria-expanded={open} aria-controls="sidebar"
          onClick={() => setOpen((o) => !o)}>☰ {t("nav.menu")}</button>
      </div>
      <div className="shell">
        <aside id="sidebar" className={`sidebar ${open ? "open" : ""}`}>
          <div className="brand">{t("app.name")}</div>
          {s.me.memberships.length > 1 ? (
            <label className="small">
              {t("nav.organization")}
              <select value={s.orgId ?? ""} onChange={(e) => s.switchOrg(e.target.value)}>
                {s.me.memberships.map((m) => (
                  <option key={m.organization_id} value={m.organization_id}>{m.organization_name}</option>
                ))}
              </select>
            </label>
          ) : <div className="small">{s.organization?.name}</div>}
          <nav aria-label="Main" onClick={() => setOpen(false)}>
            {items.map((i) => (
              <NavLink key={i.to} to={i.to} end={i.to === "/"}>{t(i.label)}</NavLink>
            ))}
          </nav>
          <div className="grow" />
          <nav aria-label="Account">
            <NavLink to="/account">{t("nav.account")}</NavLink>
          </nav>
          <div className="small">{s.me.user.full_name}<br /><span className="muted">{s.me.user.email}</span></div>
          <label className="small">
            {t("nav.language")}
            <select value={locale} onChange={(e) => setLocale(e.target.value as Locale)}>
              <option value="en">English</option>
              <option value="uk">Українська</option>
            </select>
          </label>
          <button type="button" className="btn" onClick={() => void s.signOut()}>{t("nav.signout")}</button>
        </aside>
        <main id="main" className="main" tabIndex={-1}>{children}</main>
      </div>
    </>
  );
}
