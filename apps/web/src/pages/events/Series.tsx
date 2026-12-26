import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { errorMessage, get, patch, post } from "../../api/client";
import type { EventT } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { enumLabel, useI18n } from "../../i18n";
import { DateTime, TimeRange } from "../../ui/format";
import { Badge, Button, Card, ConfirmButton, DataTable, Dialog, PageHeader, Query, TextArea, TextInput, useToast } from "../../ui/ui";
import { useVersionGuard } from "../../ui/useVersionGuard";
import { InviteDialog } from "./Participants";
import { useEventsChanged } from "./refresh";
import { approvalForAll, MAX_DURATION, weekdayName } from "./labels";

interface Occurrence { id: string; starts_at: string; ends_at: string; status: string; is_exception: boolean }
interface SeriesOut {
  id: string; title: string; freq: string; interval: number; by_weekday: number[]; count: number | null;
  until: string | null; duration_minutes: number; published: boolean; status: string; version: number;
  occurrences: Occurrence[];
}

function Rule({ s }: { s: SeriesOut }) {
  const { t, locale } = useI18n();
  return (
    <span>
      {t("series.every", { interval: s.interval, freq: enumLabel(s.freq, locale) })}
      {s.by_weekday.length ? ` (${s.by_weekday.map((d) => weekdayName(d, locale)).join(", ")})` : ""}
      {s.count ? ` · ${s.count}` : ""}
      {s.until ? <> · <DateTime iso={s.until} /></> : null}
    </span>
  );
}

export function SeriesList() {
  const { t } = useI18n();
  const q = useQuery({ queryKey: ["series"], queryFn: () => get<SeriesOut[]>("event-series") });
  return (
    <>
      <PageHeader title={t("series.title")} actions={<Link className="btn btn-primary" to="/events/new">{t("events.new")}</Link>} />
      <Card>
        <Query q={q}>
          {(rows) => (
            <DataTable caption={t("series.title")} rows={rows} rowKey={(x) => x.id} empty={t("series.empty")} columns={[
              { header: t("events.colTitle"), cell: (x) => <Link to={`/events/series/${x.id}`}>{x.title}</Link> },
              { header: t("series.rule"), cell: (x) => <Rule s={x} /> },
              { header: t("series.occurrences"), cell: (x) => x.occurrences.length, numeric: true },
              { header: t("common.status"), cell: (x) => <Badge value={x.status} /> },
            ]} />
          )}
        </Query>
      </Card>
    </>
  );
}

export function SeriesDetail() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: ["series", id], queryFn: () => get<SeriesOut>(`event-series/${id}`) });
  return <Query q={q}>{(s) => <SeriesView s={s} />}</Query>;
}

/** Mirrors the server: drafts that need approval are submitted first, everything else is published. */
function useSeriesActions(s: SeriesOut) {
  const { modules } = useSession();
  const now = new Date().getTime();
  const open = s.occurrences.filter((o) => new Date(o.starts_at).getTime() > now);
  const draft = open.find((o) => o.status === "DRAFT");
  const policy = approvalForAll(modules);
  // The series does not say whether it needs approval, its occurrences do.
  const q = useQuery({
    queryKey: ["event", draft?.id], queryFn: () => get<EventT>(`events/${draft!.id}`), enabled: !!draft && !policy,
  });
  if (draft) {
    const needsApproval = policy || q.data?.requires_approval;
    return { submit: needsApproval === true, publish: needsApproval === false };
  }
  const has = (status: string) => open.some((o) => o.status === status);
  return { submit: false, publish: has("APPROVED") || (!s.published && !has("PENDING_APPROVAL")) };
}

