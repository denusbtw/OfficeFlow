import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { errorMessage, get, patch, post } from "../../api/client";
import type { Booking, Department, EventT, FinanceRequest, FoodSession, Member, Page, ParticipantsPage } from "../../api/types";
import { useOrgFormat, useSession, type Session } from "../../app/session";
import { isoToZoned, zonedToIso } from "../../app/time";
import { useI18n } from "../../i18n";
import { DateTime, Money, TimeRange } from "../../ui/format";
import {
  Badge, Button, Card, Dialog, ErrorState, Loading, PageHeader, Query, TextArea, TextInput, useToast,
} from "../../ui/ui";

export type Transition = "submit" | "approve" | "reject" | "revise" | "publish" | "start" | "complete" | "cancel";

const FROM: Record<Transition, string[]> = {
  submit: ["DRAFT"],
  approve: ["PENDING_APPROVAL"],
  reject: ["PENDING_APPROVAL"],
  revise: ["REJECTED"],
  publish: ["DRAFT", "APPROVED"],
  start: ["SCHEDULED"],
  complete: ["ACTIVE"],
  cancel: ["DRAFT", "PENDING_APPROVAL", "APPROVED", "SCHEDULED", "ACTIVE"],
};
export const EDITABLE = ["DRAFT", "REJECTED"];
export const INVITABLE = ["DRAFT", "PENDING_APPROVAL", "APPROVED", "SCHEDULED"];
const RSVP_OPEN = ["SCHEDULED", "ACTIVE"];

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

const LABEL: Record<Transition, string> = {
  submit: "Submit for approval", approve: "Approve", reject: "Reject", revise: "Return to draft",
  publish: "Publish", start: "Start", complete: "Complete", cancel: "Cancel event",
};

export function EventDetail() {
  const { id = "" } = useParams();
  const s = useSession();
  const q = useQuery({ queryKey: ["event", id], queryFn: () => get<EventT>(`events/${id}`) });
  return (
    <Query q={q}>
      {(ev) => <EventView ev={ev} s={s} />}
    </Query>
  );
}

