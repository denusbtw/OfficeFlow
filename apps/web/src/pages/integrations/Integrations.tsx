import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post, del } from "../../api/client";
import type {
  ApiToken, CalendarConnection, Job, OutboxDelivery, Page, Subscription, SyncIssue, TelegramDestination, WebhookDelivery,
} from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import {
  Badge, Button, Card, ConfirmButton, Dialog, Forbidden, PageHeader, Pagination, Query, Tabs, TextInput, useToast,
} from "../../ui/ui";

type Tab = "webhooks" | "tokens" | "calendars" | "telegram" | "outbox" | "jobs";

export function Integrations() {
  const { t } = useI18n();
  const s = useSession();
  const tabs = ([
    { id: "webhooks", label: "Webhooks", show: s.can("integrations.manage_webhooks") },
    { id: "tokens", label: "API tokens", show: s.can("integrations.manage_api_tokens") },
    { id: "calendars", label: "Calendars", show: s.can("integrations.manage_calendars") },
    { id: "telegram", label: "Telegram", show: s.can("integrations.manage_telegram") },
    { id: "outbox", label: "Outbox", show: s.can("outbox.operate") },
    { id: "jobs", label: "Background jobs (operators)", show: s.can("outbox.operate") },
  ] as { id: Tab; label: string; show: boolean }[]).filter((x) => x.show);
  const [tab, setTab] = useState<Tab | undefined>(tabs[0]?.id);
  if (!tab) return <Forbidden />;
  return (
    <>
      <PageHeader title={t("integrations.title")} />
      <Tabs label="Integrations" tabs={tabs} value={tab} onChange={setTab} />
      {tab === "webhooks" ? <Webhooks /> : null}
      {tab === "tokens" ? <Tokens /> : null}
      {tab === "calendars" ? <Calendars /> : null}
      {tab === "telegram" ? <Telegram /> : null}
      {tab === "outbox" ? <Outbox /> : null}
      {tab === "jobs" ? <Jobs /> : null}
    </>
  );
}

/** A secret shown exactly once, with copy support and a clear warning. */
function OneTimeSecret({ label, value, onClose }: { label: string; value: string; onClose: () => void }) {
  return (
    <Dialog open title={label} onClose={onClose} footer={<Button variant="primary" onClick={onClose}>I have stored it</Button>}>
      <p className="notice warn">This value is shown only once. Store it in your secret manager now.</p>
      <code className="secret">{value}</code>
      <Button variant="ghost" onClick={() => void navigator.clipboard?.writeText(value)}>Copy</Button>
    </Dialog>
  );
}

