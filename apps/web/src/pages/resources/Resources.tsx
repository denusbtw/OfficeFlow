import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { ApiError, downloadFile, errorMessage, get, patch, post } from "../../api/client";
import type { Availability, Booking, Page, Resource } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { isoToZoned, todayIn, zonedToIso } from "../../app/time";
import { useI18n } from "../../i18n";
import { DateTime, TimeRange } from "../../ui/format";
import {
  Badge, Button, Card, ConfirmButton, Dialog, PageHeader, Pagination, Query, SelectInput, TabPanel, Tabs, TextInput, useToast,
} from "../../ui/ui";

type Tab = "find" | "map" | "mine" | "catalog";

export const RESOURCE_TYPES = ["ROOM", "WORKSTATION", "PARKING", "EQUIPMENT", "CUSTOM", "OTHER"] as const;

/** A 409 booking_conflict gets its own, actionable message instead of a generic error. */
export function bookingError(e: unknown): string {
  if (e instanceof ApiError && e.code === "booking_conflict") {
    return "Someone has already booked this resource for an overlapping time. Choose another time or resource.";
  }
  return errorMessage(e);
}

function ResourceTypeOptions({ includeAll }: { includeAll?: boolean }) {
  const { t } = useI18n();
  return (
    <>
      {includeAll ? <option value="">{t("common.all")}</option> : null}
      <option value="ROOM">{t("resources.typeRoom")}</option>
      <option value="WORKSTATION">{t("resources.typeWorkstation")}</option>
      <option value="PARKING">{t("resources.typeParking")}</option>
      <option value="EQUIPMENT">{t("resources.typeEquipment")}</option>
      <option value="CUSTOM">{t("resources.typeCustom")}</option>
      <option value="OTHER">{t("resources.typeOther")}</option>
    </>
  );
}

