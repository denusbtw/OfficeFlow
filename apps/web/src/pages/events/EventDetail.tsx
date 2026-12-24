import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { downloadFile, errorMessage, get, patch, post } from "../../api/client";
import type { Booking, EventT, FinanceRequest, FoodSession, Page, ParticipantsPage } from "../../api/types";
import { useOrgFormat, useSession, type Session } from "../../app/session";
import { addMinutes, isoToZoned, zonedToIso } from "../../app/time";
import { enumLabel, useI18n, type MessageKey } from "../../i18n";
import { DateTime, Money, TimeRange } from "../../ui/format";
import {
  Badge, Button, Card, Dialog, Loading, PageHeader, Query, SelectInput, TabPanel, Tabs, TextArea, TextInput, useToast,
} from "../../ui/ui";
import { useVersionGuard } from "../../ui/useVersionGuard";
import { Agenda } from "./Agenda";
import { approvalForAll, isWebLink } from "./labels";
import { Attendance } from "./Attendance";
import { Guests } from "./Guests";
import { Participants } from "./Participants";
import { useEventsChanged } from "./refresh";
import { Report } from "./Report";
import "./events.css";

export type Transition = "submit" | "approve" | "reject" | "revise" | "publish" | "start" | "complete" | "cancel";

const FROM: Record<Transition, string[]> = {
  submit: ["DRAFT"],
  approve: ["PENDING_APPROVAL"],
  reject: ["PENDING_APPROVAL"],
  revise: ["REJECTED"],
  publish: ["DRAFT", "APPROVED"],
  start: ["SCHEDULED"],
  complete: ["ACTIVE"],
  cancel: ["DRAFT", "PENDING_APPROVAL", "APPROVED", "REJECTED", "SCHEDULED", "ACTIVE"],
};
export const EDITABLE = ["DRAFT", "REJECTED"];
/** Published and approved events move as a whole, with their bookings and food orders. */
export const RESCHEDULABLE = ["APPROVED", "SCHEDULED"];
export const INVITABLE = ["DRAFT", "PENDING_APPROVAL", "APPROVED", "SCHEDULED"];

/**
 * The transitions this user may see for this event. Mirrors the server's state machine and
 * authorization; the server still decides, so a hidden button is a convenience, not a control.
 */
export function availableTransitions(ev: Pick<EventT, "status" | "organizer_user_id" | "requires_approval">,
  userId: string, can: (p: string) => boolean): Transition[] {
  const organizer = ev.organizer_user_id === userId;
  const manage = organizer || can("events.update");
  return (Object.keys(FROM) as Transition[]).filter((a) => {
    if (!FROM[a].includes(ev.status)) return false;
    switch (a) {
      case "approve":
      case "reject":
        return can("events.approve") && !organizer;
      case "submit":
        return manage && ev.requires_approval;
      case "publish":
        return (organizer || can("events.publish")) && (ev.status === "APPROVED" || !ev.requires_approval);
      case "cancel":
        return organizer || can("events.cancel");
      default:
        return manage;
    }
  });
}

const LABEL: Record<Transition, MessageKey> = {
  submit: "events.actSubmit", approve: "events.actApprove", reject: "events.actReject", revise: "events.actRevise",
  publish: "events.actPublish", start: "events.actStart", complete: "events.actComplete", cancel: "events.actCancel",
};

export function EventDetail() {
  const { id = "" } = useParams();
  const s = useSession();
  const q = useQuery({ queryKey: ["event", id], queryFn: () => get<EventT>(`events/${id}`) });
  return (
    <Query q={q}>
      {(ev) => <EventView key={ev.id} ev={ev} s={s} />}
    </Query>
  );
}

type Tab = "overview" | "participants" | "agenda" | "guests" | "attendance";

