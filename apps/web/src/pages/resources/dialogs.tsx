import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { get, post } from "../../api/client";
import type { Booking, Member, Page, Resource } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { isoToZoned, todayIn, zonedToIso } from "../../app/time";
import { useI18n } from "../../i18n";
import { TimeRange } from "../../ui/format";
import { Button, Dialog, SelectInput, TextInput, useToast } from "../../ui/ui";
import { bookingError } from "./common";

function useRefresh() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: ["availability"] });
    void qc.invalidateQueries({ queryKey: ["bookings"] });
  };
}

export function BookDialog({ resource, startIso, endIso, onClose }: { resource: Resource; startIso: string; endIso: string; onClose: () => void }) {
  const { t } = useI18n();
  const s = useSession();
  const toast = useToast();
  const refresh = useRefresh();
  const { tz } = useOrgFormat();
  const [purpose, setPurpose] = useState("");
  const [attendees, setAttendees] = useState("");
  const [freq, setFreq] = useState("");
  const [interval, setEvery] = useState("1");
  const [count, setCount] = useState("4");
  const [forUser, setForUser] = useState("");
  const minPriority = resource.min_priority ?? 0;
  const [priority, setPriority] = useState("0");
  const [err, setErr] = useState<string | null>(null);
  const [key] = useState(() => crypto.randomUUID());
  const delegate = s.can("bookings.manage_resources");
  const members = useQuery({
    queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }),
    enabled: delegate,
  });
  const book = useMutation({
    mutationFn: async () => {
      const body = {
        resource_id: resource.id, starts_at: startIso, ends_at: endIso, timezone: tz, purpose,
        attendee_count: attendees ? Number(attendees) : null,
        ...(forUser ? { booked_for_user_id: forUser } : {}),
        ...(minPriority > 0 ? { priority: Number(priority) || 0 } : {}),
      };
      // The key covers what the user can change, so a corrected retry is not a "reused key".
      const headers = { "Idempotency-Key": `book-${key}-${forUser}-${freq}-${interval}-${count}-${attendees}-${priority}-${purpose.length}` };
      if (freq) {
        return { many: await post<Booking[]>("bookings/recurring", { ...body, freq, interval: Number(interval), count: Number(count) }, { headers }) };
      }
      return { one: await post<Booking>("bookings", body, { headers }) };
    },
    onSuccess: ({ one, many }) => {
      const status = many ? many[0]?.status : one?.status;
      toast(status === "PENDING_APPROVAL" ? t("resources.requested")
        : many ? t("resources.bookedSeries", { count: many.length })
        : status === "PENDING_EXTERNAL" ? t("resources.bookedPending") : t("resources.booked"));
      refresh();
      onClose();
    },
    onError: (e) => {
      setErr(bookingError(e));
      refresh();
    },
  });
  const tooMany = resource.capacity != null && Number(attendees) > resource.capacity;
  return (
    <Dialog open title={t("resources.bookTitle", { name: resource.name })} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" busy={book.isPending} disabled={tooMany} onClick={() => book.mutate()}>{t("resources.confirm")}</Button>
      </>
    }>
      <div className="stack">
        <p><TimeRange start={startIso} end={endIso} /></p>
        {err ? <div className="notice bad" role="alert">{err}</div> : null}
        <TextInput label={t("resources.purpose")} value={purpose} maxLength={300} onChange={(e) => setPurpose(e.target.value)} />
        <TextInput label={t("resources.attendees")} type="number" min={1} value={attendees} onChange={(e) => setAttendees(e.target.value)}
          error={tooMany ? t("resources.capacityIs", { count: resource.capacity! }) : null} />
        {minPriority > 0 ? (
          <TextInput label={t("resources.priority", { min: minPriority })} type="number" min={0} max={100} value={priority} onChange={(e) => setPriority(e.target.value)} />
        ) : null}
        <SelectInput label={t("resources.repeat")} value={freq} onChange={(e) => setFreq(e.target.value)}>
          <option value="">{t("resources.once")}</option>
          <option value="DAILY">{t("resources.daily")}</option>
          <option value="WEEKLY">{t("resources.weekly")}</option>
        </SelectInput>
        {freq ? (
          <div className="form-row">
            <TextInput label={t("resources.interval")} type="number" min={1} max={12} value={interval} onChange={(e) => setEvery(e.target.value)} />
            <TextInput label={t("resources.count")} type="number" min={1} max={52} value={count} onChange={(e) => setCount(e.target.value)} />
          </div>
        ) : null}
        {delegate ? (
          <SelectInput label={t("resources.onBehalf")} value={forUser} onChange={(e) => setForUser(e.target.value)}>
            <option value="">{t("resources.myself")}</option>
            {(members.data?.items ?? []).filter((m) => m.status === "ACTIVE" && m.user_id !== s.me.user.id)
              .map((m) => <option key={m.user_id} value={m.user_id}>{m.full_name}</option>)}
          </SelectInput>
        ) : null}
      </div>
    </Dialog>
  );
}

