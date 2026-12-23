import {
  createContext, useCallback, useContext, useEffect, useId, useRef, useState,
  type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import { ApiError } from "../api/client";
import { applyTheme, getTheme, setTheme, type Theme } from "../app/theme";
import { apiErrorMessage, enumLabel, useI18n, type Locale } from "../i18n";

export function Button({
  variant = "secondary", busy, children, ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" | "ghost"; busy?: boolean }) {
  return (
    <button type="button" {...rest} className={`btn btn-${variant} ${rest.className ?? ""}`}
      disabled={rest.disabled || busy} aria-busy={busy || undefined}>
      {busy ? <span className="spinner" aria-hidden /> : null}
      {children}
    </button>
  );
}

interface FieldProps { label: string; hint?: string; error?: string | null; children: (id: string, describedBy?: string) => ReactNode }

export function Field({ label, hint, error, children }: FieldProps) {
  const id = useId();
  const hintId = hint ? `${id}-hint` : undefined;
  const errId = error ? `${id}-err` : undefined;
  return (
    <div className={`field ${error ? "field-invalid" : ""}`}>
      <label htmlFor={id}>{label}</label>
      {children(id, [hintId, errId].filter(Boolean).join(" ") || undefined)}
      {hint ? <small id={hintId} className="muted">{hint}</small> : null}
      {error ? <small id={errId} className="error-text" role="alert">{error}</small> : null}
    </div>
  );
}

export function TextInput({ label, hint, error, ...rest }: InputHTMLAttributes<HTMLInputElement> & { label: string; hint?: string; error?: string | null }) {
  return (
    <Field label={label} hint={hint} error={error}>
      {(id, d) => <input id={id} aria-describedby={d} aria-invalid={!!error || undefined} {...rest} />}
    </Field>
  );
}

export function TextArea({ label, hint, error, ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement> & { label: string; hint?: string; error?: string | null }) {
  return (
    <Field label={label} hint={hint} error={error}>
      {(id, d) => <textarea id={id} aria-describedby={d} aria-invalid={!!error || undefined} {...rest} />}
    </Field>
  );
}

export function SelectInput({ label, hint, error, children, ...rest }: SelectHTMLAttributes<HTMLSelectElement> & { label: string; hint?: string; error?: string | null }) {
  return (
    <Field label={label} hint={hint} error={error}>
      {(id, d) => <select id={id} aria-describedby={d} aria-invalid={!!error || undefined} {...rest}>{children}</select>}
    </Field>
  );
}

export function Card({ title, actions, children, className }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className ?? ""}`}>
      {title || actions ? (
        <header className="card-head">
          {title ? <h2>{title}</h2> : <span />}
          {actions}
        </header>
      ) : null}
      {children}
    </section>
  );
}

const TONES: Record<string, string> = {
  DRAFT: "neutral", PENDING_APPROVAL: "warn", PENDING_EXTERNAL: "warn", APPROVED: "info", SCHEDULED: "info",
  ACTIVE: "ok", COMPLETED: "neutral", CANCELLED: "muted", REJECTED: "bad", CONFIRMED: "ok",
  OPEN: "ok", LOCKED: "warn", READY_FOR_SUBMISSION: "info", SUBMITTED: "info", FAILED: "bad",
  SYNC_ERROR: "bad", PARTIALLY_APPROVED: "warn", DELIVERED: "ok", DEAD: "bad", PENDING: "warn",
  ACCEPTED: "ok", DECLINED: "bad", TENTATIVE: "warn", INVITED: "neutral", DONE: "ok",
  AWAITING_CONFIRMATION: "warn", NEEDS_INPUT: "info", EXPIRED: "muted", EXECUTED: "ok",
  INACTIVE: "muted", REVOKED: "muted", READY: "ok", PROCESSING: "info",
  ENABLED: "ok", DISABLED: "muted", ARCHIVED: "warn", UNINSTALLED: "bad", INSTALLED: "neutral",
  DEACTIVATED: "muted", WAITLISTED: "warn", PRESENT: "ok", ABSENT: "bad", CHECKED_IN: "ok",
  ADJUSTMENT: "info", REFUND: "warn",
};

export function Badge({ value }: { value: string }) {
  const { locale } = useI18n();
  return <span className={`badge badge-${TONES[value] ?? "neutral"}`}>{enumLabel(value, locale)}</span>;
}

function StateIcon({ error = false }: { error?: boolean }) {
  return (
    <span className="state-icon" aria-hidden="true">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
        strokeLinecap="round" strokeLinejoin="round">
        {error ? <><circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/></>
          : <><path d="M4 13 7 5h10l3 8v6H4v-6Z"/><path d="M4 13h5l1 3h4l1-3h5"/></>}
      </svg>
    </span>
  );
}
function CloseIcon() {
  return <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="m6 6 12 12M18 6 6 18"/></svg>;
}
export function Loading({ label }: { label?: string }) {
  const { t } = useI18n();
  return (
    <div className="state state-loading" role="status" aria-live="polite">
      <div className="row"><span className="spinner" aria-hidden /> {label ?? t("common.loading")}</div>
      <div className="loading-lines" aria-hidden="true"><span/><span/><span/></div>
    </div>
  );
}

export function Empty({ children }: { children?: ReactNode }) {
  const { t } = useI18n();
  return <div className="state state-empty"><StateIcon/>{children ?? t("state.empty")}</div>;
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t, locale } = useI18n();
  if (error instanceof ApiError && error.status === 403) return <Forbidden />;
  const network = error instanceof ApiError && error.code === "network_error";
  return (
    <div className="state state-error" role="alert">
      <StateIcon error/>
      <p><strong>{network ? t("state.network") : t("state.error")}</strong></p>
      {!network ? <p className="muted">{apiErrorMessage(error, locale)}</p> : null}
      {onRetry ? <Button onClick={onRetry}>{t("common.retry")}</Button> : null}
    </div>
  );
}

export function Forbidden() {
  const { t } = useI18n();
  return (
    <div className="state state-error" role="alert">
      <StateIcon error/>
      <p><strong>{t("state.forbidden")}</strong></p>
      <p className="muted">{t("state.forbiddenHint")}</p>
    </div>
  );
}

/** Renders loading / error / empty, or the children with the data. */
export function Query<T>({ q, empty, children }: {
  q: { isPending: boolean; error: unknown; data: T | undefined; refetch: () => unknown };
  empty?: (d: T) => boolean;
  children: (d: T) => ReactNode;
}) {
  if (q.isPending) return <Loading />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  if (q.data === undefined) return <Loading />;
  if (empty?.(q.data)) return <Empty />;
  return <>{children(q.data)}</>;
}

export function PageHeader({ title, actions, children }: { title: string; actions?: ReactNode; children?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {children}
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </div>
  );
}

export function Pagination({ total, limit, offset, onChange }: { total: number; limit: number; offset: number; onChange: (o: number) => void }) {
  const { t } = useI18n();
  const pages = Math.max(1, Math.ceil(total / limit));
  const page = Math.floor(offset / limit) + 1;
  if (pages <= 1) return null;
  return (
    <nav className="pagination" aria-label={t("common.pagination")}>
      <Button disabled={page <= 1} onClick={() => onChange(offset - limit)}>{t("common.previous")}</Button>
      <span className="num" aria-live="polite">{t("common.page", { page, pages })}</span>
      <Button disabled={page >= pages} onClick={() => onChange(offset + limit)}>{t("common.next")}</Button>
    </nav>
  );
}

/** Native <dialog>: focus trap, Esc to close, close button, backdrop click, and inert background. */
export function Dialog({ open, title, onClose, children, footer }: { open: boolean; title: string; onClose: () => void; children: ReactNode; footer?: ReactNode }) {
  const { t } = useI18n();
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const d = ref.current;
    if (!d || !open) return;
    const opener = document.activeElement as HTMLElement | null;
    if (typeof d.showModal === "function") {
      try {
        d.showModal();
      } catch {
        d.setAttribute("open", "");
      }
    } else d.setAttribute("open", "");
    return () => {
      if (typeof d.close === "function" && d.open) d.close();
      if (opener?.isConnected) opener.focus();
    };
  }, [open]);
  if (!open) return null;
  return (
    <dialog ref={ref} className="dialog" aria-labelledby={titleId}
      onCancel={(e) => { e.preventDefault(); onClose(); }}
      onClick={(e) => {
        if (e.target !== ref.current) return;
        const rect = e.currentTarget.getBoundingClientRect();
        if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) onClose();
      }}>
      <div className="dialog-head">
        <h2 id={titleId}>{title}</h2>
        <button type="button" className="btn btn-ghost dialog-close" aria-label={t("common.close")} onClick={onClose}><CloseIcon/></button>
      </div>
      <div className="dialog-body">{children}</div>
      {footer ? <div className="dialog-foot">{footer}</div> : null}
    </dialog>
  );
}

/** Confirmation for actions with side effects. `children` adds detail or extra fields. */
export function ConfirmDialog({ open, title, message, confirmLabel, variant = "danger", busy, confirmDisabled, onConfirm, onClose, children }: {
  open: boolean; title?: string; message?: ReactNode; confirmLabel: ReactNode; variant?: "danger" | "primary" | "secondary";
  busy?: boolean; confirmDisabled?: boolean; onConfirm: () => void; onClose: () => void; children?: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <Dialog open={open} title={title ?? t("common.areYouSure")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant={variant} busy={busy} disabled={confirmDisabled} onClick={onConfirm}>{confirmLabel}</Button>
      </>
    }>
      {message ? <p>{message}</p> : null}
      {children}
    </Dialog>
  );
}

export function ConfirmButton({ children, message, onConfirm, variant = "danger", busy, disabled }: {
  children: ReactNode; message: string; onConfirm: () => void; variant?: "danger" | "primary" | "secondary"; busy?: boolean; disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant={variant} busy={busy} disabled={disabled} onClick={() => setOpen(true)}>{children}</Button>
      <ConfirmDialog open={open} message={message} confirmLabel={children} variant={variant}
        onClose={() => setOpen(false)} onConfirm={() => { setOpen(false); onConfirm(); }} />
    </>
  );
}

// ---------------------------------------------------------------- toasts

interface Toast { id: number; text: string; tone: "ok" | "bad" }
const ToastCtx = createContext<(text: string, tone?: "ok" | "bad") => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const [items, setItems] = useState<Toast[]>([]);
  const dismiss = useCallback((id: number) => setItems((xs) => xs.filter((x) => x.id !== id)), []);
  const push = useCallback((text: string, tone: "ok" | "bad" = "ok") => {
    const id = Date.now() + Math.random();
    setItems((xs) => [...xs, { id, text, tone }]);
    // Errors stay until dismissed, so there is time to read them.
    if (tone === "ok") setTimeout(() => dismiss(id), 6000);
  }, [dismiss]);
  useEffect(() => applyTheme(), []);
  const list = (tone: "ok" | "bad") => items.filter((x) => x.tone === tone).map((x) => (
    <div key={x.id} className={`toast toast-${x.tone}`}>
      <span>{x.text}</span>
      {x.tone === "bad" ? (
        <button type="button" className="btn btn-ghost" aria-label={t("common.dismiss")} onClick={() => dismiss(x.id)}><CloseIcon/></button>
      ) : null}
    </div>
  ));
  return (
    <ToastCtx.Provider value={push}>
      {children}
      {/* Live regions exist before their text does, otherwise screen readers miss it. */}
      <div className="toasts">
        <div aria-live="polite">{list("ok")}</div>
        <div aria-live="assertive">{list("bad")}</div>
      </div>
    </ToastCtx.Provider>
  );
}

export const useToast = () => useContext(ToastCtx);

export function Tabs<T extends string>({ tabs, value, onChange, label, idPrefix }: {
  tabs: { id: T; label: string }[]; value: T; onChange: (v: T) => void; label: string; idPrefix?: string;
}) {
  const autoPrefix = useId();
  const prefix = idPrefix ?? autoPrefix;
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const tabList = useRef<HTMLDivElement>(null);
  const activeIndex = tabs.findIndex((tab) => tab.id === value);

  // Keep the selected tab fully visible on horizontal touch/keyboard strips.
  // Adjust only the strip's horizontal position; never move page focus or scroll the document.
  useEffect(() => {
    const revealActiveTab = () => {
      const list = tabList.current;
      const active = refs.current[activeIndex];
      if (!list || !active || list.clientWidth <= 0 || list.scrollWidth <= list.clientWidth) return;
      const strip = list.getBoundingClientRect();
      const item = active.getBoundingClientRect();
      const inset = 5;
      let delta = 0;
      if (item.left < strip.left + inset) delta = item.left - strip.left - inset;
      else if (item.right > strip.right - inset) delta = item.right - strip.right + inset;
      if (delta !== 0) {
        list.scrollLeft = Math.max(0, Math.min(list.scrollWidth - list.clientWidth, list.scrollLeft + delta));
      }
    };
    revealActiveTab();
    window.addEventListener("resize", revealActiveTab);
    return () => window.removeEventListener("resize", revealActiveTab);
  }, [activeIndex, tabs]);
  function onKeyDown(idx: number, key: string) {
    if (!tabs.length) return;
    let next: number | null = null;
    if (key === "ArrowRight") next = (idx + 1) % tabs.length;
    else if (key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
    else if (key === "Home") next = 0;
    else if (key === "End") next = tabs.length - 1;
    if (next !== null) {
      onChange(tabs[next].id);
      refs.current[next]?.focus({ preventScroll: true });
    }
  }
  return (
    <div ref={tabList} role="tablist" aria-label={label} className="tabs">
      {tabs.map((tab, i) => {
        const active = value === tab.id;
        return (
          <button key={tab.id} ref={(el) => { refs.current[i] = el; }} type="button" role="tab"
            id={`${prefix}-tab-${tab.id}`}
            aria-selected={active}
            // Only point at a panel when the caller renders TabPanels for this prefix.
            aria-controls={idPrefix && active ? `${prefix}-panel-${tab.id}` : undefined}
            tabIndex={active ? 0 : -1}
            className={active ? "tab tab-active" : "tab"}
            onClick={() => onChange(tab.id)}
            onKeyDown={(e) => {
              if (["ArrowRight", "ArrowLeft", "Home", "End"].includes(e.key)) {
                e.preventDefault();
                onKeyDown(i, e.key);
              }
            }}>
            {tab.label}
          </button>
        );
      })}
    </div>
  );
}

export function TabPanel({ idPrefix, id, active, children }: { idPrefix: string; id: string; active: boolean; children: ReactNode }) {
  if (!active) return null;
  return (
    <div role="tabpanel" id={`${idPrefix}-panel-${id}`} aria-labelledby={`${idPrefix}-tab-${id}`}>
      {children}
    </div>
  );
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="stat">
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
      {hint ? <div className="muted small">{hint}</div> : null}
    </div>
  );
}

export interface Column<T> {
  header: ReactNode;
  cell: (row: T) => ReactNode;
  numeric?: boolean;
}

/** Table with a caption for screen readers, horizontal scroll and an empty state. */
export function DataTable<T>({ caption, columns, rows, rowKey, empty }: {
  caption: string; columns: Column<T>[]; rows: T[]; rowKey: (row: T) => string; empty?: ReactNode;
}) {
  if (!rows.length) return <Empty>{empty}</Empty>;
  return (
    <div className="table-wrap" role="region" aria-label={caption} tabIndex={0}>
      <table>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>{columns.map((c, i) => <th key={i} scope="col" className={c.numeric ? "num right" : undefined}>{c.header}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={rowKey(row)}>{columns.map((c, i) => <td key={i} className={c.numeric ? "num right" : undefined}>{c.cell(row)}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function LanguageSelect() {
  const { t, locale, setLocale } = useI18n();
  return (
    <label className="small">
      {t("nav.language")}
      <select value={locale} onChange={(e) => setLocale(e.target.value as Locale)}>
        <option value="en" lang="en">English</option>
        <option value="uk" lang="uk">Українська</option>
      </select>
    </label>
  );
}

export function ThemeSelect() {
  const { t } = useI18n();
  const [value, setValue] = useState<Theme>(getTheme);
  return (
    <label className="small">
      {t("nav.theme")}
      <select value={value} onChange={(e) => { const v = e.target.value as Theme; setTheme(v); setValue(v); }}>
        <option value="system">{t("theme.system")}</option>
        <option value="light">{t("theme.light")}</option>
        <option value="dark">{t("theme.dark")}</option>
      </select>
    </label>
  );
}
