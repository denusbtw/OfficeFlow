import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, post, put } from "../../api/client";
import type { EventSession, EventT } from "../../api/types";
import { useOrgFormat } from "../../app/session";
import { isoToZoned, zonedToIso } from "../../app/time";
import { useI18n } from "../../i18n";
import { TimeRange } from "../../ui/format";
import { Button, Card, ConfirmDialog, Dialog, Empty, Query, TextArea, TextInput, useToast } from "../../ui/ui";

export function Agenda({ ev, canEdit }: { ev: EventT; canEdit: boolean }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<EventSession | "new" | null>(null);
  const [deleting, setDeleting] = useState<EventSession | null>(null);
  const key = ["event", ev.id, "sessions"];
  const q = useQuery({ queryKey: key, queryFn: () => get<EventSession[]>(`events/${ev.id}/sessions`) });
  const remove = useMutation({
    mutationFn: (id: string) => del(`events/${ev.id}/sessions/${id}`),
    onSuccess: () => { toast(t("events.sessionDeleted")); setDeleting(null); void qc.invalidateQueries({ queryKey: key }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card title={t("events.agenda")} actions={canEdit ? <Button onClick={() => setEditing("new")}>{t("events.addSession")}</Button> : null}>
      <Query q={q}>
        {(rows) => rows.length === 0 ? <Empty>{t("events.noSessions")}</Empty> : (
          <ul className="list">
            {rows.map((x) => (
              <li key={x.id}>
                <div><strong>{x.title}</strong> · <TimeRange start={x.starts_at} end={x.ends_at} /></div>
                <div className="muted small">{[x.speaker, x.location_text].filter(Boolean).join(" · ")}</div>
                {x.description ? <p className="pre small">{x.description}</p> : null}
                {canEdit ? (
                  <div className="row">
                    <Button variant="ghost" onClick={() => setEditing(x)}>{t("common.edit")}</Button>
                    <Button variant="ghost" onClick={() => setDeleting(x)}>{t("common.delete")}</Button>
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </Query>
      {editing ? <SessionDialog ev={ev} session={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
      <ConfirmDialog open={!!deleting} message={t("events.deleteSessionConfirm", { title: deleting?.title ?? "" })}
        confirmLabel={t("common.delete")} busy={remove.isPending} onClose={() => setDeleting(null)}
        onConfirm={() => deleting && remove.mutate(deleting.id)} />
    </Card>
  );
}

function SessionDialog({ ev, session, onClose }: { ev: EventT; session: EventSession | null; onClose: () => void }) {
  const { t } = useI18n();
  const { tz } = useOrgFormat();
  const qc = useQueryClient();
  const [f, setF] = useState({
    title: session?.title ?? "", description: session?.description ?? "", speaker: session?.speaker ?? "",
    location: session?.location_text ?? "",
    start: isoToZoned(session?.starts_at ?? ev.starts_at, tz), end: isoToZoned(session?.ends_at ?? ev.ends_at, tz),
  });
  const [err, setErr] = useState<string | null>(null);
  const starts = zonedToIso(f.start, tz);
  const ends = zonedToIso(f.end, tz);
  const ordered = !!starts && !!ends && ends > starts;
  const inside = ordered && new Date(starts) >= new Date(ev.starts_at) && new Date(ends) <= new Date(ev.ends_at);
  const periodError = !ordered ? t("events.endAfterStart") : inside ? null : t("events.sessionOutside");
  const toast = useToast();
  const save = useMutation({
    mutationFn: () => {
      const body = {
        title: f.title.trim(), description: f.description, speaker: f.speaker || null,
        location_text: f.location || null, starts_at: starts, ends_at: ends,
      };
      return session ? put(`events/${ev.id}/sessions/${session.id}`, body) : post(`events/${ev.id}/sessions`, body);
    },
    onSuccess: () => { toast(t("events.sessionSaved")); void qc.invalidateQueries({ queryKey: ["event", ev.id, "sessions"] }); onClose(); },
    onError: (e) => setErr(errorMessage(e)),
  });
  return (
    <Dialog open title={session ? t("events.editSession") : t("events.addSession")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!f.title.trim() || !!periodError} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
      </>
    }>
      {err ? <div className="notice bad" role="alert">{err}</div> : null}
      <TextInput label={t("events.sessionTitle")} required maxLength={200} value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} />
      <TextInput label={t("events.speaker")} value={f.speaker} onChange={(e) => setF({ ...f, speaker: e.target.value })} />
      <TextInput label={t("events.fieldPlace")} value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} />
      <TextInput label={t("events.fieldStarts", { tz })} type="datetime-local" value={f.start} onChange={(e) => setF({ ...f, start: e.target.value })} />
      <TextInput label={t("events.fieldEnds", { tz })} type="datetime-local" value={f.end} onChange={(e) => setF({ ...f, end: e.target.value })}
        error={periodError} />
      <TextArea label={t("events.fieldDescription")} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
    </Dialog>
  );
}
