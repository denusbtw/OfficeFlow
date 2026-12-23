import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, patch, post, del } from "../../api/client";
import type {
  ApiToken, CalendarConnection, Job, OutboxDelivery, Page, Subscription, SyncIssue, TelegramDestination, WebhookDelivery,
} from "../../api/types";
import { isWhole } from "../../app/numbers";
import { useSession } from "../../app/session";
import { enumLabel, useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { NumberInput } from "../../ui/NumberInput";
import {
  Badge, Button, Card, ConfirmButton, Dialog, Forbidden, PageHeader, Pagination, Query, TabPanel, Tabs, TextInput, useToast,
} from "../../ui/ui";

import "./integrations.css";

type Tab = "webhooks" | "tokens" | "calendars" | "telegram" | "outbox" | "jobs";

export function Integrations() {
  const { t } = useI18n();
  const s = useSession();
  const tabs = ([
    { id: "webhooks", label: t("integrations.webhooks"), show: s.can("integrations.manage_webhooks") },
    { id: "tokens", label: t("integrations.tokens"), show: s.can("integrations.manage_api_tokens") },
    { id: "calendars", label: t("integrations.calendars"), show: s.can("integrations.manage_calendars") },
    { id: "telegram", label: t("integrations.telegram"), show: s.can("integrations.manage_telegram") },
    { id: "outbox", label: t("integrations.outbox"), show: s.can("outbox.operate") },
    { id: "jobs", label: t("integrations.jobs"), show: s.me.is_platform_operator === true },
  ] as { id: Tab; label: string; show: boolean }[]).filter((x) => x.show);
  const [tab, setTab] = useState<Tab | undefined>(tabs[0]?.id);
  if (!tab) return <Forbidden />;
  return (
    <>
      <PageHeader title={t("integrations.title")}><p className="muted">{t("integrations.subtitle")}</p></PageHeader>
      <Tabs idPrefix="integrations" label={t("integrations.title")} tabs={tabs} value={tab} onChange={setTab} />
      <TabPanel idPrefix="integrations" id={tab} active>
      {tab === "webhooks" ? <Webhooks /> : null}
      {tab === "tokens" ? <Tokens /> : null}
      {tab === "calendars" ? <Calendars /> : null}
      {tab === "telegram" ? <Telegram /> : null}
      {tab === "outbox" ? <Outbox /> : null}
      {tab === "jobs" ? <Jobs /> : null}
      </TabPanel>
    </>
  );
}

/** A secret shown exactly once, with copy support and a clear warning. */
function OneTimeSecret({ label, value, onClose }: { label: string; value: string; onClose: () => void }) {
  const { t } = useI18n();
  return (
    <Dialog open title={label} onClose={onClose} footer={<Button variant="primary" onClick={onClose}>{t("integrations.secretStored")}</Button>}>
      <p className="notice warn">{t("integrations.secretOnce")}</p>
      <code className="secret">{value}</code>
      <Button variant="ghost" onClick={() => void navigator.clipboard?.writeText(value)}>{t("integrations.copy")}</Button>
    </Dialog>
  );
}

function Webhooks() {
  const { t } = useI18n();
  const [editing, setEditing] = useState<Subscription | null>(null);
  const qc = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const [f, setF] = useState({ url: "", types: [] as string[], description: "" });
  const q = useQuery({ queryKey: ["webhooks"], queryFn: () => get<Subscription[]>("webhooks") });
  const types = useQuery({ queryKey: ["webhooks", "types"], queryFn: () => get<string[]>("webhooks/event-types"), enabled: adding });
  const rotate = useMutation({
    mutationFn: (id: string) => post<Subscription & { secret: string }>(`webhooks/${id}/rotate-secret`),
    onSuccess: (w) => { setSecret(w.secret); void qc.invalidateQueries({ queryKey: ["webhooks"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const update = useMutation({
    mutationFn: (w: Subscription) => patch<Subscription>(`webhooks/${w.id}`, { url: w.url.trim(), description: w.description, active: w.active }),
    onSuccess: () => { toast(t("integrations.saved")); setEditing(null); void qc.invalidateQueries({ queryKey: ["webhooks"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const create = useMutation({
    mutationFn: () => post<Subscription & { secret: string }>("webhooks", { url: f.url.trim(), event_types: f.types, description: f.description }),
    onSuccess: (w) => {
      setSecret(w.secret);
      setAdding(false);
      setF({ url: "", types: [], description: "" });
      void qc.invalidateQueries({ queryKey: ["webhooks"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const ping = useMutation({
    mutationFn: (id: string) => post(`webhooks/${id}/ping`),
    onSuccess: () => { toast(t("integrations.pingQueued")); void qc.invalidateQueries({ queryKey: ["webhooks"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const remove = useMutation({
    mutationFn: (id: string) => del(`webhooks/${id}`),
    onSuccess: () => { toast(t("integrations.deleted")); void qc.invalidateQueries({ queryKey: ["webhooks"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card actions={<Button variant="primary" onClick={() => setAdding(true)}>{t("integrations.addWebhook")}</Button>}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((w) => (
              <li key={w.id}>
                <div className="row between">
                  <span><code>{w.url}</code> {w.active ? <Badge value="ACTIVE" /> : <Badge value="INACTIVE" />}<br />
                    <span className="muted small">{w.event_types.join(", ")} · {t("integrations.secretHint", { hint: w.secret_hint })}</span></span>
                  <span className="row">
                    <Button onClick={() => setOpen(open === w.id ? null : w.id)} aria-expanded={open === w.id}>{t("integrations.deliveries")}</Button>
                    {w.active ? <Button onClick={() => ping.mutate(w.id)}>{t("integrations.ping")}</Button> : null}
                    <Button onClick={() => setEditing(w)}>{t("common.edit")}</Button>
                    <ConfirmButton variant="secondary" message={t("integrations.rotateSecretConfirm")} onConfirm={() => rotate.mutate(w.id)}>{t("integrations.rotateSecret")}</ConfirmButton>
                    <ConfirmButton message={t("integrations.webhookDelete")} onConfirm={() => remove.mutate(w.id)}>{t("common.delete")}</ConfirmButton>
                  </span>
                </div>
                {open === w.id ? <Deliveries subId={w.id} active={w.active} /> : null}
              </li>
            ))}
          </ul>
        )}
      </Query>
      <Dialog open={adding} title={t("integrations.addWebhook")} onClose={() => setAdding(false)} footer={
        <>
          <Button onClick={() => setAdding(false)}>{t("common.cancel")}</Button>
          <Button variant="primary" disabled={!f.url.startsWith("http") || !f.types.length} busy={create.isPending} onClick={() => create.mutate()}>{t("common.create")}</Button>
        </>
      }>
        <TextInput label={t("integrations.url")} type="url" value={f.url} onChange={(e) => setF({ ...f, url: e.target.value })} />
        <TextInput label={t("integrations.description")} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
        <fieldset>
          <legend>{t("integrations.eventTypes")}</legend>
          <div className="scroll">
            {(types.data ?? []).map((x) => (
              <label key={x} className="check"><input type="checkbox" checked={f.types.includes(x)}
                onChange={() => setF({ ...f, types: f.types.includes(x) ? f.types.filter((y) => y !== x) : [...f.types, x] })} /> <code>{x}</code></label>
            ))}
          </div>
        </fieldset>
      </Dialog>
      {editing ? (
        <Dialog open title={t("integrations.editWebhook")} onClose={() => setEditing(null)} footer={
          <>
            <Button onClick={() => setEditing(null)}>{t("common.cancel")}</Button>
            <Button variant="primary" disabled={!editing.url.startsWith("http")} busy={update.isPending} onClick={() => update.mutate(editing)}>{t("common.save")}</Button>
          </>
        }>
          <TextInput label={t("integrations.url")} type="url" value={editing.url} onChange={(e) => setEditing({ ...editing, url: e.target.value })} />
          <TextInput label={t("integrations.description")} value={editing.description} onChange={(e) => setEditing({ ...editing, description: e.target.value })} />
          <label className="check"><input type="checkbox" checked={editing.active} onChange={(e) => setEditing({ ...editing, active: e.target.checked })} /> {t("integrations.active")}</label>
        </Dialog>
      ) : null}
      {secret ? <OneTimeSecret label={t("integrations.signingSecret")} value={secret} onClose={() => setSecret(null)} /> : null}
    </Card>
  );
}

function Deliveries({ subId, active }: { subId: string; active: boolean }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["webhooks", subId, "deliveries"], queryFn: () => get<Page<WebhookDelivery>>(`webhooks/${subId}/deliveries`, { limit: 20 }) });
  const redeliver = useMutation({
    mutationFn: (id: string) => post(`webhooks/${subId}/deliveries/${id}/redeliver`),
    onSuccess: () => { toast(t("integrations.redeliveryQueued")); void qc.invalidateQueries({ queryKey: ["webhooks", subId] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Query q={q} empty={(d) => d.items.length === 0}>
      {(d) => (
        <div className="table-wrap" role="region" aria-label={t("integrations.webhooks")} tabIndex={0}>
          <table className="small">
          <thead><tr><th>{t("integrations.created")}</th><th>{t("integrations.event")}</th><th>{t("common.status")}</th><th>{t("integrations.attempts")}</th><th>{t("integrations.lastResult")}</th><th>{t("common.actions")}</th></tr></thead>
          <tbody>
            {d.items.map((x) => (
              <tr key={x.id}>
                <td><DateTime iso={x.created_at} /></td><td><code>{x.event_type}</code></td><td><Badge value={x.status} /></td>
                <td className="num">{x.attempts}</td>
                <td>{x.last_status_code ?? ""} {x.last_error ? <span className="error-text">{x.last_error}</span> : null}</td>
                <td>{active && x.status === "DEAD" ? <Button variant="ghost" onClick={() => redeliver.mutate(x.id)}>{t("integrations.redeliver")}</Button> : null}</td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
      )}
    </Query>
  );
}

function Tokens() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const [f, setF] = useState({ name: "", scopes: [] as string[], days: "90" });
  const q = useQuery({ queryKey: ["tokens"], queryFn: () => get<ApiToken[]>("api-tokens") });
  const scopes = useQuery({ queryKey: ["tokens", "scopes"], queryFn: () => get<string[]>("api-tokens/scopes"), enabled: adding });
  const create = useMutation({
    mutationFn: () => post<ApiToken & { token: string }>("api-tokens", { name: f.name.trim(), scopes: f.scopes, expires_in_days: Number(f.days) }),
    onSuccess: (tk) => { setSecret(tk.token); setAdding(false); setF({ name: "", scopes: [], days: "90" }); void qc.invalidateQueries({ queryKey: ["tokens"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const rotate = useMutation({
    mutationFn: (id: string) => post<ApiToken & { token: string }>(`api-tokens/${id}/rotate`, {}),
    onSuccess: (tk) => { setSecret(tk.token); void qc.invalidateQueries({ queryKey: ["tokens"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => del(`api-tokens/${id}`),
    onSuccess: () => { toast(t("integrations.tokenRevoked")); void qc.invalidateQueries({ queryKey: ["tokens"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card actions={<Button variant="primary" onClick={() => setAdding(true)}>{t("integrations.newToken")}</Button>}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <div className="table-wrap" role="region" aria-label={t("integrations.tokens")} tabIndex={0}>
            <table>
              <thead><tr><th>{t("integrations.tokenName")}</th><th>{t("integrations.prefix")}</th><th>{t("integrations.scopes")}</th><th>{t("integrations.expires")}</th><th>{t("integrations.lastUsed")}</th><th>{t("common.actions")}</th></tr></thead>
              <tbody>
                {rows.map((tk) => (
                  <tr key={tk.id}>
                    <td>{tk.name} {tk.revoked_at ? <Badge value="REVOKED" /> : null}</td><td><code>{tk.display_prefix}</code></td>
                    <td className="small">{tk.scopes.join(", ")}</td><td><DateTime iso={tk.expires_at} /></td><td><DateTime iso={tk.last_used_at} /></td>
                    <td className="row">
                      {!tk.revoked_at && new Date(tk.expires_at) > new Date() ? <Button onClick={() => rotate.mutate(tk.id)}>{t("integrations.rotate")}</Button> : null}
                      {!tk.revoked_at ? <ConfirmButton message={t("integrations.tokenRevokeConfirm")} onConfirm={() => revoke.mutate(tk.id)}>{t("integrations.revoke")}</ConfirmButton> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Query>
      <Dialog open={adding} title={t("integrations.newTokenTitle")} onClose={() => setAdding(false)} footer={
        <>
          <Button onClick={() => setAdding(false)}>{t("common.cancel")}</Button>
          <Button variant="primary" disabled={!f.name.trim() || !f.scopes.length || !isWhole(f.days, 1, 365)} busy={create.isPending} onClick={() => create.mutate()}>{t("common.create")}</Button>
        </>
      }>
        <TextInput label={t("integrations.tokenName")} maxLength={100} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        <NumberInput label={t("integrations.expiresDays")} min={1} max={365} value={f.days} onChange={(days) => setF({ ...f, days })} />
        <fieldset>
          <legend>{t("integrations.scopesLeast")}</legend>
          <div className="scroll">
            {(scopes.data ?? []).map((x) => (
              <label key={x} className="check"><input type="checkbox" checked={f.scopes.includes(x)}
                onChange={() => setF({ ...f, scopes: f.scopes.includes(x) ? f.scopes.filter((y) => y !== x) : [...f.scopes, x] })} /> <code>{x}</code></label>
            ))}
          </div>
        </fieldset>
      </Dialog>
      {secret ? <OneTimeSecret label={t("integrations.apiToken")} value={secret} onClose={() => setSecret(null)} /> : null}
    </Card>
  );
}

function Calendars() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const conns = useQuery({ queryKey: ["calendar-connections"], queryFn: () => get<CalendarConnection[]>("calendar-connections") });
  const issues = useQuery({ queryKey: ["calendar", "issues", "OPEN", "list"], queryFn: () => get<Page<SyncIssue>>("calendar-sync-issues", { status: "OPEN", limit: 50 }) });
  const test = useMutation({
    mutationFn: (id: string) => post<CalendarConnection>(`calendar-connections/${id}/test`),
    onSuccess: (c) => { toast(t("integrations.connectionStatus", { status: enumLabel(c.status) }), c.last_error ? "bad" : "ok"); void qc.invalidateQueries({ queryKey: ["calendar-connections"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const resolve = useMutation({
    mutationFn: (id: string) => post(`calendar-sync-issues/${id}/resolve`),
    onSuccess: () => { toast(t("integrations.resolved")); void qc.invalidateQueries({ queryKey: ["calendar"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <div className="stack integrations-status">
      {conns.data && issues.data ? <div className="integration-kpis" aria-label={t("integrations.calendarOverview")}>
        <div className="integration-kpi"><span>{t("integrations.connections")}</span><strong>{conns.data.length}</strong></div>
        <div className="integration-kpi"><span>{t("integrations.activeConnections")}</span><strong className="kpi-ok">{conns.data.filter(c => c.status === "ACTIVE" && !c.revoked_at).length}</strong></div>
        <div className="integration-kpi"><span>{t("integrations.mockConnections")}</span><strong>{conns.data.filter(c => c.provider === "MOCK" && !c.revoked_at).length}</strong></div>
        <div className="integration-kpi"><span>{t("integrations.syncIssues")}</span><strong className={issues.data.total > 0 ? "kpi-warn" : "kpi-ok"}>{issues.data.total}</strong></div>
      </div> : null}
      <Card title={t("integrations.connections")}>
        <Query q={conns} empty={(d) => d.length === 0}>
          {(rows) => (
            <ul className="list">
              {rows.map((c) => (
                <li key={c.id} className="integration-connection">
                  <span className="integration-connection-info"><strong>{c.name}</strong> <span className="muted small">{enumLabel(c.provider)}</span> <Badge value={c.status} />
                    {c.provider === "MOCK" ? <span className="badge badge-warn">{t("integrations.mockAdapter")}</span> : null}
                    {c.last_error ? <div className="error-text small">{c.last_error}</div> : null}
                    <div className="muted small">{t("integrations.lastChecked")} <DateTime iso={c.last_checked_at} /></div></span>
                  {!c.revoked_at ? <Button busy={test.isPending} onClick={() => test.mutate(c.id)}>{t("integrations.test")}</Button> : null}
                </li>
              ))}
            </ul>
          )}
        </Query>
      </Card>
      <Card title={t("integrations.syncIssues")}>
        <Query q={issues} empty={(d) => d.items.length === 0}>
          {(d) => (
            <ul className="list">
              {d.items.map((i) => (
                <li key={i.id} className="row between">
                  <span><Badge value={i.kind.toUpperCase()} /> {i.detail} <span className="muted small"><DateTime iso={i.created_at} /></span></span>
                  <Button onClick={() => resolve.mutate(i.id)}>{t("integrations.markResolved")}</Button>
                </li>
              ))}
            </ul>
          )}
        </Query>
      </Card>
    </div>
  );
}

function Telegram() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [cmd, setCmd] = useState<string | null>(null);
  const q = useQuery({ queryKey: ["telegram", "destinations"], queryFn: () => get<TelegramDestination[]>("telegram/destinations") });
  const code = useMutation({
    mutationFn: () => post<{ command: string; expires_at: string }>("telegram/destinations/link-code"),
    onSuccess: (r) => setCmd(r.command),
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => post(`telegram/destinations/${id}/revoke`),
    onSuccess: () => { toast(t("integrations.disconnected")); void qc.invalidateQueries({ queryKey: ["telegram"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const [picking, setPicking] = useState<TelegramDestination | null>(null);
  const types = useQuery({ queryKey: ["telegram", "types"], queryFn: () => get<string[]>("telegram/group-event-types"), enabled: !!picking });
  const log = useQuery({ queryKey: ["telegram", "messages"], queryFn: () => get<Page<{ id: string; text: string; status: string; created_at: string; last_error: string | null }>>("telegram/group-messages", { limit: 20 }) });
  const saveTypes = useMutation({
    mutationFn: (d: TelegramDestination) => patch(`telegram/destinations/${d.id}`, { event_types: d.event_types }),
    onSuccess: () => { toast(t("integrations.saved")); setPicking(null); void qc.invalidateQueries({ queryKey: ["telegram"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <div className="stack">
    <Card title={t("integrations.groupChats")} actions={<Button variant="primary" busy={code.isPending} onClick={() => code.mutate()}>{t("integrations.connectGroup")}</Button>}>
      {cmd ? <div className="notice">{t("integrations.groupInstruction")} <code>{cmd}</code></div> : null}
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((d) => (
              <li key={d.id} className="row between">
                <span>{d.title} <Badge value={d.status} /><br /><span className="muted small">{d.event_types.join(", ") || t("integrations.noEvents")}</span></span>
                {d.status === "ACTIVE" ? (
                  <span className="row">
                    <Button onClick={() => setPicking(d)}>{t("integrations.chooseEvents")}</Button>
                    <ConfirmButton message={t("integrations.stopGroup")} onConfirm={() => revoke.mutate(d.id)}>{t("integrations.disconnect")}</ConfirmButton>
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </Query>
      {picking ? (
        <Dialog open title={picking.title} onClose={() => setPicking(null)} footer={
          <>
            <Button onClick={() => setPicking(null)}>{t("common.cancel")}</Button>
            <Button variant="primary" busy={saveTypes.isPending} onClick={() => saveTypes.mutate(picking)}>{t("common.save")}</Button>
          </>
        }>
          <Query q={types}>
            {(all) => (
              <fieldset>
                <legend>{t("integrations.eventTypes")}</legend>
                {all.map((x) => (
                  <label key={x} className="check"><input type="checkbox" checked={picking.event_types.includes(x)}
                    onChange={() => setPicking({ ...picking, event_types: picking.event_types.includes(x) ? picking.event_types.filter((y) => y !== x) : [...picking.event_types, x] })} /> <code>{x}</code></label>
                ))}
              </fieldset>
            )}
          </Query>
        </Dialog>
      ) : null}
    </Card>
    <Card title={t("integrations.groupLog")}>
      <Query q={log} empty={(d) => d.items.length === 0}>
        {(d) => (
          <ul className="list small">
            {d.items.map((m) => (
              <li key={m.id}><Badge value={m.status} /> <DateTime iso={m.created_at} /><div>{m.text}</div>{m.last_error ? <div className="error-text">{m.last_error}</div> : null}</li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
    </div>
  );
}

function Outbox() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [status, setStatus] = useState("DEAD");
  const [offset, setOffset] = useState(0);
  const q = useQuery({
    queryKey: ["outbox", status, offset],
    queryFn: () => get<Page<OutboxDelivery>>("outbox/deliveries", { status: status || undefined, limit: 25, offset }),
  });
  const replay = useMutation({
    mutationFn: (id: string) => post(`outbox/deliveries/${id}/replay`),
    onSuccess: () => { toast(t("integrations.replayQueued")); void qc.invalidateQueries({ queryKey: ["outbox"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const replayAll = useMutation({
    mutationFn: () => post("outbox/deliveries/replay-dead"),
    onSuccess: () => { toast(t("integrations.replayQueued")); void qc.invalidateQueries({ queryKey: ["outbox"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const discard = useMutation({
    mutationFn: (id: string) => post(`outbox/deliveries/${id}/discard`),
    onSuccess: () => { toast(t("integrations.discarded")); void qc.invalidateQueries({ queryKey: ["outbox"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card>
      <ConfirmButton variant="secondary" message={t("integrations.replayAllConfirm")} onConfirm={() => replayAll.mutate()}>{t("integrations.replayAll")}</ConfirmButton>
      <label>{t("common.status")}{" "}
        <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
          {["DEAD", "PENDING", "DELIVERED", "DISCARDED", ""].map((x) => <option key={x} value={x}>{x ? enumLabel(x) : t("integrations.allStatuses")}</option>)}
        </select>
      </label>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <div className="table-wrap" role="region" aria-label={t("integrations.outbox")} tabIndex={0}>
              <table className="small">
                <thead><tr><th>{t("integrations.created")}</th><th>{t("integrations.event")}</th><th>{t("integrations.consumer")}</th><th>{t("common.status")}</th><th>{t("integrations.attempts")}</th><th>{t("integrations.error")}</th><th>{t("common.actions")}</th></tr></thead>
                <tbody>
                  {d.items.map((x) => (
                    <tr key={x.id}>
                      <td><DateTime iso={x.created_at} /></td><td><code>{x.event_type}</code></td><td>{x.consumer}</td>
                      <td><Badge value={x.status} /></td><td className="num">{x.attempts}</td>
                      <td className="error-text">{x.last_error ?? ""}</td>
                      <td>{x.status === "DEAD" ? (
                        <span className="row">
                          <Button onClick={() => replay.mutate(x.id)}>{t("integrations.replay")}</Button>
                          <ConfirmButton message={t("integrations.discardConfirm")} onConfirm={() => discard.mutate(x.id)}>{t("integrations.discard")}</ConfirmButton>
                        </span>
                      ) : null}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination total={d.total} limit={25} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
    </Card>
  );
}

function Jobs() {
  const { t } = useI18n();
  const q = useQuery({ queryKey: ["jobs"], queryFn: () => get<Job[]>("platform/jobs"), refetchInterval: 30_000 });
  return (
    <Card>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <div className="table-wrap" role="region" aria-label={t("integrations.jobs")} tabIndex={0}>
            <table className="small">
              <thead><tr><th>{t("integrations.job")}</th><th>{t("integrations.every")}</th><th>{t("integrations.lastRun")}</th><th>{t("common.status")}</th><th>{t("integrations.runs")}</th><th>{t("integrations.nextRun")}</th></tr></thead>
              <tbody>
                {rows.map((j) => (
                  <tr key={j.name}>
                    <td><code>{j.name}</code>{j.last_error ? <div className="error-text">{j.last_error}</div> : null}</td>
                    <td>{t("integrations.seconds", { seconds: j.interval_seconds })}</td><td><DateTime iso={j.last_finished_at} /></td>
                    <td>{j.last_status ? <Badge value={j.last_status.toUpperCase()} /> : "—"}</td>
                    <td className="num">{j.run_count} / {j.failure_count}</td><td><DateTime iso={j.next_run_at} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Query>
    </Card>
  );
}
