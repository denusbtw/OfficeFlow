import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, patch, post } from "../../api/client";
import type { Page, TelegramDestination } from "../../api/types";
import { toggled } from "../../app/lists";
import { useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Badge, Button, Card, ConfirmButton, Dialog, Query, useToast } from "../../ui/ui";

export function Telegram() {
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
                    onChange={() => setPicking({ ...picking, event_types: toggled(picking.event_types, x) })} /> <code>{x}</code></label>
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
