import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, errorMessage, get, post } from "../../api/client";
import type { Availability, Booking, Page, Resource } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { isoToZoned, todayIn, zonedToIso } from "../../app/time";
import { useI18n } from "../../i18n";
import { TimeRange } from "../../ui/format";
import {
  Badge, Button, Card, ConfirmButton, Dialog, PageHeader, Pagination, Query, SelectInput, Tabs, TextInput, useToast,
} from "../../ui/ui";

type Tab = "find" | "mine" | "catalog";

/** A 409 booking_conflict gets its own, actionable message instead of a generic error. */
export function bookingError(e: unknown): string {
  if (e instanceof ApiError && e.code === "booking_conflict") {
    return "Someone has already booked this resource for an overlapping time. Choose another time or resource.";
  }
  return errorMessage(e);
}

export function Resources() {
  const { t } = useI18n();
  const s = useSession();
  const [tab, setTab] = useState<Tab>("find");
  const tabs: { id: Tab; label: string }[] = [
    { id: "find", label: "Find and book" },
    { id: "mine", label: t("resources.myBookings") },
    { id: "catalog", label: "Catalog" },
  ];
  return (
    <>
      <PageHeader title={t("resources.title")} />
      <Tabs label="Resources" tabs={tabs} value={tab} onChange={setTab} />
      {tab === "find" ? (s.can("bookings.create") ? <FindAndBook /> : <Card><p className="muted">{t("state.forbidden")}</p></Card>) : null}
      {tab === "mine" ? <MyBookings /> : null}
      {tab === "catalog" ? <Catalog /> : null}
    </>
  );
}