export function MaintenanceBlockDialog({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const refresh = useRefresh();
  const { tz } = useOrgFormat();
  const resources = useQuery({ queryKey: ["resources"], queryFn: () => get<Resource[]>("resources") });
  const today = todayIn(tz);
  const [resourceId, setResourceId] = useState("");
  const [start, setStart] = useState(`${today}T09:00`);
  const [end, setEnd] = useState(`${today}T12:00`);
  const [purpose, setPurpose] = useState(() => t("resources.blockPurposeDefault"));
  const starts = zonedToIso(start, tz);
  const ends = zonedToIso(end, tz);
  const periodOk = !!starts && !!ends && ends > starts;
  const valid = !!resourceId && periodOk && !!purpose.trim();
  const create = useMutation({
    mutationFn: () => post<Booking>("bookings/blocks", { resource_id: resourceId, starts_at: starts, ends_at: ends, purpose: purpose.trim() }),
    onSuccess: () => {
      toast(t("resources.blockCreated"));
      refresh();
      onClose();
    },
    onError: (e) => toast(bookingError(e), "bad"),
  });
  return (
    <Dialog open title={t("resources.maintenanceBlock")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!valid} busy={create.isPending} onClick={() => create.mutate()}>{t("common.create")}</Button>
      </>
    }>
      <SelectInput label={t("resources.colResource")} value={resourceId} onChange={(e) => setResourceId(e.target.value)}>
        <option value="">—</option>
        {(resources.data ?? []).map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
      </SelectInput>
      <TextInput label={t("resources.starts", { tz })} type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} />
      <TextInput label={t("resources.ends")} type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)}
        error={periodOk ? null : t("resources.endAfterStart")} />
      <TextInput label={t("resources.blockReason")} required value={purpose} onChange={(e) => setPurpose(e.target.value)} />
    </Dialog>
  );
}

export function Reschedule({ booking, onClose }: { booking: Booking; onClose: () => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const refresh = useRefresh();
  const { tz } = useOrgFormat();
  const [start, setStart] = useState(isoToZoned(booking.starts_at, tz));
  const [end, setEnd] = useState(isoToZoned(booking.ends_at, tz));
  const [err, setErr] = useState<string | null>(null);
  const starts = zonedToIso(start, tz);
  const ends = zonedToIso(end, tz);
  const valid = !!starts && !!ends && ends > starts;
  const save = useMutation({
    mutationFn: () => post<Booking>(`bookings/${booking.id}/reschedule`, { starts_at: starts, ends_at: ends },
      { headers: { "If-Match": `"${booking.version}"` } }),
    onSuccess: () => { toast(t("resources.moved")); refresh(); onClose(); },
    onError: (e) => { setErr(bookingError(e)); refresh(); },
  });
  return (
    <Dialog open title={t("resources.rescheduleTitle")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!valid} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
      </>
    }>
      {err ? <div className="notice bad" role="alert">{err}</div> : null}
      <TextInput label={t("resources.starts", { tz })} type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} />
      <TextInput label={t("resources.ends")} type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} error={valid ? null : t("resources.endAfterStart")} />
    </Dialog>
  );
}
