import {
  createContext, useCallback, useContext, useEffect, useId, useRef, useState,
  type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import { ApiError, errorMessage } from "../api/client";
import { useI18n } from "../i18n";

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
      {(id, d) => <select id={id} aria-describedby={d} {...rest}>{children}</select>}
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
  return <span className={`badge badge-${TONES[value] ?? "neutral"}`}>{value.replaceAll("_", " ").toLowerCase()}</span>;
}

export function Loading({ label }: { label?: string }) {
  const { t } = useI18n();
  return <div className="state" role="status" aria-live="polite"><span className="spinner" aria-hidden /> {label ?? t("common.loading")}</div>;
}

export function Empty({ children }: { children?: ReactNode }) {
  const { t } = useI18n();
  return <div className="state state-empty">{children ?? t("state.empty")}</div>;
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useI18n();
  if (error instanceof ApiError && error.status === 403) return <Forbidden />;
  const network = error instanceof ApiError && error.code === "network_error";
  return (
    <div className="state state-error" role="alert">
      <p><strong>{network ? t("state.network") : t("state.error")}</strong></p>
      {!network ? <p className="muted">{errorMessage(error)}</p> : null}
      {onRetry ? <Button onClick={onRetry}>{t("common.retry")}</Button> : null}
    </div>
  );
}

export function Forbidden() {
  const { t } = useI18n();
  return (
    <div className="state state-error" role="alert">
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
    <nav className="pagination" aria-label="Pagination">
      <Button disabled={page <= 1} onClick={() => onChange(offset - limit)}>{t("common.previous")}</Button>
      <span>{t("common.page", { page, pages })}</span>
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
    if (typeof d.showModal === "function") {
      try {
        d.showModal();
      } catch {
        d.setAttribute("open", "");
      }
    } else d.setAttribute("open", "");
    return () => {
      if (typeof d.close === "function" && d.open) d.close();
    };
  }, [open]);
  if (!open) return null;
  return (
    <dialog ref={ref} className="dialog" aria-labelledby={titleId}
      onCancel={(e) => { e.preventDefault(); onClose(); }}
      onClick={(e) => { if (e.target === ref.current) onClose(); }}>
      <div className="dialog-head">
        <h2 id={titleId}>{title}</h2>
        <button type="button" className="btn btn-ghost dialog-close" aria-label={t("common.close")} onClick={onClose}>×</button>
      </div>
      <div className="dialog-body">{children}</div>
      {footer ? <div className="dialog-foot">{footer}</div> : null}
    </dialog>
  );
}

export function ConfirmButton({ children, message, onConfirm, variant = "danger", busy, disabled }: {
  children: ReactNode; message: string; onConfirm: () => void; variant?: "danger" | "primary" | "secondary"; busy?: boolean; disabled?: boolean;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant={variant} busy={busy} disabled={disabled} onClick={() => setOpen(true)}>{children}</Button>
      <Dialog open={open} title={t("common.areYouSure")} onClose={() => setOpen(false)} footer={
        <>
          <Button onClick={() => setOpen(false)}>{t("common.cancel")}</Button>
          <Button variant={variant} onClick={() => { setOpen(false); onConfirm(); }}>{children}</Button>
        </>
      }>
        <p>{message}</p>
      </Dialog>
    </>
  );
}

// ---------------------------------------------------------------- toasts

interface Toast { id: number; text: string; tone: "ok" | "bad" }
const ToastCtx = createContext<(text: string, tone?: "ok" | "bad") => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const push = useCallback((text: string, tone: "ok" | "bad" = "ok") => {
    const id = Date.now() + Math.random();
    setItems((xs) => [...xs, { id, text, tone }]);
    setTimeout(() => setItems((xs) => xs.filter((x) => x.id !== id)), 6000);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toasts">
        {items.map((x) => (
          <div key={x.id} className={`toast toast-${x.tone}`}
            role={x.tone === "bad" ? "alert" : "status"}
            aria-live={x.tone === "bad" ? "assertive" : "polite"}>
            {x.text}
          </div>
        ))}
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
  function onKeyDown(idx: number, key: string) {
    if (!tabs.length) return;
    let next: number | null = null;
    if (key === "ArrowRight") next = (idx + 1) % tabs.length;
    else if (key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
    else if (key === "Home") next = 0;
    else if (key === "End") next = tabs.length - 1;
    if (next !== null) {
      onChange(tabs[next].id);
      refs.current[next]?.focus();
    }
  }
  return (
    <div role="tablist" aria-label={label} className="tabs">
      {tabs.map((tab, i) => {
        const active = value === tab.id;
        return (
          <button key={tab.id} ref={(el) => { refs.current[i] = el; }} type="button" role="tab"
            id={`${prefix}-tab-${tab.id}`}
            aria-selected={active}
            aria-controls={`${prefix}-panel-${tab.id}`}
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
