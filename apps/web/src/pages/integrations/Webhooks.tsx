import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, patch, post } from "../../api/client";
import type { Page, Subscription, WebhookDelivery } from "../../api/types";
import { toggled } from "../../app/lists";
import { useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Badge, Button, Card, ConfirmButton, Dialog, Query, TextInput, useToast } from "../../ui/ui";
import { OneTimeSecret } from "./OneTimeSecret";

export function Webhooks() {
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
      <details className="small muted"><summary>{t("integrations.webhookEvidence")}</summary><p>{t("integrations.webhookScope")}</p></details>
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
                onChange={() => setF({ ...f, types: toggled(f.types, x) })} /> <code>{x}</code></label>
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
          <thead><tr><th>{t("integrations.created")}</th><th>{t("integrations.event")}</th><th>{t("common.status")}</th><th>{t("integrations.attempts")}</th><th>{t("integrations.lastResult")}</th><th>{t("integrations.deliveredAt")}</th><th>{t("common.actions")}</th></tr></thead>
          <tbody>
            {d.items.map((x) => (
              <tr key={x.id}>
                <td><DateTime iso={x.created_at} /></td><td><code>{x.event_type}</code></td><td><Badge value={x.status} /></td>
                <td className="num">{x.attempts}</td>
                <td>{x.last_status_code ?? ""} {x.last_error ? <span className="error-text">{x.last_error}</span> : null}</td>
                <td>{x.delivered_at ? <DateTime iso={x.delivered_at} /> : "—"}</td>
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
