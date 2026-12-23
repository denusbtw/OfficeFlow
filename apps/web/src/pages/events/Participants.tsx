import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, post } from "../../api/client";
import type { Department, EventT, Member, Page, ParticipantsPage } from "../../api/types";
import { enumLabel, useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Badge, Button, Card, ConfirmDialog, DataTable, Dialog, Pagination, Query, useToast } from "../../ui/ui";
import { usePageInRange } from "../../ui/usePageInRange";

const LIMIT = 50;

export function Participants({ ev, canInvite, canRemove }: { ev: EventT; canInvite: boolean; canRemove: boolean }) {
  const { t, locale } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [offset, setOffset] = useState(0);
  const [inviting, setInviting] = useState(false);
  const [removing, setRemoving] = useState<{ user_id: string; full_name: string } | null>(null);
  const q = useQuery({
    queryKey: ["event", ev.id, "participants", offset],
    queryFn: () => get<ParticipantsPage>(`events/${ev.id}/participants`, { limit: LIMIT, offset }),
  });
  usePageInRange(q.data?.total, LIMIT, offset, setOffset);
  const remove = useMutation({
    mutationFn: (userId: string) => del(`events/${ev.id}/participants/${userId}`),
    onSuccess: () => {
      toast(t("events.removed"));
      setRemoving(null);
      void qc.invalidateQueries({ queryKey: ["event", ev.id] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card title={t("events.tabParticipants")} actions={canInvite ? <Button onClick={() => setInviting(true)}>{t("events.invite")}</Button> : null}>
      <Query q={q}>
        {(d) => (
          <>
            <div className="row small">
              {Object.entries(d.summary).map(([k, v]) => <span key={k}><Badge value={k} /> {String(v)}</span>)}
            </div>
            <DataTable caption={t("events.tabParticipants")} rows={d.items} rowKey={(p) => p.user_id} columns={[
              { header: t("events.colName"), cell: (p) => p.full_name },
              { header: t("events.colResponse"), cell: (p) => <Badge value={p.rsvp_status} /> },
              { header: t("events.colSource"), cell: (p) => enumLabel(p.source, locale) },
              { header: t("events.colResponded"), cell: (p) => <DateTime iso={p.responded_at} /> },
              ...(canRemove ? [{
                header: t("common.actions"),
                cell: (p: { user_id: string; full_name: string; rsvp_status: string }) => p.rsvp_status !== "CANCELLED"
                  ? <Button variant="ghost" onClick={() => setRemoving(p)}>{t("events.remove")}</Button> : null,
              }] : []),
            ]} />
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
      <ConfirmDialog open={!!removing} message={t("events.removeConfirm", { name: removing?.full_name ?? "" })}
        confirmLabel={t("events.remove")} busy={remove.isPending} onClose={() => setRemoving(null)}
        onConfirm={() => removing && remove.mutate(removing.user_id)} />
      {inviting ? <Invite ev={ev} onClose={() => setInviting(false)} /> : null}
    </Card>
  );
}

function Invite({ ev, onClose }: { ev: EventT; onClose: () => void }) {
  const { t } = useI18n();
  return (
    <InviteDialog title={t("events.inviteTitle")} onClose={onClose} path={`events/${ev.id}/invitations`} invalidate={["event", ev.id]} />
  );
}

/** Departments + people picker posting to an invitations endpoint (event or series). */
export function InviteDialog({ title, path, invalidate, onClose }: {
  title: string; path: string; invalidate: unknown[]; onClose: () => void;
}) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [users, setUsers] = useState<string[]>([]);
  const [depts, setDepts] = useState<string[]>([]);
  const members = useQuery({
    queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }),
  });
  const departments = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const invite = useMutation({
    mutationFn: () => post<{ invited: number; already_participating: number }>(path, { user_ids: users, department_ids: depts }),
    onSuccess: (r) => {
      toast(t("events.invited", { invited: r.invited, already: r.already_participating }));
      void qc.invalidateQueries({ queryKey: invalidate });
      onClose();
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const toggle = (xs: string[], x: string) => (xs.includes(x) ? xs.filter((y) => y !== x) : [...xs, x]);
  return (
    <Dialog open title={title} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" busy={invite.isPending} disabled={!users.length && !depts.length} onClick={() => invite.mutate()}>{t("events.invite")}</Button>
      </>
    }>
      <fieldset>
        <legend>{t("events.departments")}</legend>
        {(departments.data ?? []).map((d) => (
          <label key={d.id} className="check"><input type="checkbox" checked={depts.includes(d.id)} onChange={() => setDepts(toggle(depts, d.id))} /> {d.name}</label>
        ))}
      </fieldset>
      <fieldset>
        <legend>{t("events.people")}</legend>
        <Query q={members}>
          {(m) => (
            <div className="scroll">
              {m.items.filter((x) => x.status === "ACTIVE").map((x) => (
                <label key={x.user_id} className="check"><input type="checkbox" checked={users.includes(x.user_id)} onChange={() => setUsers(toggle(users, x.user_id))} /> {x.full_name} <span className="muted small">{x.email}</span></label>
              ))}
            </div>
          )}
        </Query>
      </fieldset>
    </Dialog>
  );
}