function FindAndBook() {
  const { t } = useI18n();
  const { tz } = useOrgFormat();
  const [date, setDate] = useState(todayIn(tz));
  const [from, setFrom] = useState("10:00");
  const [to, setTo] = useState("11:00");
  const [type, setType] = useState("ROOM");
  const [minCap, setMinCap] = useState("");
  const [picked, setPicked] = useState<Resource | null>(null);
  const startIso = zonedToIso(`${date}T${from}`, tz);
  const endIso = zonedToIso(`${date}T${to}`, tz);
  const valid = endIso > startIso;
  const q = useQuery({
    queryKey: ["availability", startIso, endIso, type, minCap],
    queryFn: () => get<Availability[]>("resources/availability", {
      from: startIso, to: endIso, resource_type: type, min_capacity: minCap || undefined,
    }),
    enabled: valid,
  });
  return (
    <Card>
      <div className="form-row">
        <TextInput label="Date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        <TextInput label={`From (${tz})`} type="time" value={from} onChange={(e) => setFrom(e.target.value)} />
        <TextInput label="To" type="time" value={to} onChange={(e) => setTo(e.target.value)}
          error={valid ? null : "The end must be after the start."} />
        <SelectInput label="Type" value={type} onChange={(e) => setType(e.target.value)}>
          <option value="ROOM">Room</option><option value="EQUIPMENT">Equipment</option><option value="OTHER">Other</option>
        </SelectInput>
        <TextInput label="Min. capacity" type="number" min={1} value={minCap} onChange={(e) => setMinCap(e.target.value)} />
      </div>
      {valid ? (
        <Query q={q} empty={(d) => d.length === 0}>
          {(rows) => (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Resource</th><th>Location</th><th>Capacity</th><th>Availability</th><th /></tr></thead>
                <tbody>
                  {rows.map(({ resource: r, available }) => (
                    <tr key={r.id}>
                      <td>{r.name}{r.calendar_mode === "EXTERNAL" ? <span className="muted small"> · external calendar</span> : null}</td>
                      <td>{r.location ?? "—"}</td>
                      <td>{r.capacity ?? "—"}</td>
                      <td>{available ? <span className="badge badge-ok">{t("resources.free")}</span> : <span className="badge badge-bad">{t("resources.busy")}</span>}</td>
                      <td>{available ? <Button variant="primary" onClick={() => setPicked(r)}>{t("resources.book")}</Button> : null}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Query>
      ) : null}
      {picked ? <BookDialog resource={picked} startIso={startIso} endIso={endIso} onClose={() => setPicked(null)} /> : null}
    </Card>
  );
}

function BookDialog({ resource, startIso, endIso, onClose }: { resource: Resource; startIso: string; endIso: string; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { tz } = useOrgFormat();
  const [purpose, setPurpose] = useState("");
  const [attendees, setAttendees] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [key] = useState(() => crypto.randomUUID());
  const book = useMutation({
    mutationFn: () => post<Booking>("bookings", {
      resource_id: resource.id, starts_at: startIso, ends_at: endIso, timezone: tz, purpose,
      attendee_count: attendees ? Number(attendees) : null,
    }, { headers: { "Idempotency-Key": `book-${key}` } }),
    onSuccess: (b) => {
      toast(b.status === "PENDING_EXTERNAL" ? "Booked; waiting for the external calendar to confirm" : "Booked");
      void qc.invalidateQueries({ queryKey: ["availability"] });
      void qc.invalidateQueries({ queryKey: ["bookings"] });
      onClose();
    },
    onError: (e) => {
      setErr(bookingError(e));
      void qc.invalidateQueries({ queryKey: ["availability"] });
    },
  });
  const tooMany = resource.capacity != null && Number(attendees) > resource.capacity;
  return (
    <Dialog open title={`Book ${resource.name}`} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" busy={book.isPending} disabled={tooMany} onClick={() => book.mutate()}>Confirm booking</Button>
      </>
    }>
      <div className="stack">
        <p><TimeRange start={startIso} end={endIso} /></p>
        {err ? <div className="notice bad" role="alert">{err}</div> : null}
        <TextInput label="Purpose" value={purpose} maxLength={300} onChange={(e) => setPurpose(e.target.value)} />
        <TextInput label="Attendees" type="number" min={1} value={attendees} onChange={(e) => setAttendees(e.target.value)}
          error={tooMany ? `Capacity is ${resource.capacity}.` : null} />
      </div>
    </Dialog>
  );
}

const LIMIT = 20;

function MyBookings() {
  const qc = useQueryClient();
  const toast = useToast();
  const [offset, setOffset] = useState(0);
  const [moving, setMoving] = useState<Booking | null>(null);
  const resources = useQuery({ queryKey: ["resources"], queryFn: () => get<Resource[]>("resources") });
  const q = useQuery({
    queryKey: ["bookings", "mine", offset],
    queryFn: () => get<Page<Booking>>("bookings", { mine: true, limit: LIMIT, offset }),
  });
  const cancel = useMutation({
    mutationFn: (id: string) => post<Booking>(`bookings/${id}/cancel`, {}),
    onSuccess: () => { toast("Booking cancelled"); void qc.invalidateQueries({ queryKey: ["bookings"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const name = (id: string) => resources.data?.find((r) => r.id === id)?.name ?? "Resource";
  return (
    <Card>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Resource</th><th>When</th><th>Purpose</th><th>Status</th><th /></tr></thead>
                <tbody>
                  {d.items.map((b) => (
                    <tr key={b.id}>
                      <td>{name(b.resource_id)}</td>
                      <td><TimeRange start={b.starts_at} end={b.ends_at} /></td>
                      <td>{b.purpose || "—"}{b.sync_error ? <div className="error-text small">{b.sync_error}</div> : null}</td>
                      <td><Badge value={b.status} /></td>
                      <td className="row">
                        {b.status === "CONFIRMED" && !b.event_id ? <Button onClick={() => setMoving(b)}>Reschedule</Button> : null}
                        {["CONFIRMED", "PENDING_EXTERNAL"].includes(b.status) ? (
                          <ConfirmButton message="Cancel this booking?" busy={cancel.isPending && cancel.variables === b.id}
                            onConfirm={() => cancel.mutate(b.id)}>Cancel</ConfirmButton>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
      {moving ? <Reschedule booking={moving} onClose={() => setMoving(null)} /> : null}
    </Card>
  );
}

function Reschedule({ booking, onClose }: { booking: Booking; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { tz } = useOrgFormat();
  const [start, setStart] = useState(isoToZoned(booking.starts_at, tz));
  const [end, setEnd] = useState(isoToZoned(booking.ends_at, tz));
  const [err, setErr] = useState<string | null>(null);
  const valid = end > start;
  const save = useMutation({
    mutationFn: () => post<Booking>(`bookings/${booking.id}/reschedule`, { starts_at: zonedToIso(start, tz), ends_at: zonedToIso(end, tz) }),
    onSuccess: () => { toast("Booking moved"); void qc.invalidateQueries({ queryKey: ["bookings"] }); onClose(); },
    onError: (e) => setErr(bookingError(e)),
  });
  return (
    <Dialog open title="Reschedule booking" onClose={onClose} footer={
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!valid} busy={save.isPending} onClick={() => save.mutate()}>Save</Button>
      </>
    }>
      {err ? <div className="notice bad" role="alert">{err}</div> : null}
      <TextInput label={`Starts (${tz})`} type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} />
      <TextInput label="Ends" type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} error={valid ? null : "The end must be after the start."} />
    </Dialog>
  );
}

function Catalog() {
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const manage = s.can("bookings.manage_resources");
  const [adding, setAdding] = useState(false);
  const [f, setF] = useState({ name: "", resource_type: "ROOM", location: "", capacity: "", description: "" });
  const q = useQuery({
    queryKey: ["resources", "catalog", manage],
    queryFn: () => get<Resource[]>("resources", { include_inactive: manage }),
  });
  const create = useMutation({
    mutationFn: () => post<Resource>("resources", {
      name: f.name.trim(), resource_type: f.resource_type, location: f.location || null,
      capacity: f.capacity ? Number(f.capacity) : null, description: f.description,
    }),
    onSuccess: () => {
      toast("Resource added");
      setAdding(false);
      setF({ name: "", resource_type: "ROOM", location: "", capacity: "", description: "" });
      void qc.invalidateQueries({ queryKey: ["resources"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card actions={manage ? <Button variant="primary" onClick={() => setAdding(true)}>Add resource</Button> : null}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Name</th><th>Type</th><th>Location</th><th>Capacity</th><th>Max booking</th><th>Calendar</th><th>Status</th></tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id}>
                    <td>{r.name}</td><td>{r.resource_type.toLowerCase()}</td><td>{r.location ?? "—"}</td>
                    <td>{r.capacity ?? "—"}</td><td>{r.max_booking_minutes} min</td>
                    <td>{r.calendar_mode.toLowerCase()}</td><td><Badge value={r.status} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Query>
      <Dialog open={adding} title="Add resource" onClose={() => setAdding(false)} footer={
        <>
          <Button onClick={() => setAdding(false)}>Cancel</Button>
          <Button variant="primary" disabled={!f.name.trim()} busy={create.isPending} onClick={() => create.mutate()}>Add</Button>
        </>
      }>
        <TextInput label="Name" required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        <SelectInput label="Type" value={f.resource_type} onChange={(e) => setF({ ...f, resource_type: e.target.value })}>
          <option value="ROOM">Room</option><option value="EQUIPMENT">Equipment</option><option value="OTHER">Other</option>
        </SelectInput>
        <TextInput label="Location" value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} />
        <TextInput label="Capacity" type="number" min={1} value={f.capacity} onChange={(e) => setF({ ...f, capacity: e.target.value })} />
        <TextInput label="Description" value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
      </Dialog>
    </Card>
  );
}