function EventView({ ev, s }: { ev: EventT; s: Session }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [reasonFor, setReasonFor] = useState<null | "reject" | "cancel">(null);
  const [reason, setReason] = useState("");
  const [editing, setEditing] = useState(false);
  const organizer = ev.organizer_user_id === s.me.user.id;
  const actions = availableTransitions(ev, s.me.user.id, s.can);

  const transition = useMutation({
    mutationFn: ({ action, reason }: { action: Transition; reason?: string }) =>
      post<EventT>(`events/${ev.id}/${action}`, reason ? { reason } : undefined),
    onSuccess: (updated, v) => {
      qc.setQueryData(["event", ev.id], updated);
      void qc.invalidateQueries({ queryKey: ["events"] });
      toast(`${LABEL[v.action]}: ${updated.status.replaceAll("_", " ").toLowerCase()}`);
      setReasonFor(null);
      setReason("");
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  return (
    <>
      <PageHeader title={ev.title} actions={
        <>
          {EDITABLE.includes(ev.status) && (organizer || s.can("events.update"))
            ? <Button onClick={() => setEditing(true)}>Edit</Button> : null}
          {actions.filter((a) => a !== "cancel" && a !== "reject").map((a) => (
            <Button key={a} variant={a === "approve" || a === "publish" ? "primary" : "secondary"}
              busy={transition.isPending && transition.variables?.action === a}
              onClick={() => transition.mutate({ action: a })}>{LABEL[a]}</Button>
          ))}
          {actions.includes("reject") ? <Button variant="danger" onClick={() => setReasonFor("reject")}>Reject</Button> : null}
          {actions.includes("cancel") ? <Button variant="danger" onClick={() => setReasonFor("cancel")}>Cancel event</Button> : null}
        </>
      }>
        <div className="row"><Badge value={ev.status} /><span className="muted">{ev.category}</span></div>
      </PageHeader>
      {ev.status_reason ? <div className="notice warn">Reason: {ev.status_reason}</div> : null}
      <div className="grid-2">
        <Card title="Details">
          <dl className="dl">
            <dt>When</dt><dd><TimeRange start={ev.starts_at} end={ev.ends_at} /> <span className="muted small">({ev.timezone})</span></dd>
            <dt>Where</dt><dd>{ev.location_mode.toLowerCase()} {ev.location_text ?? ""} {ev.online_url ? <a href={ev.online_url} rel="noreferrer noopener" target="_blank">online link</a> : null}</dd>
            <dt>Visibility</dt><dd>{ev.visibility.replaceAll("_", " ").toLowerCase()}</dd>
            <dt>Capacity</dt><dd>{ev.capacity ?? "—"}</dd>
            {ev.registration_deadline ? <><dt>Registration closes</dt><dd><DateTime iso={ev.registration_deadline} /></dd></> : null}
            <dt>Approval</dt><dd>{ev.requires_approval ? "Required" : "Not required"}</dd>
          </dl>
          {ev.description ? <p className="pre">{ev.description}</p> : null}
        </Card>
        <div className="stack">
          {ev.capabilities.includes("rsvp") ? <Rsvp ev={ev} /> : null}
          <Linked ev={ev} s={s} />
        </div>
      </div>
      <Participants ev={ev} canInvite={organizer && INVITABLE.includes(ev.status)} />

      <Dialog open={reasonFor !== null} title={reasonFor === "reject" ? "Reject event" : "Cancel event"}
        onClose={() => setReasonFor(null)} footer={
          <>
            <Button onClick={() => setReasonFor(null)}>Close</Button>
            <Button variant="danger" busy={transition.isPending}
              disabled={reasonFor === "reject" && !reason.trim()}
              onClick={() => reasonFor && transition.mutate({ action: reasonFor, reason: reason.trim() || undefined })}>
              {reasonFor === "reject" ? "Reject" : "Cancel event"}
            </Button>
          </>
        }>
        <TextArea label={reasonFor === "reject" ? "Reason (shown to the organizer)" : "Reason (optional, shown to participants)"}
          value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
      </Dialog>
      {editing ? <EditEvent ev={ev} onClose={() => setEditing(false)} /> : null}
    </>
  );
}

function EditEvent({ ev, onClose }: { ev: EventT; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { tz } = useOrgFormat();
  const [f, setF] = useState({
    title: ev.title, description: ev.description, start: isoToZoned(ev.starts_at, tz), end: isoToZoned(ev.ends_at, tz),
    capacity: ev.capacity?.toString() ?? "", location: ev.location_text ?? "",
  });
  const [err, setErr] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => {
      const starts = zonedToIso(f.start, tz);
      const ends = zonedToIso(f.end, tz);
      if (ends <= starts) throw new Error("The end must be after the start.");
      return patch<EventT>(`events/${ev.id}`, {
        title: f.title.trim(), description: f.description, starts_at: starts, ends_at: ends,
        capacity: f.capacity ? Number(f.capacity) : null, location_text: f.location || null,
      }, { headers: { "If-Match": `"${ev.version}"` } });
    },
    onSuccess: (u) => {
      qc.setQueryData(["event", ev.id], u);
      toast("Saved");
      onClose();
    },
    onError: (e) => {
      // 412: someone else changed the event since it was loaded.
      setErr(errorMessage(e));
      void qc.invalidateQueries({ queryKey: ["event", ev.id] });
    },
  });
  return (
    <Dialog open title="Edit event" onClose={onClose} footer={
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" busy={save.isPending} disabled={!f.title.trim()} onClick={() => save.mutate()}>Save</Button>
      </>
    }>
      <div className="stack">
        {err ? <div className="notice bad" role="alert">{err}</div> : null}
        <TextInput label="Title" required value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} />
        <TextArea label="Description" value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
        <TextInput label={`Starts (${tz})`} type="datetime-local" value={f.start} onChange={(e) => setF({ ...f, start: e.target.value })} />
        <TextInput label={`Ends (${tz})`} type="datetime-local" value={f.end} onChange={(e) => setF({ ...f, end: e.target.value })} />
        <TextInput label="Capacity" type="number" min={1} value={f.capacity} onChange={(e) => setF({ ...f, capacity: e.target.value })} />
        <TextInput label="Location" value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} />
      </div>
    </Dialog>
  );
}