export function Resources() {
  const { t } = useI18n();
  const s = useSession();
  const [tab, setTab] = useState<Tab>("find");
  const [blocking, setBlocking] = useState(false);
  const manage = s.can("bookings.manage_resources");
  const tabs: { id: Tab; label: string }[] = [
    { id: "find", label: t("resources.findAndBook") },
    { id: "map", label: t("resources.map") },
    { id: "mine", label: t("resources.myBookings") },
    { id: "catalog", label: t("resources.catalog") },
  ];
  return (
    <>
      <PageHeader title={t("resources.title")}
        actions={manage ? <Button onClick={() => setBlocking(true)}>{t("resources.maintenanceBlock")}</Button> : null} />
      <Tabs idPrefix="res" label="Resources" tabs={tabs} value={tab} onChange={setTab} />
      <TabPanel idPrefix="res" id="find" active={tab === "find"}>
        {s.can("bookings.create") ? <FindAndBook /> : <Card><p className="muted">{t("state.forbidden")}</p></Card>}
      </TabPanel>
      <TabPanel idPrefix="res" id="map" active={tab === "map"}>
        <OfficeMap />
      </TabPanel>
      <TabPanel idPrefix="res" id="mine" active={tab === "mine"}>
        <MyBookings />
      </TabPanel>
      <TabPanel idPrefix="res" id="catalog" active={tab === "catalog"}>
        <Catalog />
      </TabPanel>
      {blocking ? <MaintenanceBlockDialog onClose={() => setBlocking(false)} /> : null}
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
      from: startIso, to: endIso, resource_type: type || undefined, min_capacity: minCap || undefined,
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
          <ResourceTypeOptions includeAll />
        </SelectInput>
        <TextInput label="Min. capacity" type="number" min={1} value={minCap} onChange={(e) => setMinCap(e.target.value)} />
      </div>
      {valid ? (
        <Query q={q} empty={(d) => d.length === 0}>
          {(rows) => (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Resource</th><th>Type</th><th>Location</th><th>Capacity</th><th>Availability</th><th /></tr></thead>
                <tbody>
                  {rows.map(({ resource: r, available }) => (
                    <tr key={r.id}>
                      <td>{r.name}{r.calendar_mode === "EXTERNAL" ? <span className="muted small"> · external calendar</span> : null}</td>
                      <td>{r.resource_type.toLowerCase()}</td>
                      <td>{[r.location, r.floor ? `F${r.floor}` : null, r.zone].filter(Boolean).join(" · ") || "—"}</td>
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

interface PlottedNode {
  resource: Resource;
  state: "free" | "busy" | "inactive";
  x: number;
  y: number;
}

function OfficeMap() {
  const { t } = useI18n();
  const s = useSession();
  const { tz } = useOrgFormat();
  const manage = s.can("bookings.manage_resources");
  const canBook = s.can("bookings.create");
  const [date, setDate] = useState(todayIn(tz));
  const [from, setFrom] = useState("10:00");
  const [to, setTo] = useState("11:00");
  const [floorFilter, setFloorFilter] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [bookingRes, setBookingRes] = useState<Resource | null>(null);

  const startIso = zonedToIso(`${date}T${from}`, tz);
  const endIso = zonedToIso(`${date}T${to}`, tz);
  const valid = endIso > startIso;

  const allResources = useQuery({
    queryKey: ["resources", "map", manage],
    queryFn: () => get<Resource[]>("resources", { include_inactive: manage }),
  });
  const availQ = useQuery({
    queryKey: ["availability", "map", startIso, endIso, typeFilter],
    queryFn: () => get<Availability[]>("resources/availability", {
      from: startIso, to: endIso, resource_type: typeFilter || undefined,
    }),
    enabled: valid,
  });

  const floors = useMemo(() => {
    const set = new Set<string>();
    for (const r of allResources.data ?? []) {
      if (r.floor) set.add(r.floor);
    }
    return [...set].sort();
  }, [allResources.data]);

  const nodes = useMemo<PlottedNode[]>(() => {
    const availMap = new Map<string, boolean>();
    for (const a of availQ.data ?? []) availMap.set(a.resource.id, a.available);
    const filtered = (allResources.data ?? []).filter((r) => {
      if (floorFilter && (r.floor ?? "") !== floorFilter) return false;
      if (typeFilter && r.resource_type !== typeFilter) return false;
      return true;
    });
    const cols = 4;
    return filtered.map((r, idx) => {
      const state: PlottedNode["state"] = r.status !== "ACTIVE"
        ? "inactive"
        : availMap.get(r.id) === false ? "busy" : "free";
      const hasCoords = r.map_x != null && r.map_y != null;
      const x = hasCoords ? Math.max(40, Math.min(720, r.map_x!)) : 90 + (idx % cols) * 185;
      const y = hasCoords ? Math.max(40, Math.min(380, r.map_y!)) : 70 + Math.floor(idx / cols) * 110;
      return { resource: r, state, x, y };
    });
  }, [allResources.data, availQ.data, floorFilter, typeFilter]);

  const selected = nodes.find((n) => n.resource.id === selectedId) ?? null;

  const COLORS = {
    free: { fill: "#e3f4e8", stroke: "#17803d", text: "#14532d" },
    busy: { fill: "#fde8e6", stroke: "#b42318", text: "#7a271a" },
    inactive: { fill: "#f2f4f7", stroke: "#98a2b3", text: "#475467" },
  };

  return (
    <div className="grid-2">
      <Card title={t("resources.map")}>
        <div className="form-row">
          <TextInput label="Date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
          <TextInput label={`From (${tz})`} type="time" value={from} onChange={(e) => setFrom(e.target.value)} />
          <TextInput label="To" type="time" value={to} onChange={(e) => setTo(e.target.value)}
            error={valid ? null : "The end must be after the start."} />
          <SelectInput label="Type" value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
            <ResourceTypeOptions includeAll />
          </SelectInput>
          {floors.length > 0 ? (
            <SelectInput label="Floor" value={floorFilter} onChange={(e) => setFloorFilter(e.target.value)}>
              <option value="">{t("common.all")}</option>
              {floors.map((fl) => <option key={fl} value={fl}>{fl}</option>)}
            </SelectInput>
          ) : null}
        </div>
        <div className="map-legend">
          <span><span className="map-dot free" />{t("resources.free")}</span>
          <span><span className="map-dot busy" />{t("resources.busy")}</span>
          <span><span className="map-dot inactive" />{t("resources.inactive")}</span>
        </div>
        <Query q={allResources} empty={() => nodes.length === 0}>
          {() => {
            const height = Math.max(360, Math.ceil(nodes.length / 4) * 110 + 60);
            return (
              <div className="map-wrap">
                <svg className="office-map" viewBox={`0 0 800 ${height}`} role="img" aria-label={t("resources.map")}>
                  <rect x="8" y="8" width="784" height={height - 16} rx="12" fill="#ffffff" stroke="#dde2e8" strokeWidth="2" />
                  {nodes.map((node) => {
                    const c = COLORS[node.state];
                    const isSel = node.resource.id === selectedId;
                    return (
                      <g key={node.resource.id} className="map-node" role="button" tabIndex={0}
                        aria-label={`${node.resource.name} (${node.state})`}
                        onClick={() => setSelectedId(node.resource.id)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            setSelectedId(node.resource.id);
                          }
                        }}>
                        <rect x={node.x - 75} y={node.y - 34} width="150" height="68" rx="10"
                          fill={c.fill} stroke={isSel ? "#2453d6" : c.stroke} strokeWidth={isSel ? 3 : 1.5} />
                        <text x={node.x} y={node.y - 6} textAnchor="middle" fontSize="13" fontWeight="600" fill={c.text}>
                          {node.resource.name.slice(0, 18)}
                        </text>
                        <text x={node.x} y={node.y + 12} textAnchor="middle" fontSize="11" fill="#475467">
                          {node.resource.resource_type.toLowerCase()}
                          {node.resource.capacity ? ` · ${node.resource.capacity}` : ""}
                        </text>
                        {node.resource.zone || node.resource.floor ? (
                          <text x={node.x} y={node.y + 26} textAnchor="middle" fontSize="10" fill="#667085">
                            {[node.resource.floor ? `F${node.resource.floor}` : null, node.resource.zone].filter(Boolean).join(" / ")}
                          </text>
                        ) : null}
                      </g>
                    );
                  })}
                </svg>
              </div>
            );
          }}
        </Query>
      </Card>
      <Card title={selected ? selected.resource.name : "Resource inspector"}>
        {selected ? (
          <div className="stack">
            <div className="row">
              <Badge value={selected.state === "free" ? "ACTIVE" : selected.state === "busy" ? "REJECTED" : "INACTIVE"} />
              <span className="muted small">{selected.resource.resource_type.toLowerCase()}</span>
            </div>
            <dl className="dl">
              <dt>Location</dt><dd>{selected.resource.location ?? "—"}</dd>
              <dt>Floor / Zone</dt><dd>{[selected.resource.floor, selected.resource.zone].filter(Boolean).join(" / ") || "—"}</dd>
              <dt>Capacity</dt><dd>{selected.resource.capacity ?? "—"}</dd>
              <dt>Max booking</dt><dd>{selected.resource.max_booking_minutes} min</dd>
              <dt>Status</dt><dd>{selected.state === "free" ? t("resources.free") : selected.state === "busy" ? t("resources.busy") : t("resources.inactive")}</dd>
            </dl>
            {selected.resource.description ? <p className="small muted">{selected.resource.description}</p> : null}
            {selected.state === "free" && canBook && valid ? (
              <Button variant="primary" onClick={() => setBookingRes(selected.resource)}>{t("resources.book")}</Button>
            ) : null}
          </div>
        ) : (
          <p className="muted">Click any room, desk, parking spot, or equipment node on the map to inspect details and book.</p>
        )}
      </Card>
      {bookingRes ? <BookDialog resource={bookingRes} startIso={startIso} endIso={endIso} onClose={() => setBookingRes(null)} /> : null}
    </div>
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

function MaintenanceBlockDialog({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const { tz } = useOrgFormat();
  const resources = useQuery({ queryKey: ["resources"], queryFn: () => get<Resource[]>("resources") });
  const today = todayIn(tz);
  const [resourceId, setResourceId] = useState("");
  const [start, setStart] = useState(`${today}T09:00`);
  const [end, setEnd] = useState(`${today}T12:00`);
  const [purpose, setPurpose] = useState("Maintenance");
  const valid = !!resourceId && end > start && !!purpose.trim();
  const create = useMutation({
    mutationFn: () => post<Booking>("bookings/blocks", {
      resource_id: resourceId,
      starts_at: zonedToIso(start, tz),
      ends_at: zonedToIso(end, tz),
      purpose: purpose.trim(),
    }),
    onSuccess: () => {
      toast("Maintenance block created");
      void qc.invalidateQueries({ queryKey: ["bookings"] });
      void qc.invalidateQueries({ queryKey: ["availability"] });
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
      <SelectInput label="Resource" value={resourceId} onChange={(e) => setResourceId(e.target.value)}>
        <option value="">—</option>
        {(resources.data ?? []).map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
      </SelectInput>
      <TextInput label={`Starts (${tz})`} type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} />
      <TextInput label="Ends" type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)}
        error={end > start ? null : "The end must be after the start."} />
      <TextInput label="Reason / purpose" required value={purpose} onChange={(e) => setPurpose(e.target.value)} />
    </Dialog>
  );
}

const LIMIT = 20;

function MyBookings() {
  const { t } = useI18n();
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
  const checkIn = useMutation({
    mutationFn: (id: string) => post<Booking>(`bookings/${id}/check-in`),
    onSuccess: () => { toast("Checked in"); void qc.invalidateQueries({ queryKey: ["bookings"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const retrySync = useMutation({
    mutationFn: (id: string) => post<Booking>(`bookings/${id}/retry-sync`),
    onSuccess: () => { toast("Sync retried"); void qc.invalidateQueries({ queryKey: ["bookings"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  async function saveIcs(id: string) {
    try {
      await downloadFile(`bookings/${id}/ics`, `booking-${id.slice(0, 8)}.ics`);
    } catch (e) {
      toast(errorMessage(e), "bad");
    }
  }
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
                      <td>
                        {b.purpose || "—"}
                        {b.checked_in_at ? <div className="small muted">Checked in <DateTime iso={b.checked_in_at} /></div> : null}
                        {b.sync_error ? <div className="error-text small">{b.sync_error}</div> : null}
                      </td>
                      <td><Badge value={b.status} /></td>
                      <td className="row">
                        {b.status === "CONFIRMED" && !b.checked_in_at ? (
                          <Button variant="primary" busy={checkIn.isPending && checkIn.variables === b.id}
                            onClick={() => checkIn.mutate(b.id)}>{t("resources.checkIn")}</Button>
                        ) : null}
                        {b.sync_error ? (
                          <Button busy={retrySync.isPending && retrySync.variables === b.id}
                            onClick={() => retrySync.mutate(b.id)}>{t("resources.retrySync")}</Button>
                        ) : null}
                        <Button variant="ghost" onClick={() => void saveIcs(b.id)}>{t("common.downloadIcs")}</Button>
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
  const { t } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const manage = s.can("bookings.manage_resources");
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<Resource | null>(null);
  const [f, setF] = useState({
    name: "", resource_type: "ROOM", location: "", floor: "", zone: "", map_x: "", map_y: "", capacity: "", description: "",
  });
  const q = useQuery({
    queryKey: ["resources", "catalog", manage],
    queryFn: () => get<Resource[]>("resources", { include_inactive: manage }),
  });
  const create = useMutation({
    mutationFn: () => post<Resource>("resources", {
      name: f.name.trim(),
      resource_type: f.resource_type,
      location: f.location || null,
      floor: f.floor || null,
      zone: f.zone || null,
      map_x: f.map_x ? Number(f.map_x) : null,
      map_y: f.map_y ? Number(f.map_y) : null,
      capacity: f.capacity ? Number(f.capacity) : null,
      description: f.description,
    }),
    onSuccess: () => {
      toast("Resource added");
      setAdding(false);
      setF({ name: "", resource_type: "ROOM", location: "", floor: "", zone: "", map_x: "", map_y: "", capacity: "", description: "" });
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
              <thead><tr><th>Name</th><th>Type</th><th>Location</th><th>Floor / Zone</th><th>Capacity</th><th>Max booking</th><th>Calendar</th><th>Status</th>{manage ? <th /> : null}</tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id}>
                    <td>{r.name}</td>
                    <td>{r.resource_type.toLowerCase()}</td>
                    <td>{r.location ?? "—"}</td>
                    <td>{[r.floor, r.zone].filter(Boolean).join(" / ") || "—"}</td>
                    <td>{r.capacity ?? "—"}</td>
                    <td>{r.max_booking_minutes} min</td>
                    <td>{r.calendar_mode.toLowerCase()}</td>
                    <td><Badge value={r.status} /></td>
                    {manage ? <td><Button onClick={() => setEditing(r)}>{t("common.edit")}</Button></td> : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Query>
      <Dialog open={adding} title="Add resource" onClose={() => setAdding(false)} footer={
        <>
          <Button onClick={() => setAdding(false)}>{t("common.cancel")}</Button>
          <Button variant="primary" disabled={!f.name.trim()} busy={create.isPending} onClick={() => create.mutate()}>{t("common.add")}</Button>
        </>
      }>
        <TextInput label="Name" required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        <SelectInput label="Type" value={f.resource_type} onChange={(e) => setF({ ...f, resource_type: e.target.value })}>
          <ResourceTypeOptions />
        </SelectInput>
        <TextInput label="Location" value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} />
        <div className="form-row">
          <TextInput label="Floor" value={f.floor} onChange={(e) => setF({ ...f, floor: e.target.value })} />
          <TextInput label="Zone" value={f.zone} onChange={(e) => setF({ ...f, zone: e.target.value })} />
        </div>
        <div className="form-row">
          <TextInput label="Map X (40–720)" type="number" value={f.map_x} onChange={(e) => setF({ ...f, map_x: e.target.value })} />
          <TextInput label="Map Y (40–380)" type="number" value={f.map_y} onChange={(e) => setF({ ...f, map_y: e.target.value })} />
        </div>
        <TextInput label="Capacity" type="number" min={1} value={f.capacity} onChange={(e) => setF({ ...f, capacity: e.target.value })} />
        <TextInput label="Description" value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
      </Dialog>
      {editing ? <EditResourceDialog resource={editing} onClose={() => setEditing(null)} /> : null}
    </Card>
  );
}

function EditResourceDialog({ resource, onClose }: { resource: Resource; onClose: () => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [f, setF] = useState({
    name: resource.name,
    location: resource.location ?? "",
    floor: resource.floor ?? "",
    zone: resource.zone ?? "",
    map_x: resource.map_x != null ? String(resource.map_x) : "",
    map_y: resource.map_y != null ? String(resource.map_y) : "",
    capacity: resource.capacity != null ? String(resource.capacity) : "",
    max_booking_minutes: String(resource.max_booking_minutes),
    description: resource.description,
    status: resource.status,
  });
  const save = useMutation({
    mutationFn: () => patch<Resource>(`resources/${resource.id}`, {
      name: f.name.trim(),
      location: f.location || null,
      floor: f.floor || null,
      zone: f.zone || null,
      map_x: f.map_x ? Number(f.map_x) : null,
      map_y: f.map_y ? Number(f.map_y) : null,
      capacity: f.capacity ? Number(f.capacity) : null,
      max_booking_minutes: Number(f.max_booking_minutes) || resource.max_booking_minutes,
      description: f.description,
      status: f.status,
    }),
    onSuccess: () => {
      toast(t("common.saved"));
      void qc.invalidateQueries({ queryKey: ["resources"] });
      void qc.invalidateQueries({ queryKey: ["availability"] });
      onClose();
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Dialog open title={`Edit ${resource.name}`} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!f.name.trim()} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
      </>
    }>
      <TextInput label="Name" required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
      <SelectInput label={t("common.status")} value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
        <option value="ACTIVE">Active</option>
        <option value="INACTIVE">Inactive</option>
      </SelectInput>
      <TextInput label="Location" value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} />
      <div className="form-row">
        <TextInput label="Floor" value={f.floor} onChange={(e) => setF({ ...f, floor: e.target.value })} />
        <TextInput label="Zone" value={f.zone} onChange={(e) => setF({ ...f, zone: e.target.value })} />
      </div>
      <div className="form-row">
        <TextInput label="Map X" type="number" value={f.map_x} onChange={(e) => setF({ ...f, map_x: e.target.value })} />
        <TextInput label="Map Y" type="number" value={f.map_y} onChange={(e) => setF({ ...f, map_y: e.target.value })} />
      </div>
      <div className="form-row">
        <TextInput label="Capacity" type="number" min={1} value={f.capacity} onChange={(e) => setF({ ...f, capacity: e.target.value })} />
        <TextInput label="Max booking (min)" type="number" min={15} value={f.max_booking_minutes} onChange={(e) => setF({ ...f, max_booking_minutes: e.target.value })} />
      </div>
      <TextInput label="Description" value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
    </Dialog>
  );
}