function SeriesView({ s }: { s: SeriesOut }) {
  const { t } = useI18n();
  const changed = useEventsChanged();
  const toast = useToast();
  const [dialog, setDialog] = useState<"edit" | "invite" | null>(null);
  const act = useMutation({
    mutationFn: (action: "publish" | "submit" | "end") => post(`event-series/${s.id}/${action}`, {}),
    onSuccess: () => {
      toast(t("series.updated"));
      changed();
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const active = s.status === "ACTIVE";
  const { submit, publish } = useSeriesActions(s);
  return (
    <>
      <PageHeader title={s.title} actions={active ? (
        <>
          <Button onClick={() => setDialog("edit")}>{t("series.edit")}</Button>
          <Button onClick={() => setDialog("invite")}>{t("series.invite")}</Button>
          {submit ? <Button busy={act.isPending} onClick={() => act.mutate("submit")}>{t("series.submit")}</Button> : null}
          {publish ? <Button variant="primary" busy={act.isPending} onClick={() => act.mutate("publish")}>{t("series.publish")}</Button> : null}
          <ConfirmButton message={t("series.endConfirm")} busy={act.isPending} onConfirm={() => act.mutate("end")}>{t("series.end")}</ConfirmButton>
        </>
      ) : null}>
        <div className="row"><Badge value={s.status} /><span className="muted"><Rule s={s} /></span></div>
      </PageHeader>
      <Card title={t("series.occurrences")}>
        <DataTable caption={t("series.occurrences")} rows={s.occurrences} rowKey={(o) => o.id} columns={[
          { header: t("events.colWhen"), cell: (o) => <Link to={`/events/${o.id}`}><TimeRange start={o.starts_at} end={o.ends_at} /></Link> },
          { header: t("common.status"), cell: (o) => <>
            <Badge value={o.status} /> {o.is_exception ? <span className="muted small">({t("series.exception")})</span> : null}
          </> },
        ]} />
      </Card>
      {dialog === "edit" ? <EditSeries s={s} onClose={() => setDialog(null)} /> : null}
      {dialog === "invite" ? (
        <InviteDialog title={t("series.invite")} path={`event-series/${s.id}/invitations`} invalidate={["series"]} onClose={() => setDialog(null)} />
      ) : null}
    </>
  );
}

function EditSeries({ s, onClose }: { s: SeriesOut; onClose: () => void }) {
  const { t } = useI18n();
  const { tz } = useOrgFormat();
  const changed = useEventsChanged();
  const initial = (x: SeriesOut) => ({ title: x.title, description: "", time: "", duration: String(x.duration_minutes), fromDate: "" });
  const [f, setF] = useState(() => initial(s));
  const guard = useVersionGuard(s, {
    path: `event-series/${s.id}`, queryKey: ["series", s.id], message: t("series.conflictNotice"), refill: (latest) => setF(initial(latest)),
  });
  const toast = useToast();
  const minutes = Number(f.duration);
  const durationOk = Number.isInteger(minutes) && minutes >= 5 && minutes <= MAX_DURATION;
  const save = useMutation({
    // Only changed fields: an omitted field keeps each occurrence's value.
    mutationFn: () => patch(`event-series/${s.id}`, {
      ...(f.title.trim() !== guard.base.title ? { title: f.title.trim() } : {}),
      ...(f.description ? { description: f.description } : {}),
      ...(f.time ? { start_time: f.time } : {}),
      ...(Number(f.duration) !== guard.base.duration_minutes ? { duration_minutes: Number(f.duration) } : {}),
      ...(f.fromDate ? { from_date: f.fromDate } : {}),
    }, guard.ifMatch),
    onSuccess: () => {
      toast(t("series.updated"));
      changed();
      onClose();
    },
    onError: (e) => { guard.caught(e); },
  });
  return (
    <Dialog open title={t("series.edit")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={guard.conflict || !f.title.trim() || !durationOk} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
      </>
    }>
      <p className="muted small">{t("series.editHint")}</p>
      {guard.notice ?? (save.error ? <div className="notice bad" role="alert">{errorMessage(save.error)}</div> : null)}
      <TextInput label={t("events.fieldTitle")} required value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} />
      <TextArea label={t("events.fieldDescription")} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
      <TextInput label={t("series.startTime", { tz })} type="time" value={f.time} onChange={(e) => setF({ ...f, time: e.target.value })} />
      <TextInput label={t("builder.duration")} type="number" min={5} value={f.duration} onChange={(e) => setF({ ...f, duration: e.target.value })}
        error={durationOk ? null : t("builder.errDuration")} />
      <TextInput label={t("series.fromDate")} type="date" value={f.fromDate} onChange={(e) => setF({ ...f, fromDate: e.target.value })} />
    </Dialog>
  );
}