function Rsvp({ ev }: { ev: EventT }) {
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const mine = useQuery({
    queryKey: ["event", ev.id, "participants", "me"],
    queryFn: () => get<ParticipantsPage>(`events/${ev.id}/participants`, { limit: 200 }),
  });
  const me = mine.data?.items.find((p) => p.user_id === s.me.user.id);
  const rsvp = useMutation({
    mutationFn: (status: "ACCEPTED" | "DECLINED" | "TENTATIVE") => post(`events/${ev.id}/rsvp`, { status }),
    onSuccess: () => {
      toast("Response saved");
      void qc.invalidateQueries({ queryKey: ["event", ev.id] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  if (!RSVP_OPEN.includes(ev.status)) {
    return <Card title="Your response"><p className="muted">Responses open once the event is published.</p></Card>;
  }
  return (
    <Card title="Your response">
      {me ? <p>Current: <Badge value={me.rsvp_status} /></p> : <p className="muted">You have not responded yet.</p>}
      <div className="row" role="group" aria-label="RSVP">
        {(["ACCEPTED", "TENTATIVE", "DECLINED"] as const).map((x) => (
          <Button key={x} variant={me?.rsvp_status === x ? "primary" : "secondary"} aria-pressed={me?.rsvp_status === x}
            busy={rsvp.isPending && rsvp.variables === x} onClick={() => rsvp.mutate(x)}>
            {x === "ACCEPTED" ? "Going" : x === "TENTATIVE" ? "Maybe" : "Not going"}
          </Button>
        ))}
      </div>
    </Card>
  );
}

function Linked({ ev, s }: { ev: EventT; s: Session }) {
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
    <Card title="Linked">
      <ul className="list">
        {bookings.data?.items.map((b) => (
          <li key={b.id}>Room booking <Badge value={b.status} /> <TimeRange start={b.starts_at} end={b.ends_at} /></li>
        ))}
        {sessions.map((f) => (
          <li key={f.id}><Link to={`/food/${f.id}`}>Food order: {f.title}</Link> <Badge value={f.status} /></li>
        ))}
        {finance.data?.items.map((r) => (
          <li key={r.id}><Link to={`/finance/${r.id}`}>Expense: {r.title}</Link> <Money minor={r.estimated_amount_minor} currency={r.currency} /> <Badge value={r.status} /></li>
        ))}
      </ul>
    </Card>
  );
}

function Participants({ ev, canInvite }: { ev: EventT; canInvite: boolean }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [inviting, setInviting] = useState(false);
  const [users, setUsers] = useState<string[]>([]);
  const [depts, setDepts] = useState<string[]>([]);
  const q = useQuery({
    queryKey: ["event", ev.id, "participants"],
    queryFn: () => get<ParticipantsPage>(`events/${ev.id}/participants`, { limit: 200 }),
  });
  const members = useQuery({
    queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }),
    enabled: inviting,
  });
  const departments = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments"), enabled: inviting });
  const invite = useMutation({
    mutationFn: () => post<{ invited: number; already_participating: number }>(`events/${ev.id}/invitations`,
      { user_ids: users, department_ids: depts }),
    onSuccess: (r) => {
      toast(`Invited ${r.invited}; ${r.already_participating} already participating`);
      setInviting(false);
      setUsers([]);
      setDepts([]);
      void qc.invalidateQueries({ queryKey: ["event", ev.id] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const toggle = (xs: string[], x: string) => (xs.includes(x) ? xs.filter((y) => y !== x) : [...xs, x]);
  return (
    <Card title="Participants" actions={canInvite ? <Button onClick={() => setInviting(true)}>Invite</Button> : null}>
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : null}
      {q.isPending ? <Loading /> : null}
      {q.data ? (
        <>
          <div className="row small">
            {Object.entries(q.data.summary).map(([k, v]) => <span key={k}><Badge value={k} /> {String(v)}</span>)}
          </div>
          {q.data.items.length === 0 ? <p className="muted">{t("state.empty")}</p> : (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Name</th><th>Response</th><th>Source</th><th>Responded</th></tr></thead>
                <tbody>
                  {q.data.items.map((p) => (
                    <tr key={p.user_id}><td>{p.full_name}</td><td><Badge value={p.rsvp_status} /></td><td>{p.source.toLowerCase()}</td><td><DateTime iso={p.responded_at} /></td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      ) : null}
      <Dialog open={inviting} title="Invite participants" onClose={() => setInviting(false)} footer={
        <>
          <Button onClick={() => setInviting(false)}>Cancel</Button>
          <Button variant="primary" busy={invite.isPending} disabled={!users.length && !depts.length} onClick={() => invite.mutate()}>Invite</Button>
        </>
      }>
        <fieldset>
          <legend>Departments</legend>
          {(departments.data ?? []).map((d) => (
            <label key={d.id} className="check"><input type="checkbox" checked={depts.includes(d.id)} onChange={() => setDepts(toggle(depts, d.id))} /> {d.name}</label>
          ))}
        </fieldset>
        <fieldset>
          <legend>People</legend>
          {members.isPending ? <Loading /> : null}
          <div className="scroll">
            {(members.data?.items ?? []).filter((m) => m.status === "ACTIVE").map((m) => (
              <label key={m.user_id} className="check"><input type="checkbox" checked={users.includes(m.user_id)} onChange={() => setUsers(toggle(users, m.user_id))} /> {m.full_name} <span className="muted small">{m.email}</span></label>
            ))}
          </div>
        </fieldset>
      </Dialog>
    </Card>
  );
}