function Webhooks() {
  const qc = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const [f, setF] = useState({ url: "", types: [] as string[], description: "" });
  const q = useQuery({ queryKey: ["webhooks"], queryFn: () => get<Subscription[]>("webhooks") });
  const types = useQuery({ queryKey: ["webhooks", "types"], queryFn: () => get<string[]>("webhooks/event-types"), enabled: adding });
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
    onSuccess: () => { toast("Ping queued"); void qc.invalidateQueries({ queryKey: ["webhooks"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const remove = useMutation({
    mutationFn: (id: string) => del(`webhooks/${id}`),
    onSuccess: () => { toast("Deleted"); void qc.invalidateQueries({ queryKey: ["webhooks"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card actions={<Button variant="primary" onClick={() => setAdding(true)}>Add webhook</Button>}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((w) => (
              <li key={w.id}>
                <div className="row between">
                  <span><code>{w.url}</code> {w.active ? <Badge value="ACTIVE" /> : <Badge value="INACTIVE" />}<br />
                    <span className="muted small">{w.event_types.join(", ")} · secret …{w.secret_hint}</span></span>
                  <span className="row">
                    <Button onClick={() => setOpen(open === w.id ? null : w.id)} aria-expanded={open === w.id}>Deliveries</Button>
                    <Button onClick={() => ping.mutate(w.id)}>Ping</Button>
                    <ConfirmButton message="Delete this webhook subscription?" onConfirm={() => remove.mutate(w.id)}>Delete</ConfirmButton>
                  </span>
                </div>
                {open === w.id ? <Deliveries subId={w.id} /> : null}
              </li>
            ))}
          </ul>
        )}
      </Query>
      <Dialog open={adding} title="Add webhook" onClose={() => setAdding(false)} footer={
        <>
          <Button onClick={() => setAdding(false)}>Cancel</Button>
          <Button variant="primary" disabled={!f.url.startsWith("http") || !f.types.length} busy={create.isPending} onClick={() => create.mutate()}>Create</Button>
        </>
      }>
        <TextInput label="HTTPS URL" type="url" value={f.url} onChange={(e) => setF({ ...f, url: e.target.value })} />
        <TextInput label="Description" value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
        <fieldset>
          <legend>Event types</legend>
          <div className="scroll">
            {(types.data ?? []).map((x) => (
              <label key={x} className="check"><input type="checkbox" checked={f.types.includes(x)}
                onChange={() => setF({ ...f, types: f.types.includes(x) ? f.types.filter((y) => y !== x) : [...f.types, x] })} /> <code>{x}</code></label>
            ))}
          </div>
        </fieldset>
      </Dialog>
      {secret ? <OneTimeSecret label="Signing secret" value={secret} onClose={() => setSecret(null)} /> : null}
    </Card>
  );
}

function Deliveries({ subId }: { subId: string }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["webhooks", subId, "deliveries"], queryFn: () => get<Page<WebhookDelivery>>(`webhooks/${subId}/deliveries`, { limit: 20 }) });
  const redeliver = useMutation({
    mutationFn: (id: string) => post(`webhooks/${subId}/deliveries/${id}/redeliver`),
    onSuccess: () => { toast("Redelivery queued"); void qc.invalidateQueries({ queryKey: ["webhooks", subId] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Query q={q} empty={(d) => d.items.length === 0}>
      {(d) => (
        <table className="small">
          <thead><tr><th>Created</th><th>Event</th><th>Status</th><th>Attempts</th><th>Last result</th><th /></tr></thead>
          <tbody>
            {d.items.map((x) => (
              <tr key={x.id}>
                <td><DateTime iso={x.created_at} /></td><td><code>{x.event_type}</code></td><td><Badge value={x.status} /></td>
                <td className="num">{x.attempts}</td>
                <td>{x.last_status_code ?? ""} {x.last_error ? <span className="error-text">{x.last_error}</span> : null}</td>
                <td>{x.status !== "DELIVERED" ? <Button variant="ghost" onClick={() => redeliver.mutate(x.id)}>Redeliver</Button> : null}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Query>
  );
}

function Tokens() {
  const qc = useQueryClient();
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const [f, setF] = useState({ name: "", scopes: [] as string[], days: 90 });
  const q = useQuery({ queryKey: ["tokens"], queryFn: () => get<ApiToken[]>("api-tokens") });
  const scopes = useQuery({ queryKey: ["tokens", "scopes"], queryFn: () => get<string[]>("api-tokens/scopes"), enabled: adding });
  const create = useMutation({
    mutationFn: () => post<ApiToken & { token: string }>("api-tokens", { name: f.name.trim(), scopes: f.scopes, expires_in_days: f.days }),
    onSuccess: (tk) => { setSecret(tk.token); setAdding(false); void qc.invalidateQueries({ queryKey: ["tokens"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const rotate = useMutation({
    mutationFn: (id: string) => post<ApiToken & { token: string }>(`api-tokens/${id}/rotate`, {}),
    onSuccess: (tk) => { setSecret(tk.token); void qc.invalidateQueries({ queryKey: ["tokens"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => del(`api-tokens/${id}`),
    onSuccess: () => { toast("Token revoked"); void qc.invalidateQueries({ queryKey: ["tokens"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card actions={<Button variant="primary" onClick={() => setAdding(true)}>New token</Button>}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Name</th><th>Prefix</th><th>Scopes</th><th>Expires</th><th>Last used</th><th /></tr></thead>
              <tbody>
                {rows.map((tk) => (
                  <tr key={tk.id}>
                    <td>{tk.name} {tk.revoked_at ? <Badge value="REVOKED" /> : null}</td><td><code>{tk.display_prefix}</code></td>
                    <td className="small">{tk.scopes.join(", ")}</td><td><DateTime iso={tk.expires_at} /></td><td><DateTime iso={tk.last_used_at} /></td>
                    <td className="row">
                      {!tk.revoked_at ? <Button onClick={() => rotate.mutate(tk.id)}>Rotate</Button> : null}
                      {!tk.revoked_at ? <ConfirmButton message="Revoke this token? Integrations using it stop working." onConfirm={() => revoke.mutate(tk.id)}>Revoke</ConfirmButton> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Query>
      <Dialog open={adding} title="New API token" onClose={() => setAdding(false)} footer={
        <>
          <Button onClick={() => setAdding(false)}>Cancel</Button>
          <Button variant="primary" disabled={!f.name.trim() || !f.scopes.length} busy={create.isPending} onClick={() => create.mutate()}>Create</Button>
        </>
      }>
        <TextInput label="Name" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        <TextInput label="Expires in (days)" type="number" min={1} max={365} value={f.days} onChange={(e) => setF({ ...f, days: Number(e.target.value) || 90 })} />
        <fieldset>
          <legend>Scopes (least privilege)</legend>
          <div className="scroll">
            {(scopes.data ?? []).map((x) => (
              <label key={x} className="check"><input type="checkbox" checked={f.scopes.includes(x)}
                onChange={() => setF({ ...f, scopes: f.scopes.includes(x) ? f.scopes.filter((y) => y !== x) : [...f.scopes, x] })} /> <code>{x}</code></label>
            ))}
          </div>
        </fieldset>
      </Dialog>
      {secret ? <OneTimeSecret label="API token" value={secret} onClose={() => setSecret(null)} /> : null}
    </Card>
  );
}

function Calendars() {
  const qc = useQueryClient();
  const toast = useToast();
  const conns = useQuery({ queryKey: ["calendar", "connections"], queryFn: () => get<CalendarConnection[]>("calendar-connections") });
  const issues = useQuery({ queryKey: ["calendar", "issues", "OPEN", "list"], queryFn: () => get<Page<SyncIssue>>("calendar-sync-issues", { status: "OPEN", limit: 50 }) });
  const test = useMutation({
    mutationFn: (id: string) => post<CalendarConnection>(`calendar-connections/${id}/test`),
    onSuccess: (c) => { toast(`Connection: ${c.status.toLowerCase()}`, c.last_error ? "bad" : "ok"); void qc.invalidateQueries({ queryKey: ["calendar"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const resolve = useMutation({
    mutationFn: (id: string) => post(`calendar-sync-issues/${id}/resolve`),
    onSuccess: () => { toast("Resolved"); void qc.invalidateQueries({ queryKey: ["calendar"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <div className="stack">
      <Card title="Connections">
        <Query q={conns} empty={(d) => d.length === 0}>
          {(rows) => (
            <ul className="list">
              {rows.map((c) => (
                <li key={c.id} className="row between">
                  <span>{c.name} <span className="muted small">{c.provider.toLowerCase()}</span> <Badge value={c.status} />
                    {c.provider === "MOCK" ? <span className="badge badge-warn">mock adapter</span> : null}
                    {c.last_error ? <div className="error-text small">{c.last_error}</div> : null}
                    <div className="muted small">Last checked <DateTime iso={c.last_checked_at} /></div></span>
                  {!c.revoked_at ? <Button busy={test.isPending} onClick={() => test.mutate(c.id)}>Test</Button> : null}
                </li>
              ))}
            </ul>
          )}
        </Query>
      </Card>
      <Card title="Open sync issues">
        <Query q={issues} empty={(d) => d.items.length === 0}>
          {(d) => (
            <ul className="list">
              {d.items.map((i) => (
                <li key={i.id} className="row between">
                  <span><Badge value={i.kind.toUpperCase()} /> {i.detail} <span className="muted small"><DateTime iso={i.created_at} /></span></span>
                  <Button onClick={() => resolve.mutate(i.id)}>Mark resolved</Button>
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
    onSuccess: () => { toast("Group disconnected"); void qc.invalidateQueries({ queryKey: ["telegram"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card title="Group chats" actions={<Button variant="primary" busy={code.isPending} onClick={() => code.mutate()}>Connect a group</Button>}>
      {cmd ? <div className="notice">Add the bot to the group, then send this message there: <code>{cmd}</code></div> : null}
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((d) => (
              <li key={d.id} className="row between">
                <span>{d.title} <Badge value={d.status} /><br /><span className="muted small">{d.event_types.join(", ") || "no events"}</span></span>
                {d.status === "ACTIVE" ? <ConfirmButton message="Stop posting to this group?" onConfirm={() => revoke.mutate(d.id)}>Disconnect</ConfirmButton> : null}
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function Outbox() {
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
    onSuccess: () => { toast("Replay queued"); void qc.invalidateQueries({ queryKey: ["outbox"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card>
      <label>Status{" "}
        <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
          {["DEAD", "PENDING", "DELIVERED", ""].map((x) => <option key={x} value={x}>{x ? x.toLowerCase() : "all"}</option>)}
        </select>
      </label>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <div className="table-wrap">
              <table className="small">
                <thead><tr><th>Created</th><th>Event</th><th>Consumer</th><th>Status</th><th>Attempts</th><th>Error</th><th /></tr></thead>
                <tbody>
                  {d.items.map((x) => (
                    <tr key={x.id}>
                      <td><DateTime iso={x.created_at} /></td><td><code>{x.event_type}</code></td><td>{x.consumer}</td>
                      <td><Badge value={x.status} /></td><td className="num">{x.attempts}</td>
                      <td className="error-text">{x.last_error ?? ""}</td>
                      <td>{x.status === "DEAD" ? <Button onClick={() => replay.mutate(x.id)}>Replay</Button> : null}</td>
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
  const q = useQuery({ queryKey: ["jobs"], queryFn: () => get<Job[]>("platform/jobs"), refetchInterval: 30_000 });
  return (
    <Card>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <div className="table-wrap">
            <table className="small">
              <thead><tr><th>Job</th><th>Every</th><th>Last run</th><th>Status</th><th>Runs / failures</th><th>Next</th></tr></thead>
              <tbody>
                {rows.map((j) => (
                  <tr key={j.name}>
                    <td><code>{j.name}</code>{j.last_error ? <div className="error-text">{j.last_error}</div> : null}</td>
                    <td>{j.interval_seconds}s</td><td><DateTime iso={j.last_finished_at} /></td>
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