function EventView({ ev, s }: { ev: EventT; s: Session }) {
  const { t, locale } = useI18n();
  const changed = useEventsChanged();
  const toast = useToast();
  const [reasonFor, setReasonFor] = useState<null | "reject" | "cancel">(null);
  const [reason, setReason] = useState("");
  const [editing, setEditing] = useState(false);
  const [moving, setMoving] = useState(false);
  const [tab, setTab] = useState<Tab>("overview");
  const organizer = ev.organizer_user_id === s.me.user.id;
  const manage = organizer || s.can("events.update");
  const needsApproval = ev.requires_approval || approvalForAll(s.modules);
  const actions = availableTransitions({ ...ev, requires_approval: needsApproval }, s.me.user.id, s.can);

  const transition = useMutation({
    mutationFn: ({ action, reason }: { action: Transition; reason?: string }) =>
      post<EventT>(`events/${ev.id}/${action}`, reason ? { reason } : undefined),
    onSuccess: (updated, v) => {
      changed(updated);
      toast(t("events.transitionDone", { action: t(LABEL[v.action]), status: enumLabel(updated.status, locale) }));
      setReasonFor(null);
    },
    onError: (e) => {
      toast(errorMessage(e), "bad");
      // A refusal often means that another person changed the event first.
      changed();
    },
  });

  const archive = useMutation({
    mutationFn: () => post<EventT>(`events/${ev.id}/${ev.archived_at ? "unarchive" : "archive"}`),
    onSuccess: (updated) => {
      changed(updated);
      toast(t(updated.archived_at ? "events.archivedDone" : "events.unarchivedDone"));
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const askReason = (action: "reject" | "cancel") => {
    setReason("");
    setReasonFor(action);
  };

  const tabs: { id: Tab; label: string }[] = [
    { id: "overview", label: t("events.tabOverview") },
    { id: "participants", label: t("events.tabParticipants") },
    { id: "agenda", label: t("events.tabAgenda") },
    { id: "guests", label: t("events.tabGuests") },
    ...(manage ? [{ id: "attendance" as const, label: t("events.tabAttendance") }] : []),
  ];

  return (
    <>
      <div className="event-breadcrumb"><Link className="page-link" to="/events">{t("events.title")}</Link><span aria-hidden="true">/</span><span>{ev.title}</span></div>
      <PageHeader title={ev.title} actions={
        <>
          {EDITABLE.includes(ev.status) && manage
            ? <Button onClick={() => setEditing(true)}>{t("common.edit")}</Button> : null}
          {RESCHEDULABLE.includes(ev.status) && manage
            ? <Button onClick={() => setMoving(true)}>{t("events.reschedule")}</Button> : null}
          <Button variant="ghost" onClick={() => void downloadFile(`events/${ev.id}/export.ics`, `event-${ev.id.slice(0, 8)}.ics`).catch((e) => toast(errorMessage(e), "bad"))}>
            {t("common.downloadIcs")}
          </Button>
          {actions.filter((a) => a !== "cancel" && a !== "reject").map((a) => (
            <Button key={a} variant={a === "approve" || a === "publish" ? "primary" : "secondary"}
              busy={transition.isPending && transition.variables?.action === a}
              onClick={() => transition.mutate({ action: a })}>{t(LABEL[a])}</Button>
          ))}
          {manage && ["COMPLETED", "CANCELLED"].includes(ev.status)
            ? <Button busy={archive.isPending} onClick={() => archive.mutate()}>{t(ev.archived_at ? "events.unarchive" : "events.archive")}</Button> : null}
          {actions.includes("reject") ? <Button variant="danger" onClick={() => askReason("reject")}>{t("events.actReject")}</Button> : null}
          {actions.includes("cancel") ? <Button variant="danger" onClick={() => askReason("cancel")}>{t("events.actCancel")}</Button> : null}
        </>
      }>
        <div className="row"><Badge value={ev.status} /><span className="event-category">{enumLabel(ev.category, locale)}</span>{ev.archived_at ? <span className="muted">· {t("events.archived")}</span> : null}</div>
      </PageHeader>
      {moving ? <Reschedule ev={ev} onClose={() => setMoving(false)} /> : null}
      {ev.status_reason ? <div className="notice warn">{t("events.statusReason", { reason: ev.status_reason })}</div> : null}
      {ev.series_id ? (
        <div className="notice">
          {manage ? <Link to={`/events/series/${ev.series_id}`}>{t("events.partOfSeries")}</Link> : t("events.partOfSeries")}
          {ev.is_exception ? <> · {t("events.exception")}</> : null}
        </div>
      ) : null}
      <Tabs idPrefix="event" label={t("events.sections")} tabs={tabs} value={tab} onChange={setTab} />

      <TabPanel idPrefix="event" id="overview" active={tab === "overview"}>
        <div className="event-detail-grid">
          <Card title={t("events.details")} className="event-detail-card">
            <dl className="dl">
              <dt>{t("events.when")}</dt><dd><TimeRange start={ev.starts_at} end={ev.ends_at} /> <span className="muted small">({ev.timezone})</span></dd>
              <dt>{t("events.where")}</dt><dd>{enumLabel(ev.location_mode, locale)} {ev.location_text ?? ""} {ev.online_url ? <a href={ev.online_url} rel="noreferrer noopener" target="_blank">{t("events.onlineLink")}</a> : null}</dd>
              <dt>{t("events.visibility")}</dt><dd>{enumLabel(ev.visibility, locale)}</dd>
              <dt>{t("events.capacity")}</dt><dd>{ev.capacity ?? "—"}</dd>
              {ev.registration_deadline ? <><dt>{t("events.deadline")}</dt><dd><DateTime iso={ev.registration_deadline} /></dd></> : null}
              <dt>{t("events.approval")}</dt><dd>{needsApproval ? t("events.approvalRequired") : t("events.approvalNotRequired")}</dd>
            </dl>
            {ev.description ? <p className="pre">{ev.description}</p> : null}
          </Card>
          <div className="stack">
            {ev.capabilities.includes("rsvp") ? <Rsvp ev={ev} /> : null}
            <SelfCheckIn ev={ev} />
            <Linked ev={ev} s={s} />
          </div>
        </div>
      </TabPanel>
      <TabPanel idPrefix="event" id="participants" active={tab === "participants"}>
        <Participants ev={ev} canInvite={manage && INVITABLE.includes(ev.status)} canRemove={manage} />
      </TabPanel>
      <TabPanel idPrefix="event" id="agenda" active={tab === "agenda"}>
        <Agenda ev={ev} canEdit={manage && !["COMPLETED", "CANCELLED"].includes(ev.status)} />
      </TabPanel>
      <TabPanel idPrefix="event" id="guests" active={tab === "guests"}>
        <Guests ev={ev} canAdd={manage && INVITABLE.includes(ev.status)} canCheckIn={manage && ["SCHEDULED", "ACTIVE"].includes(ev.status)} />
      </TabPanel>
      <TabPanel idPrefix="event" id="attendance" active={tab === "attendance"}>
        <Report ev={ev} />
        <Attendance ev={ev} />
      </TabPanel>

      <Dialog open={reasonFor !== null} title={reasonFor === "reject" ? t("events.rejectTitle") : t("events.cancelTitle")}
        onClose={() => setReasonFor(null)} footer={
          <>
            <Button onClick={() => setReasonFor(null)}>{t("common.back")}</Button>
            <Button variant="danger" busy={transition.isPending}
              disabled={reasonFor === "reject" && !reason.trim()}
              onClick={() => reasonFor && transition.mutate({ action: reasonFor, reason: reason.trim() || undefined })}>
              {reasonFor === "reject" ? t("events.actReject") : t("events.actCancel")}
            </Button>
          </>
        }>
        <TextArea label={reasonFor === "reject" ? t("events.rejectReason") : t("events.cancelReason")}
          value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
      </Dialog>
      {editing ? <EditEvent ev={ev} onClose={() => setEditing(false)} /> : null}
    </>
  );
}

function Reschedule({ ev, onClose }: { ev: EventT; onClose: () => void }) {
  const { t } = useI18n();
  const changed = useEventsChanged();
  const toast = useToast();
  const guard = useVersionGuard(ev, {
    path: `events/${ev.id}`, queryKey: ["event", ev.id], message: t("events.conflictNotice"),
    refill: (latest) => { setStarts(isoToZoned(latest.starts_at, ev.timezone)); setEnds(isoToZoned(latest.ends_at, ev.timezone)); },
  });
  const [starts, setStarts] = useState(() => isoToZoned(ev.starts_at, ev.timezone));
  const [ends, setEnds] = useState(() => isoToZoned(ev.ends_at, ev.timezone));
  const [reason, setReason] = useState("");
  const from = starts ? zonedToIso(starts, ev.timezone) : "";
  const to = ends ? zonedToIso(ends, ev.timezone) : "";
  const move = useMutation({
    mutationFn: () => post<EventT>(`events/${ev.id}/reschedule`,
      { starts_at: from, ends_at: to, reason: reason.trim() || null }, guard.ifMatch),
    onSuccess: (u) => {
      changed(u);
      toast(t("events.rescheduled"));
      onClose();
    },
    onError: (e) => { if (!guard.caught(e)) toast(errorMessage(e), "bad"); },
  });
  return (
    <Dialog open title={t("events.reschedule")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" busy={move.isPending} disabled={guard.conflict || !from || !to || to <= from} onClick={() => move.mutate()}>{t("events.reschedule")}</Button>
      </>
    }>
      {guard.notice}
      <p className="muted">{t("events.rescheduleHint")}</p>
      <TextInput label={t("events.newStart")} type="datetime-local" value={starts} onChange={(e) => setStarts(e.target.value)} />
      <TextInput label={t("events.newEnd")} type="datetime-local" value={ends} onChange={(e) => setEnds(e.target.value)} />
      <TextArea label={t("events.rescheduleReason")} value={reason} onChange={(e) => setReason(e.target.value)} />
    </Dialog>
  );
}

function EditEvent({ ev, onClose }: { ev: EventT; onClose: () => void }) {
  const { t } = useI18n();
  const changed = useEventsChanged();
  const toast = useToast();
  const { tz } = useOrgFormat();
  const initial = (x: EventT) => ({
    title: x.title, description: x.description, start: isoToZoned(x.starts_at, tz), end: isoToZoned(x.ends_at, tz),
    capacity: x.capacity?.toString() ?? "", location: x.location_text ?? "", mode: x.location_mode,
    url: x.online_url ?? "", visibility: x.visibility,
    deadline: x.registration_deadline ? isoToZoned(x.registration_deadline, tz) : "",
  });
  const [f, setF] = useState(() => initial(ev));
  const guard = useVersionGuard(ev, {
    path: `events/${ev.id}`, queryKey: ["event", ev.id], message: t("events.conflictNotice"), refill: (latest) => setF(initial(latest)),
  });
  const starts = zonedToIso(f.start, tz);
  const ends = zonedToIso(f.end, tz);
  const periodOk = !!starts && !!ends && ends > starts;
  const linkOk = f.mode === "ONSITE" || isWebLink(f.url);
  const save = useMutation({
    mutationFn: () => patch<EventT>(`events/${ev.id}`, {
      title: f.title.trim(), description: f.description, starts_at: starts, ends_at: ends,
      capacity: f.capacity ? Number(f.capacity) : null,
      location_mode: f.mode, location_text: f.mode === "ONLINE" ? null : f.location || null,
      online_url: f.mode === "ONSITE" ? null : f.url || null,
      visibility: f.visibility,
      registration_deadline: f.deadline ? zonedToIso(f.deadline, tz) : null,
    }, guard.ifMatch),
    onSuccess: (u) => {
      changed(u);
      toast(t("events.saved"));
      onClose();
    },
    onError: (e) => { guard.caught(e); },
  });
  return (
    <Dialog open title={t("events.editTitle")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" busy={save.isPending} disabled={guard.conflict || !f.title.trim() || !periodOk || !linkOk} onClick={() => save.mutate()}>{t("common.save")}</Button>
      </>
    }>
      <div className="stack">
        {guard.notice ?? (save.error ? <div className="notice bad" role="alert">{errorMessage(save.error)}</div> : null)}
        <TextInput label={t("events.fieldTitle")} required value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} />
        <TextArea label={t("events.fieldDescription")} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
        <TextInput label={t("events.fieldStarts", { tz })} type="datetime-local" value={f.start} onChange={(e) => setF({ ...f, start: e.target.value })} />
        <TextInput label={t("events.fieldEnds", { tz })} type="datetime-local" value={f.end} onChange={(e) => setF({ ...f, end: e.target.value })}
          error={periodOk ? null : t("events.endAfterStart")} />
        <TextInput label={t("events.fieldCapacity")} type="number" min={1} value={f.capacity} onChange={(e) => setF({ ...f, capacity: e.target.value })} />
        <SelectInput label={t("events.fieldVisibility")} value={f.visibility} onChange={(e) => setF({ ...f, visibility: e.target.value })}>
          <option value="ORGANIZATION">{t("events.visOrganization")}</option>
          {ev.department_id ? <option value="DEPARTMENT">{t("events.visDepartment")}</option> : null}
          <option value="INVITE_ONLY">{t("events.visInvite")}</option>
        </SelectInput>
        <SelectInput label={t("events.fieldLocationMode")} value={f.mode} onChange={(e) => setF({ ...f, mode: e.target.value })}>
          <option value="ONSITE">{t("events.locOnsite")}</option>
          <option value="ONLINE">{t("events.locOnline")}</option>
          <option value="HYBRID">{t("events.locHybrid")}</option>
        </SelectInput>
        {f.mode !== "ONLINE" ? <TextInput label={t("events.fieldPlace")} value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} /> : null}
        {f.mode !== "ONSITE" ? <TextInput label={t("events.fieldLink")} type="url" value={f.url} onChange={(e) => setF({ ...f, url: e.target.value })}
          error={linkOk ? null : t("events.errLink")} /> : null}
        {ev.capabilities.includes("rsvp") ? <TextInput label={t("events.fieldDeadline", { tz })} type="datetime-local" value={f.deadline} onChange={(e) => setF({ ...f, deadline: e.target.value })} /> : null}
      </div>
    </Dialog>
  );
}

/** The list cannot be filtered by person, so read it page by page until the person is found. */
async function findParticipant(eventId: string, userId: string) {
  const limit = 200;
  for (let offset = 0; ; offset += limit) {
    const p = await get<ParticipantsPage>(`events/${eventId}/participants`, { limit, offset });
    const me = p.items.find((x) => x.user_id === userId) ?? null;
    if (me || !p.items.length || offset + limit >= p.total) return { me, summary: p.summary };
  }
}

function useMyParticipation(ev: EventT) {
  const s = useSession();
  const userId = s.me.user.id;
  const q = useQuery({
    queryKey: ["event", ev.id, "participants", "me"], queryFn: () => findParticipant(ev.id, userId),
  });
  return { q, me: q.data?.me };
}

/** Why this person cannot respond, although responses are open. */
function rsvpRefusal(ev: EventT, status: string | undefined): MessageKey | null {
  if (status === "CANCELLED") return "events.participationCancelled";
  return !status && ev.visibility === "INVITE_ONLY" ? "events.invitedOnly" : null;
}

type Choice = "ACCEPTED" | "DECLINED" | "TENTATIVE";

function Rsvp({ ev }: { ev: EventT }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const { q, me } = useMyParticipation(ev);
  const rsvp = useMutation({
    mutationFn: ({ status, waitlist }: { status: Choice; waitlist?: boolean }) =>
      post(`events/${ev.id}/rsvp`, waitlist ? { status, waitlist: true } : { status }),
    onSuccess: () => {
      toast(t("events.responseSaved"));
      void qc.invalidateQueries({ queryKey: ["event", ev.id] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const title = t("events.response");
  if (ev.status !== "SCHEDULED") {
    return <Card title={title}>{me ? <p>{t("events.current")} <Badge value={me.rsvp_status} /></p> : null}<p className="muted">{t("events.responsesClosedStatus")}</p></Card>;
  }
  if (new Date(ev.registration_deadline ?? ev.starts_at) <= new Date()) {
    return <Card title={title}>{me ? <p>{t("events.current")} <Badge value={me.rsvp_status} /></p> : null}<p className="muted">{t("events.responsesClosedDeadline")}</p></Card>;
  }
  if (q.isPending) return <Card title={title}><Loading /></Card>;
  const refusal = rsvpRefusal(ev, me?.rsvp_status);
  if (refusal && !q.error) return <Card title={title}><p className="muted">{t(refusal)}</p></Card>;
  const full = ev.capacity != null && (q.data?.summary.ACCEPTED ?? 0) >= ev.capacity && me?.rsvp_status !== "ACCEPTED";
  return (
    <Card title={title}>
      {me ? <p>{t("events.current")} <Badge value={me.rsvp_status} /></p> : <p className="muted">{t("events.notResponded")}</p>}
      {full ? <p className="notice warn">{me?.rsvp_status === "WAITLISTED" ? t("events.onWaitlist") : t("events.full")}</p> : null}
      <div className="row" role="group" aria-label={t("events.rsvpGroup")}>
        {(["ACCEPTED", "TENTATIVE", "DECLINED"] as const).filter((x) => !(full && x === "ACCEPTED")).map((x) => (
          <Button key={x} variant={me?.rsvp_status === x ? "primary" : "secondary"} aria-pressed={me?.rsvp_status === x}
            busy={rsvp.isPending && rsvp.variables?.status === x} onClick={() => rsvp.mutate({ status: x })}>
            {t(x === "ACCEPTED" ? "events.going" : x === "TENTATIVE" ? "events.maybe" : "events.notGoing")}
          </Button>
        ))}
        {full && me?.rsvp_status !== "WAITLISTED" ? (
          <Button variant="primary" busy={rsvp.isPending && rsvp.variables?.waitlist}
            onClick={() => rsvp.mutate({ status: "ACCEPTED", waitlist: true })}>{t("events.joinWaitlist")}</Button>
        ) : null}
      </div>
    </Card>
  );
}

function SelfCheckIn({ ev }: { ev: EventT }) {
  const { t, locale } = useI18n();
  const toast = useToast();
  const qc = useQueryClient();
  const [params] = useSearchParams();
  const [qrToken, setQrToken] = useState(() => params.get("checkin") ?? "");
  const { me } = useMyParticipation(ev);
  const checkIn = useMutation({
    mutationFn: () => post<{ status: string }>(`events/${ev.id}/check-in`),
    onSuccess: (r) => {
      toast(t("events.checkedIn", { status: enumLabel(r.status, locale) }));
      void qc.invalidateQueries({ queryKey: ["event", ev.id] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const qrCheckIn = useMutation({
    mutationFn: () => post<{ status: string; already_checked_in?: boolean }>(`events/${ev.id}/check-in/qr`, { token: qrToken.trim() }),
    onSuccess: (r) => {
      toast(r.already_checked_in ? t("events.qrAlready") : t("events.checkedIn", { status: enumLabel(r.status, locale) }));
      void qc.invalidateQueries({ queryKey: ["event", ev.id] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const now = new Date().toISOString();
  const open = ["SCHEDULED", "ACTIVE"].includes(ev.status) && now >= addMinutes(ev.starts_at, -30) && now < addMinutes(ev.ends_at, 0);
  const excluded = me && ["DECLINED", "CANCELLED", "WAITLISTED"].includes(me.rsvp_status);
  if (!open || excluded || (!me && ev.visibility === "INVITE_ONLY")) return null;
  const doneStatus = checkIn.data?.status ?? qrCheckIn.data?.status;
  return (
    <Card title={t("events.attendance")}>
      {doneStatus ? <p><Badge value={doneStatus} /></p> : (
        <div className="stack">
          <div>
            <Button variant="primary" busy={checkIn.isPending} onClick={() => checkIn.mutate()}>{t("events.checkIn")}</Button>
          </div>
          <div className="form-row">
            <TextInput label={t("events.qrCheckInLabel")} value={qrToken} onChange={(e) => setQrToken(e.target.value)} />
            <Button disabled={qrToken.trim().length < 16} busy={qrCheckIn.isPending} onClick={() => qrCheckIn.mutate()}>
              {t("events.qrCheckInBtn")}
            </Button>
          </div>
        </div>
      )}
    </Card>
  );
}

function Linked({ ev, s }: { ev: EventT; s: Session }) {
  const { t } = useI18n();
  const bookings = useQuery({
    queryKey: ["bookings", "event", ev.id],
    queryFn: () => get<Page<Booking>>("bookings", { event_id: ev.id, limit: 20 }),
    enabled: s.moduleOn("booking") && ev.capabilities.includes("booking"),
  });
  const food = useQuery({
    queryKey: ["food", "sessions"], queryFn: () => get<FoodSession[]>("food/sessions"),
    enabled: s.moduleOn("food") && ev.capabilities.includes("food"),
  });
  const finance = useQuery({
    queryKey: ["finance", "requests", "event", ev.id],
    queryFn: () => get<Page<FinanceRequest>>("finance/requests", { event_id: ev.id, limit: 20 }),
    enabled: s.moduleOn("finance") && ev.capabilities.includes("finance"),
  });
  const sessions = (food.data ?? []).filter((f) => f.event_id === ev.id);
  if (!bookings.data?.items.length && !sessions.length && !finance.data?.items.length) return null;
  return (
    <Card title={t("events.linked")}>
      <ul className="list">
        {bookings.data?.items.map((b) => (
          <li key={b.id}>{t("events.roomBooking")} <Badge value={b.status} /> <TimeRange start={b.starts_at} end={b.ends_at} /></li>
        ))}
        {sessions.map((f) => (
          <li key={f.id}><Link to={`/food/${f.id}`}>{t("events.foodOrder", { title: f.title })}</Link> <Badge value={f.status} /></li>
        ))}
        {finance.data?.items.map((r) => (
          <li key={r.id}><Link to={`/finance/${r.id}`}>{t("events.expense", { title: r.title })}</Link> <Money minor={r.estimated_amount_minor} currency={r.currency} /> <Badge value={r.status} /></li>
        ))}
      </ul>
    </Card>
  );
}
